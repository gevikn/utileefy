// A tool page: add files (dropped, picked, or carried over from another page),
// set options, run in the background with live progress, then download the
// results or carry them on to the next tool.
"use strict";

(() => {
  const { PAGE, $, el, fmtSize, fmtElapsed, plural, countOf, csrfToken, kindLabel, toolsFor,
          stage, acceptDrops, carry, glyph, statusNode, dataView, field, followRun,
          apiFetch, showSignedOut, takeCarriedParams } = U;
  const TOOL = PAGE.tool;
  const TAKES = new Set(TOOL.accepts || [TOOL.kind]);  // kinds the tool uses (a video and its transcript)

  let items = [];          // the files this run will use, in order
  let openId = null;       // file whose details are showing
  let running = false;
  const rejected = [];     // [{name, kind}] dropped files of another kind

  // ── files ───────────────────────────────────────────────────────────────

  function accept(fresh) {
    for (const item of fresh) {
      if (item.status === "uploading" || TAKES.has(item.kind)) continue;
      rejected.push({ name: item.name, kind: item.kind });
    }
    items = items.filter((i) => i.status === "uploading" || TAKES.has(i.kind) || i.status === "failed");
  }

  function add(files) {
    if (!files.length) return;
    stage(files, (fresh) => { items.push(...fresh); render(); }, () => { accept(items); render(); });
  }

  function chip(item) {
    const open = openId === item.id;
    const li = el("li", { className: "file" + (open ? " open" : "") + (item.status === "uploading" ? " pending" : "") +
                          (item.status === "failed" || item.status === "unreadable" ? " bad" : "") });
    li.draggable = TOOL.batch === "all";
    li.append(item.thumb ? el("img", { className: "file-thumb", src: item.thumb, alt: "" }) : glyph(item.name));
    // A signed-out chip carries a link, which a button cannot hold.
    const name = el(item.login ? "div" : "button", { className: "file-name" },
      el("span", { className: "file-title", textContent: item.name }),
      statusNode(item, "file-sub"));
    if (!item.login) { name.type = "button"; name.disabled = !item.details; }
    name.setAttribute("aria-expanded", String(open));
    name.addEventListener("click", () => { openId = open ? null : item.id; render(); });
    const remove = el("button", { type: "button", className: "file-remove", textContent: "×", title: `Remove ${item.name}` });
    remove.setAttribute("aria-label", `Remove ${item.name}`);
    remove.addEventListener("click", () => { items = items.filter((i) => i !== item); render(); });
    li.append(name, remove);

    if (TOOL.batch === "all") {  // drag to set the order
      li.addEventListener("dragstart", (ev) => { ev.dataTransfer.setData("text/x-utileefy", String(item.id)); ev.stopPropagation(); });
      li.addEventListener("dragover", (ev) => { if (ev.dataTransfer.types.includes("text/x-utileefy")) { ev.preventDefault(); li.classList.add("drag-over"); } });
      li.addEventListener("dragleave", () => li.classList.remove("drag-over"));
      li.addEventListener("drop", (ev) => {
        const moved = Number(ev.dataTransfer.getData("text/x-utileefy"));
        li.classList.remove("drag-over");
        if (!moved) return;
        ev.preventDefault();
        ev.stopPropagation();
        const from = items.findIndex((i) => i.id === moved);
        const [m] = items.splice(from, 1);
        items.splice(items.findIndex((i) => i === item), 0, m);
        render();
      });
    }
    const wrap = el("div", { className: "file-wrap" }, li);
    if (open && item.details) wrap.append(el("div", { className: "file-details" }, dataView(item.details)));
    return wrap;
  }

  // ── options ─────────────────────────────────────────────────────────────

  const form = $("#options");
  for (const p of TOOL.params) (p.advanced ? $("#fields-more") : $("#fields")).append(field(p));

  // A rerun arrives with the settings the earlier run used; fill them in so
  // you adjust from where you were rather than from the defaults.
  const carried = takeCarriedParams();
  if (carried) {
    for (const [name, value] of Object.entries(carried)) {
      const input = document.querySelector(`#options [name="${CSS.escape(name)}"]`);
      if (!input) continue;
      if (input.type === "checkbox") input.checked = Boolean(value);
      else if (value != null) input.value = value;
    }
    const more = $("#more");
    if (more && more.querySelector("[name]")) more.open = true;
  }
  $("#more").hidden = !TOOL.params.some((p) => p.advanced);
  if (!TOOL.params.some((p) => !p.advanced)) $("#fields").remove();

  // ── render ──────────────────────────────────────────────────────────────

  function render() {
    $("#file-list").replaceChildren(...items.map(chip));
    $("#drop").classList.toggle("compact", items.length > 0);
    const note = $("#files-note");
    if (rejected.length) {
      const kinds = [...new Set(rejected.map((r) => r.kind))];
      note.replaceChildren(`Left out ${plural(rejected.length, "file")} that ${rejected.length === 1 ? "isn't" : "aren't"} ${[...TAKES].map((k) => countOf(k, 1).replace(/^1 /, "")).join(" or ")}. `);
      for (const kind of kinds) {
        const tools = toolsFor(kind);
        if (!tools.length) continue;
        note.append(`${kindLabel(kind)} tools: `);
        tools.slice(0, 3).forEach((t, i) => note.append(i ? ", " : "", el("a", { href: t.url, textContent: t.title })));
        note.append(". ");
      }
      note.hidden = false;
    } else {
      note.hidden = true;
    }

    const ready = items.filter((i) => i.token && TAKES.has(i.kind));
    const pending = items.filter((i) => i.status === "uploading").length;
    form.hidden = items.length === 0;
    scheduleEstimate();
    const run = $("#run");
    const need = Math.max(1, TOOL.min_inputs);
    run.disabled = running || pending > 0 || ready.length < need;
    run.textContent = pending ? `Uploading ${plural(pending, "file")}…`
      : ready.length < need ? `Add ${plural(need - ready.length, "more file")}`
      : `${TOOL.title}${ready.length > 1 ? ` · ${plural(ready.length, "file")}` : ""}`;
  }

  // ── cost estimate ───────────────────────────────────────────────────────

  let estimateTimer = null;
  let estimateSeq = 0;
  let estimateKey = "";

  function askEstimate() {
    if (!TOOL.estimates) return;
    const line = $("#estimate");
    // video tools are priced by the first recording, image tools by every image
    const ready = items.filter((i) => i.token && i.kind === TOOL.kind);
    const picked = TOOL.kind === "image" ? ready : ready.slice(0, 1);
    if (!picked.length) { estimateKey = ""; estimateSeq++; line.hidden = true; return; }  // a reply in flight is stale
    const body = new FormData();
    for (const it of picked) body.append("token", it.token);
    for (const p of TOOL.params) {
      const input = form.elements[p.name];
      if (input) body.append(p.name, p.type === "bool" ? String(input.checked) : input.value);
    }
    const key = [...body.entries()].join("&");
    if (key === estimateKey) return;
    estimateKey = key;
    const mine = ++estimateSeq;
    apiFetch(`/api/tools/${TOOL.slug}/estimate`, { method: "POST", body, headers: { "X-CSRFToken": csrfToken() } })
      .then((res) => res.json())
      .then((data) => {
        if (mine !== estimateSeq) return;  // a newer ask is in flight
        line.replaceChildren();
        const text = data.estimate || "";
        line.textContent = !text || text.startsWith("No") ? text : `Estimated OpenAI cost: ${text}`;
        line.hidden = !data.estimate;
      })
      .catch((err) => {
        if (mine !== estimateSeq) return;
        if (err.login) { showSignedOut(line, err.login); line.hidden = false; } else line.hidden = true;
      });
  }

  function scheduleEstimate() {
    clearTimeout(estimateTimer);
    estimateTimer = setTimeout(askEstimate, 400);
  }
  form.addEventListener("input", scheduleEstimate);
  form.addEventListener("change", scheduleEstimate);

  // ── run ─────────────────────────────────────────────────────────────────

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const used = items.filter((i) => i.token && TAKES.has(i.kind));
    const body = new FormData();
    for (const item of used) body.append("order", item.token);
    for (const p of TOOL.params) {
      const input = form.elements[p.name];
      body.append(p.name, p.type === "bool" ? String(input.checked) : input.value);
    }
    running = true;
    render();
    const status = $("#run-status");
    const live = $("#live");
    status.textContent = "Starting…";
    live.hidden = false;
    $("#live-log").replaceChildren();
    $("#live-progress").textContent = "";
    const started = performance.now();
    try {
      const res = await apiFetch(`/api/tools/${TOOL.slug}/run`, { method: "POST", body, headers: { "X-CSRFToken": csrfToken() } });
      let payload = await res.json().catch(() => ({ error: `Server answered ${res.status}` }));
      if (!res.ok) {
        const refused = new Error(payload.error || `Server answered ${res.status}`);
        refused.settings = payload.settings; // no usable OpenAI key: point at where to add one
        throw refused;
      }
      if (res.status === 202) {
        payload = await followRun(payload.status, (run, log) => {
          $("#live-log").replaceChildren(...log.slice(-6).map((l) => el("li", { className: `live-${l.level}`, textContent: l.text })));
          $("#live-progress").textContent = run.progress || "";
          status.textContent = `${run.state === "queued" ? "Waiting for the GPU" : "Working"}… ${fmtElapsed(run.elapsed)}`;
        });
      }
      const secs = (performance.now() - started) / 1000;
      const failed = payload.outcomes.filter((o) => !o.ok).length;
      status.textContent = failed ? `Finished with ${plural(failed, "problem")} in ${fmtElapsed(secs)}` : `Done in ${fmtElapsed(secs)}`;
      showResult(payload, used.length, secs);
    } catch (err) {
      if (err.login) {
        showSignedOut(status, err.login);
      } else {
        status.textContent = `That didn't work: ${err.message}`;
        if (err.settings) status.append(" ", el("a", { href: err.settings, textContent: "Open Settings" }));
      }
    } finally {
      running = false;
      live.hidden = true;
      render();
    }
  });

  function showResult(payload, inputCount, secs) {
    const results = $("#results");
    for (const earlier of results.querySelectorAll("details.result")) earlier.open = false;

    const files = payload.outcomes.flatMap((o) => o.files);
    const when = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    const summary = el("summary", { className: "result-head" },
      el("span", { className: "result-title", textContent: files.length ? plural(files.length, "result") : "Details" }),
      el("span", { className: "result-meta", textContent: `from ${plural(inputCount, "file")} · ${fmtElapsed(secs)} · ${when}` }));
    if (files.length > 1) {
      const zip = el("a", { className: "btn-quiet", href: payload.zip, textContent: "Download all" });
      zip.addEventListener("click", (ev) => ev.stopPropagation());
      summary.append(zip);
    }
    const block = el("details", { className: "result", open: true }, summary);

    for (const s of payload.skipped) block.append(el("p", { className: "result-note", textContent: `Skipped ${s.input}: ${s.reason}` }));
    for (const o of payload.outcomes) {
      const box = el("div", { className: "outcome" + (o.ok ? "" : " bad") });
      if (o.input || !o.ok) box.append(el("h3", { className: "outcome-title", textContent: (o.ok ? "" : "Couldn't do ") + (o.input || "this") }));
      if (o.error) box.append(el("p", { className: "outcome-error", textContent: o.error }));
      for (const m of o.messages || []) box.append(el("p", { className: "result-note", textContent: m }));
      if (o.data != null) box.append(dataView(o.data));
      if (o.files.length) box.append(el("ul", { className: "outputs" }, ...o.files.map((f) => outputCard(f, payload.job))));
      block.append(box);
    }

    // next steps: tools for what came out, carrying the results along
    const byKind = {};
    for (const f of files) if (f.kind) (byKind[f.kind] ||= []).push(f);
    const next = Object.entries(byKind).flatMap(([kind, list]) =>
      toolsFor(kind).filter((t) => t.slug !== TOOL.slug && list.length >= t.min_inputs).map((t) => [t, list]));
    if (next.length) {
      const row = el("div", { className: "next" }, el("span", { className: "next-label", textContent: "Keep going with the results" }));
      for (const [t, list] of next.slice(0, 6)) {
        const b = el("button", { type: "button", className: "chip-tool", textContent: t.title, title: t.blurb });
        b.addEventListener("click", () => carry(list.map((f) => ({
          name: f.name, size: f.size, token: `reuse:${payload.job}/${f.path}`, kind: f.kind,
          summary: f.summary, details: f.details, fromResult: true, thumb: f.preview ? `${f.url}?inline=1` : null,
        })), t.url));
        row.append(b);
      }
      block.append(row);
    }
    results.prepend(block);
    const top = block.getBoundingClientRect().top;
    if (top > window.innerHeight * 0.6) block.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function outputCard(f) {
    const card = el("li", { className: "output" });
    if (f.preview) {
      card.append(el("a", { className: "output-preview", href: `${f.url}?inline=1`, target: "_blank", rel: "noopener" },
        el("img", { src: `${f.url}?inline=1`, alt: f.name, loading: "lazy" })));
    }
    card.append(el("div", { className: "output-body" },
      el("span", { className: "output-name", title: f.path, textContent: f.name }),
      el("span", { className: "output-sub", textContent: f.kind && f.summary ? f.summary : fmtSize(f.size) }),
      el("span", { className: "output-actions" },
        el("a", { href: f.url, textContent: "Download" }),
        el("a", { href: `${f.url}?inline=1`, target: "_blank", rel: "noopener", textContent: "Open" }))));
    return card;
  }

  // ── wiring ──────────────────────────────────────────────────────────────

  items = U.takeCarried();
  accept(items);
  acceptDrops($("#drop"), add);
  $("#files").addEventListener("change", (ev) => { add([...ev.target.files]); ev.target.value = ""; });
  render();
})();
