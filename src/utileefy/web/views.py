"""Pages and HTTP API of the web UI.

    GET  /                               the tool shelf (home)
    GET  /tools/<slug>                   one tool's page
    POST /api/tools/<slug>/run           run a tool (its preset params applied here)
    GET  /api/ops                        kinds and operations (from the registry)
    POST /api/stage                      multipart files=…: upload once, get back kind + info
    POST /api/run/<kind>/<op>            order=staged:<job>/<name> | reuse:<job>/<path> | upload, params;
                                         starts a background run (202) unless wait=1
    GET  /api/runs/<job>?since=N         a run's state, new log lines, and result when done
    GET  /api/jobs/<job>/files/<path>    one output (?inline=1 to preview)
    GET  /api/jobs/<job>/zip             every output of a job as a zip
    DELETE /api/jobs/<job>               remove a run outright: inputs, outputs, record

    GET  /history                        what has run here, newest first
    GET  /history/<job>                  one run
    GET  /about                          what this is, and where files go
    GET  /settings                       your OpenAI key (POST action=save|remove)

Every route that names a job, and every staged:/reuse: token, answers 404 unless
the person owns that job (access.owns) - never 403, so an id is not confirmed.
"""

from __future__ import annotations

import mimetypes
import os
import shutil
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from django.conf import settings
from django.http import FileResponse, Http404, HttpRequest, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from utileefy import ops  # noqa: F401  (registers operations)
from utileefy.accounts import access, keyring, limits, space, usage
from utileefy.image.formats import ALL_INPUT_EXTS
from utileefy.inspect import inspect
from utileefy.kinds import (
    IMAGE, KINDS, MARKDOWN, MARKDOWN_EXTS, MEDIA, MEDIA_EXTS, PDF, TRANSCRIPT, kind_of,
)
from utileefy.registry import REGISTRY, MissingDependency, get
from utileefy.runctx import redact
from utileefy.tools import BY_SLUG, GROUPS, SHELF_NOUN, TOOLS, shelves
from utileefy.web import history, jobs, runs

KIND_INFO = {
    IMAGE: {"label": "Images", "exts": sorted(e.lstrip(".") for e in ALL_INPUT_EXTS)},
    PDF: {"label": "PDFs", "exts": ["pdf"]},
    MARKDOWN: {"label": "Markdown", "exts": sorted(e.lstrip(".") for e in MARKDOWN_EXTS)},
    MEDIA: {"label": "Audio & video", "exts": sorted(e.lstrip(".") for e in MEDIA_EXTS)},
    # provisional only: the server confirms a .json really is a transcript
    TRANSCRIPT: {"label": "Transcripts", "exts": ["json"]},
}
PREVIEWABLE = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}

NO_KEY = {"error": "Add your OpenAI key on Settings (or enter it again on this browser).", "settings": "/settings"}

# Outputs are served from the UI's own origin; a dropped SVG or HTML-ish file must
# not be able to run script there.
_SANDBOX = "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'"


def _allowed(request: HttpRequest) -> set[str]:
    return access.allowed_tools(access.current_person(request))


def _denied() -> JsonResponse:
    return JsonResponse({"error": "This tool isn't available to you."}, status=403)


def _owner(request: HttpRequest) -> str:
    """The email a new job is recorded under."""
    person = access.current_person(request)
    return person.email if person is not None else ""


def _own_job(request: HttpRequest, job_id: str) -> None:
    """404 unless this person owns the job; the same answer as for no such job."""
    if not access.owns(access.current_person(request), job_id):
        raise Http404("No such job")


def _admins_only(request: HttpRequest) -> JsonResponse | None:
    if access.is_admin(access.current_person(request)):
        return None
    return JsonResponse({"error": "Admins only."}, status=403)


def _page_data(request: HttpRequest, tool=None) -> dict:
    """What the page scripts need, embedded with json_script (search, drop matching,
    next steps, and on a tool page the tool itself). Only tools this person may use
    go in, so the page never offers one the server would refuse."""
    allowed = _allowed(request)
    data = {
        "catalogue": [
            {"slug": t.slug, "title": t.title, "blurb": t.blurb, "url": t.url, "kind": t.kind,
             "badge": t.badge, "min_inputs": t.operation.min_inputs, "search": t.to_json()["search"]}
            for t in TOOLS if t.slug in allowed
        ],
        "kinds": {k: v["label"] for k, v in KIND_INFO.items()},
    }
    if tool is not None:
        data["tool"] = tool.to_json()
    return data


@require_GET
@ensure_csrf_cookie
def home(request: HttpRequest):
    allowed = _allowed(request)
    groups = {g["kind"]: dict(g, tools=[t for t in g["tools"] if t.slug in allowed]) for g in shelves()}
    # three columns of tools and the privacy note as the fourth; Markdown is
    # short, so it shares a column with audio & video
    columns = [[groups[IMAGE]], [groups[PDF]], [groups[MEDIA], groups[MARKDOWN]]]
    columns = [[g for g in col if g["tools"]] for col in columns]
    return render(request, "utileefy/home.html", {"columns": columns, "page_data": _page_data(request)})


@require_GET
@ensure_csrf_cookie
def tool_page(request: HttpRequest, slug: str):
    tool = BY_SLUG.get(slug)
    allowed = _allowed(request)
    if tool is None or tool.slug not in allowed:
        raise Http404("No such tool")
    siblings = [t for t in TOOLS if t.shelf == tool.shelf and t.slug != tool.slug and t.slug in allowed]
    shelf_label = dict(GROUPS)[tool.shelf]
    return render(request, "utileefy/tool.html", {
        "tool": tool,
        "shelf_label": shelf_label,
        "shelf_noun": SHELF_NOUN[tool.shelf],
        "siblings": siblings,
        "page_data": _page_data(request, tool),
    })


@require_GET
def api_ops(request: HttpRequest):
    if (refused := _admins_only(request)) is not None:
        return refused
    return JsonResponse({
        "kinds": [{"kind": k, **KIND_INFO[k]} for k in KINDS],
        "ops": [op.to_json() for op in REGISTRY.values() if op.ui],
    })


def _refuse_size(request: HttpRequest, uploads, incoming: int | None):
    """A 413 when a file is over the per-file limit, a 507 when there is no room:
    before anything is saved, so a refusal leaves no folder behind.

    *incoming* is the bytes about to be written; None for a run, which checks
    only that the person is not already over (its inputs are not counted)."""
    limit = settings.UPLOAD_MAX_BYTES
    for upload in uploads:
        if upload.size > limit:
            return JsonResponse({"error": f"{upload.name} is over the {limit / 1024 ** 3:g} GB limit."}, status=413)
    if incoming is None:
        incoming = 0
    message = space.check(access.current_person(request), incoming, request=request)
    return JsonResponse({"error": message}, status=507) if message else None


@require_POST
def api_stage(request: HttpRequest):
    """Save dropped files once; runs then refer to them by token instead of re-uploading."""
    uploads = request.FILES.getlist("files")
    if not uploads:
        return JsonResponse({"error": "No files were sent."}, status=400)
    if (refused := _refuse_size(request, uploads, sum(u.size for u in uploads))) is not None:
        return refused
    job_id, in_dir, _ = jobs.create(_owner(request))
    staged = []
    for upload in uploads:
        path = jobs.save_upload(upload, in_dir)
        info = inspect(path)
        staged.append({
            "name": upload.name,
            "token": f"staged:{job_id}/{path.name}",
            "kind": info["kind"],
            "size": path.stat().st_size,
            "summary": info["summary"],
            "details": info["details"],
            "error": info.get("error", False),
        })
    return JsonResponse({"files": staged}, json_dumps_params={"default": str})


def _describe(job_id: str, out_dir: Path, path: Path) -> dict:
    rel = path.resolve().relative_to(out_dir.resolve()).as_posix()
    info = inspect(path)
    return {
        "name": path.name,
        "path": rel,
        "size": path.stat().st_size,
        "kind": info["kind"],
        "summary": info["summary"],
        "details": info["details"],
        "url": f"/api/jobs/{job_id}/files/{rel}",
        "preview": path.suffix.lower() in PREVIEWABLE,
    }


def _resolve_token(request: HttpRequest, token: str) -> Path:
    """The file a staged:<job>/<name> or reuse:<job>/<path> token names.

    404 when the person does not own that job, exactly as when the file is gone.
    """
    prefix, _, ref = token.partition(":")
    job_id, _, rel = ref.partition("/")
    resolve = jobs.resolve_output if prefix == "reuse" else jobs.resolve_staged
    try:
        if not access.owns(access.current_person(request), job_id):
            raise KeyError(job_id)
        return resolve(job_id, rel)
    except KeyError:
        raise Http404(f"No such file (was it cleared?): {rel}")


def _sources(request: HttpRequest) -> list[Path | None]:
    """What a run will take, in the order sent: None for the next upload, else the
    earlier job's file a token names. Every token is checked here, before any job
    is made, so one that is not the person's refuses the whole run."""
    # The client sends an "order" list of "upload" / "staged:…" / "reuse:…" tokens so
    # mixed sources keep the tray's order (it matters for merge and to-pdf).
    order = request.POST.getlist("order") or ["upload"] * len(request.FILES.getlist("files"))
    sources: list[Path | None] = []
    for token in order:
        if token == "upload":
            sources.append(None)
        elif token.startswith(("reuse:", "staged:")):
            sources.append(_resolve_token(request, token))
    return sources


def _gather_inputs(request: HttpRequest, in_dir: Path, sources: list[Path | None]) -> list[Path]:
    """Uploaded files and re-used outputs of earlier jobs, in the order sent."""
    saved: list[Path] = []
    uploads = iter(request.FILES.getlist("files"))
    for source in sources:
        if source is None:
            upload = next(uploads, None)
            if upload is not None:
                saved.append(jobs.save_upload(upload, in_dir))
        else:
            dest = in_dir / jobs.safe_name(source.name)
            n = 1
            while dest.exists():
                dest = in_dir / f"{source.stem}-{n}{source.suffix}"
                n += 1
            try:  # same volume: a hard link costs nothing, even for a huge PDF
                os.link(source, dest)
            except OSError:
                shutil.copyfile(source, dest)
            saved.append(dest)
    return saved


@require_POST
def api_run(request: HttpRequest, kind: str, name: str):
    if (refused := _admins_only(request)) is not None:
        return refused
    try:
        op = get(kind, name)
    except KeyError as err:
        return JsonResponse({"error": str(err)}, status=404)

    try:
        params = {p.name: p.coerce(request.POST.get(p.name)) for p in op.params}
    except ValueError as err:
        return JsonResponse({"error": str(err)}, status=400)
    return _start(request, op, params)


@require_POST
def api_tool_run(request: HttpRequest, slug: str):
    """Run a tool: its preset parameters come from the catalogue, never the client."""
    tool = BY_SLUG.get(slug)
    if tool is None:
        return JsonResponse({"error": f"No tool '{slug}'"}, status=404)
    if slug not in _allowed(request):
        return _denied()
    op = tool.operation
    try:
        params = {}
        for p in op.params:
            if p.name in tool.fixed:
                params[p.name] = tool.fixed[p.name]
            elif p.name in tool.hidden:
                params[p.name] = p.default
            else:
                params[p.name] = p.coerce(request.POST.get(p.name))
    except ValueError as err:
        return JsonResponse({"error": str(err)}, status=400)
    return _start(request, op, params, tool=slug)


@require_POST
def api_tool_estimate(request: HttpRequest, slug: str):
    """A rough cost line for a staged video and the form so far. Never runs anything.

    Params that do not parse yet (the person is still typing) answer 200 with an
    empty line, so the page just hides it.
    """
    tool = BY_SLUG.get(slug)
    if tool is None or tool.estimate is None:
        return JsonResponse({"error": f"No estimate for '{slug}'"}, status=404)
    if slug not in _allowed(request):
        return _denied()
    paths = []
    for token in request.POST.getlist("token"):
        if not token.startswith("staged:"):
            return JsonResponse({"error": "Send a staged:… token"}, status=400)
        paths.append(_resolve_token(request, token))
    if not paths:
        return JsonResponse({"error": "Send a staged:… token"}, status=400)
    try:
        params = {}
        for p in tool.operation.params:
            if p.name in tool.fixed:
                params[p.name] = tool.fixed[p.name]
            elif p.name in tool.hidden:
                params[p.name] = p.default
            else:
                params[p.name] = p.coerce(request.POST.get(p.name))
        if tool.kind == IMAGE:
            amount = float(len(paths))  # image tools are billed per image
        else:
            from utileefy.media.frames import video_duration

            amount = video_duration(paths[0])
        line = tool.estimate(amount, params)
    except (ValueError, MissingDependency):
        line = ""
    return JsonResponse({"estimate": line})


def _needs_key(tool_def, op, params: dict) -> bool:
    """Does this run call OpenAI? Frames only when it asks AI about the stills."""
    if op.key == "media/frames":
        return params.get("ai", "off") != "off"
    return tool_def is not None and tool_def.badge == "openai"


def _run_key(request: HttpRequest, person, tool_def, op, params: dict) -> str | None | JsonResponse:
    """The OpenAI key a run gets: None (the server's) for the admin; for anyone
    else their own key, "" when the run needs none, or the 400 to send when it
    needs one and this browser cannot unlock it. Never the server's key."""
    if access.is_admin(person):
        return None
    if not _needs_key(tool_def, op, params):
        return ""
    return keyring.unlock(request, person, keyring.OPENAI) or JsonResponse(NO_KEY, status=400)


# tool is the catalogue slug when the run came from a tool page, so the run
# record knows where "run again" should take you. The generic API has none.
def _start(request: HttpRequest, op, params: dict, tool: str = ""):
    sources = _sources(request)  # 404s on a token that is not the person's: no job, no run
    person = access.current_person(request)
    tool_def = BY_SLUG.get(tool)
    # Before any limit, record or job: a run with no usable key never starts.
    key = _run_key(request, person, tool_def, op, params)
    if isinstance(key, JsonResponse):
        return key
    if (refused := _refuse_size(request, request.FILES.getlist("files"), None)) is not None:
        return refused
    # Check and record under one lock, before jobs.create: a refusal leaves no folder,
    # and two simultaneous requests at cap-1 cannot both pass. The generic API
    # (tool "") is recorded too, but never limited.
    message, record = limits.admit(person, tool_def, tool, op.key, own_key=bool(key))
    if message:
        return JsonResponse({"error": message}, status=429)
    held = record.job  # the record that must not outlive a failure before the run starts
    try:
        job_id, in_dir, out_dir = jobs.create(_owner(request))
        usage.rename(record.job, job_id)
        held = job_id
        inputs = _gather_inputs(request, in_dir, sources)
        if not inputs:
            usage.discard(job_id)
            return JsonResponse({"error": "No files were sent."}, status=400)

        accepted = [p for p in inputs if kind_of(p) in op.accepted_kinds]
        skipped = [{"input": p.name, "reason": f"{kind_of(p) or 'unsupported'} file, not {' or '.join(op.accepted_kinds)}"}
                   for p in inputs if p not in accepted]

        def finish(outcomes: list) -> dict:
            return {
                "job": job_id,
                "op": op.key,
                "zip": f"/api/jobs/{job_id}/zip",
                "skipped": skipped,
                "outcomes": [
                    {
                        "input": o.input,
                        "ok": o.ok,
                        "error": redact(o.error) if o.error else o.error,  # a key never reaches the page
                        "messages": o.messages,
                        "data": o.data,
                        "files": [_describe(job_id, out_dir, f) for f in o.files if Path(f).is_file()],
                    }
                    for o in outcomes
                ],
            }

        if not accepted:
            usage.discard(job_id)  # nothing ran, so nothing counts
            return JsonResponse(finish([]))

        run = runs.start(job_id, op, accepted, out_dir, params, finish,
                         user=(request.user.email or None) if request.user.is_authenticated else None, tool=tool,
                         key=key)
        held = None  # the run thread owns the record now
        if request.POST.get("wait") == "1":  # blocking form, for scripts and tests
            run.done.wait()
            if run.state == "failed":
                return JsonResponse({"error": run.error}, status=500)
            return JsonResponse(run.result, json_dumps_params={"default": str})
        return JsonResponse({"job": job_id, "status": f"/api/runs/{job_id}"}, status=202)
    except BaseException:
        if held is not None:
            usage.discard(held)
        raise


@require_GET
def api_run_status(request: HttpRequest, job_id: str):
    """Progress of a background run; ?since=N returns only log lines after the first N."""
    _own_job(request, job_id)
    run = runs.get(job_id)
    if run is None:
        raise Http404("No such run (the server may have restarted)")
    try:
        since = max(0, int(request.GET.get("since", 0)))
    except ValueError:
        since = 0
    return JsonResponse(run.to_json(since), json_dumps_params={"default": str})


@require_GET
def api_file(request: HttpRequest, job_id: str, rel: str):
    # in/ and out/ are separate areas with the same containment check;
    # ?area=in serves what was uploaded, so a run can be reproduced.
    _own_job(request, job_id)
    resolve = jobs.resolve_staged if request.GET.get("area") == "in" else jobs.resolve_output
    try:
        target = resolve(job_id, rel)
    except KeyError:
        raise Http404("No such file")
    inline = request.GET.get("inline") == "1"
    content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    response = FileResponse(open(target, "rb"), as_attachment=not inline,
                            filename=target.name, content_type=content_type)
    response["Content-Security-Policy"] = _SANDBOX
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_GET
def api_zip(request: HttpRequest, job_id: str):
    _own_job(request, job_id)
    try:
        base = jobs.path_of(job_id)
    except KeyError:
        raise Http404("No such job")
    out = base / "out"
    # Built per download in an anonymous temp file that is gone once the response closes:
    # a zip kept in the job folder would escape the sweep, the space count and forget_files.
    archive = tempfile.TemporaryFile(suffix=".zip")
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as zf:
        for f in sorted(out.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(out).as_posix())
    archive.seek(0)
    return FileResponse(archive, as_attachment=True, filename=f"utileefy-{job_id[:8]}.zip")


@require_GET
@ensure_csrf_cookie
def history_page(request: HttpRequest):
    """What has run here. Rows outlive their files: sweep() takes in/ and out/
    and leaves the record, so an expired run still says what it was.

    A member sees their own runs; the admin sees everyone's, with whose each is."""
    admin = access.is_admin(access.current_person(request))
    listed = history.list_runs() if admin else history.list_runs(owner=_owner(request))
    return render(request, "utileefy/history.html",
                  {"runs": listed, "show_owner": admin, "upload_hours": settings.UPLOAD_MAX_AGE_HOURS, "result_days": settings.RESULT_MAX_AGE_HOURS // 24})


@require_GET
@ensure_csrf_cookie
def run_page(request: HttpRequest, job_id: str):
    """One run: what went in, what came out, and the settings it used."""
    _own_job(request, job_id)
    run = history.detail(job_id)
    if run is None:
        raise Http404(job_id)
    # Run again / Open <tool> only while the person still has that tool.
    # ...and only while the upload they would start from still exists.
    may_open = bool(run["rerun_slug"]) and run["rerun_slug"] in _allowed(request)
    may_rerun = may_open and bool(run["input_files"])
    return render(request, "utileefy/run.html",
                  {"run": run, "may_rerun": may_rerun, "may_open": may_open, "upload_hours": settings.UPLOAD_MAX_AGE_HOURS, "result_days": settings.RESULT_MAX_AGE_HOURS // 24})


@sensitive_post_parameters("key")
@require_http_methods(["GET", "POST"])
@ensure_csrf_cookie
def settings_page(request: HttpRequest):
    """The person's OpenAI key: save, replace or remove it. The key is never
    shown again once saved (only its last four characters), and the secret
    that unlocks it goes only into this browser's cookie."""
    person = access.current_person(request)
    if person is None:
        raise Http404("No settings")
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "remove":
            keyring.remove(person, keyring.OPENAI, request)
            return redirect("/settings?removed=1")
        if action == "save":
            response = redirect("/settings?saved=1")
            try:
                keyring.save(request, response, person, keyring.OPENAI, request.POST.get("key", ""))
                return response
            except ValueError as err:  # its message never repeats what was typed
                error = str(err)
        else:
            error = "Choose Save or Remove."
    last4 = keyring.status(person, keyring.OPENAI)
    return render(request, "utileefy/settings.html", {
        "last4": last4,
        "usable_here": last4 is not None and keyring.unlock(request, person, keyring.OPENAI) is not None,
        "admin": access.is_admin(person),
        "error": error,
        "saved": request.GET.get("saved") == "1" and not error,
        "removed": request.GET.get("removed") == "1" and not error,
    }, status=400 if error else 200)


@require_GET
def about_page(request: HttpRequest):
    return render(request, "utileefy/about.html",
                  {"upload_hours": settings.UPLOAD_MAX_AGE_HOURS, "result_days": settings.RESULT_MAX_AGE_HOURS // 24, "kinds": sorted(KINDS)})


@require_http_methods(["DELETE"])
def api_job_delete(request: HttpRequest, job_id: str):
    """Irreversible, and deliberately so - the UI confirms before calling it."""
    _own_job(request, job_id)
    if not history.delete(job_id):
        raise Http404(job_id)
    return JsonResponse({"deleted": job_id})
