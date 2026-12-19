"""Refuse an oversized or unaffordable request before its body is read.

The per-file and space checks in the views run after Django has spooled the whole
request to disk, so one request could already have filled it. This runs first,
on the declared Content-Length alone, and before CsrfViewMiddleware.

Upload paths (stage and run) may carry up to 4 GB, judged against the person's
space and, on the VM, the disk floor. Every other POST or PUT, signed in or not,
is capped at 1 MB: a sign-in or admin login form is tiny, and an anonymous body
sent with a forged CSRF cookie would otherwise be parsed in full.

What actually keeps anonymous visitors out is require_login, which runs before
CSRF's process_view reads POST; the 401 here is belt and braces, so an upload
path never even judges an anonymous body's size.
"""

from __future__ import annotations

import re

from django.conf import settings
from django.http import JsonResponse

from utileefy.accounts import access, space

GUARDED = re.compile(r"^/api/(stage|tools/[^/]+/run|run/.+)$")
TOO_MUCH = "That's more than 4 GB in one go. Send fewer or smaller files."
TOO_LARGE = "That request is too large."


def _declared_length(request) -> int | None:
    """The Content-Length header as a number; None when missing or not one."""
    try:
        size = int(request.META.get("CONTENT_LENGTH", ""))
    except ValueError:
        return None
    return size if size >= 0 else None


def guard(get_response):
    def middleware(request):
        if request.method in ("POST", "PUT") and not GUARDED.match(request.path):
            # No header means no body Django will read; only a declared large one is refused.
            size = _declared_length(request)
            if size is not None and size > settings.SMALL_REQUEST_MAX_BYTES:
                return JsonResponse({"error": TOO_LARGE}, status=413)
        elif request.method in ("POST", "PUT"):
            # Nobody signed in: say so first, before any size is judged or any body parsed.
            if access.sign_in_mode() != "laptop" and not request.user.is_authenticated:
                return JsonResponse({"error": "login required", "login": "/auth/login"}, status=401)
            size = _declared_length(request)
            if size is None:
                return JsonResponse({"error": "Upload size unknown."}, status=411)
            if size > settings.UPLOAD_REQUEST_MAX_BYTES:
                return JsonResponse({"error": TOO_MUCH}, status=413)
            # Laptop mode signs the local admin in later, and has no space limit or floor.
            person = access.current_person(request) if access.sign_in_mode() != "laptop" else None
            # The disk floor sees it doubled (the body is spooled, then saved to the job
            # folder); the person's own space sees it once.
            message = space.check(person, size, floor_bytes=size * 2, request=request)
            if message:
                return JsonResponse({"error": message}, status=507)
        return get_response(request)

    return middleware
