"""The real waitress server, with the options `utileefy serve` uses, hands proxy headers to Django.

Waitress drops X-Forwarded-* from untrusted peers by default. Django has to see them: laptop
mode refuses any proxied request (web.auth), and behind a trusted proxy https and the client
address are read from them (settings.TRUST_PROXY).
"""

from __future__ import annotations

import json
import threading
import urllib.request

import pytest

waitress = pytest.importorskip("waitress")
from waitress.server import create_server  # noqa: E402

from utileefy.web import server  # noqa: E402

SEEN = ("HTTP_X_FORWARDED_FOR", "HTTP_X_FORWARDED_PROTO", "HTTP_CF_CONNECTING_IP", "REMOTE_ADDR")


def echo(environ, start_response):
    body = json.dumps({k: environ.get(k) for k in SEEN}).encode()
    start_response("200 OK", [("Content-Type", "application/json")])
    return [body]


@pytest.fixture
def running():
    srv = create_server(echo, host="127.0.0.1", port=0, **server.waitress_options())
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.effective_port}/"
    srv.close()


def get(url, **headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=5) as res:
        return json.loads(res.read())


def test_forwarded_headers_reach_the_app(running):
    seen = get(running, **{"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https",
                           "CF-Connecting-IP": "203.0.113.9"})
    assert seen["HTTP_X_FORWARDED_FOR"] == "198.51.100.7"
    assert seen["HTTP_X_FORWARDED_PROTO"] == "https"
    assert seen["HTTP_CF_CONNECTING_IP"] == "203.0.113.9"


def test_waitress_does_not_rewrite_the_peer_address(running):
    # Django decides whom to believe; waitress must not swap REMOTE_ADDR for a header value.
    assert get(running, **{"X-Forwarded-For": "198.51.100.7"})["REMOTE_ADDR"] == "127.0.0.1"
