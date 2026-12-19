"""``utileefy serve``: run the UI with waitress (a production WSGI server).

One process with a pool of threads, on purpose: background runs and their
progress live in this process's memory (see web/runs.py), so it must not be
forked into several workers.
"""

from __future__ import annotations

import os
import threading
import time
import webbrowser

# Big enough for long recordings dropped in the UI.


def setup() -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "utileefy.web.settings")
    import django

    django.setup()


def migrate() -> None:
    from django.core.management import call_command

    call_command("migrate", interactive=False, verbosity=0)
    from utileefy.accounts import usage

    usage.fail_orphans()
    from utileefy.accounts import signin

    signin.prepare()


def waitress_options() -> dict:
    """What waitress is told besides where to listen.

    Waitress drops X-Forwarded-* from peers it doesn't trust, and it trusts none by default.
    Django must still see them: laptop mode refuses any proxied request (web.auth), and with
    UTILEEFY_TRUST_PROXY https and the client address are read from them. Django decides whom
    to believe, so waitress passes them through untouched and never rewrites the peer address.
    """
    from django.conf import settings

    return {
        "max_request_body_size": settings.UPLOAD_REQUEST_MAX_BYTES,
        "channel_timeout": 300,
        "ident": "utileefy",
        "clear_untrusted_proxy_headers": False,
    }


def serve(port: int = 8765, open_browser: bool = True, host: str = "127.0.0.1", threads: int = 12) -> None:
    setup()
    migrate()
    from django.core.wsgi import get_wsgi_application
    from waitress import serve as waitress_serve

    from utileefy.web import jobs

    removed = jobs.sweep()

    def sweep_hourly() -> None:  # a server left running for weeks must still let go of old files
        while True:
            time.sleep(3600)
            try:
                jobs.sweep()
            except Exception as err:  # never let the sweeper die
                print(f"sweep failed: {err}", flush=True)

    threading.Thread(target=sweep_hourly, daemon=True, name="sweep").start()
    shown = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{shown}:{port}/"
    note = f", swept {removed} old" if removed else ""
    print(f"utileefy UI on {url}  (listening on {host}; jobs in {jobs.root()}{note})", flush=True)
    print("Ctrl+C to stop.", flush=True)
    if open_browser:
        threading.Timer(1.0, webbrowser.open, [url]).start()
    waitress_serve(
        get_wsgi_application(),
        host=host,
        port=port,
        threads=threads,
        **waitress_options(),
    )
