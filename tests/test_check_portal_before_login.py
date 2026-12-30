"""The portal check before login: what passes, and what must not pass for a similar answer."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import pytest

from tools import check_portal_before_login as check

PAGE = b'<!doctype html><div id="root"></div><script type="module" crossorigin src="/assets/index-1.js"></script>'
GOOD = {
    "/": (200, "text/html", PAGE),
    "/assets/index-1.js": (200, "application/javascript", b"export{}"),
    "/readyz": (200, "application/json", b'{"status":"ready"}'),
    "/v1/session": (401, "application/problem+json", b'{"code":"AUTH-0050"}'),
}


@pytest.fixture
def portal():
    seen, answers = [], dict(GOOD)

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            seen.append((self.command, self.path, self.headers.get("Authorization")))
            status, media, body = answers.get(self.path, (200, "text/html", PAGE))
            self.send_response(status)
            self.send_header("Content-Type", media)
            if status == 302:
                self.send_header("Location", "/")
            self.end_headers()
            self.wfile.write(body)
        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = answer

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", answers, seen
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_a_ready_portal_passes_with_reads_only_and_no_token(portal, capsys):
    url, _, seen = portal
    assert check.main(["--url", url]) == 0
    assert capsys.readouterr().out.splitlines() == ["PASS page", "PASS ready", "PASS session"]
    assert seen == [("GET", path, None) for path in ("/", "/assets/index-1.js", "/readyz", "/v1/session")]


@pytest.mark.parametrize("name,path,answer", [
    ("page", "/", (200, "text/html", b"<h1>It works</h1>")),
    ("page", "/", (302, "text/html", b"")),
    ("page", "/assets/index-1.js", (200, "text/html", PAGE)),  # a missing script answered with the page
    ("page", "/assets/index-1.js", (404, "text/plain", b"")),
    ("ready", "/readyz", (200, "text/html", PAGE)),  # a server without the route answers with the page
    ("ready", "/readyz", (503, "application/json", b'{"status":"not_ready","reason":"identity"}')),
    ("ready", "/readyz", (200, "application/json", b'["ready"]')),
    ("session", "/v1/session", (200, "application/json", json.dumps({"subjectId": "x"}).encode())),
    ("session", "/v1/session", (401, "text/html", b"")),  # some other server's refusal
    ("session", "/v1/session", (503, "application/problem+json", b'{"code":"AUTH-0050"}')),
])
def test_each_wrong_answer_fails_its_own_check(portal, capsys, name, path, answer):
    url, answers, _ = portal
    answers[path] = answer
    assert check.main(["--url", url]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in lines if line.split()[1].rstrip(":") == name] == ["FAIL"]
    assert sum(line.startswith("PASS") for line in lines) == 2


def test_no_server_is_a_failure(capsys):
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = server.server_port
    server.server_close()
    assert check.main(["--url", f"http://127.0.0.1:{port}", "--timeout", "3"]) == 1
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == ["FAIL"] * 3


@pytest.mark.parametrize("arguments", [
    ["--url", "http://portal.example"], ["--url", "https://user:x@localhost"], ["--url", "portal.example"],
    ["--url", "https://portal.example/path"], ["--url", "https://portal.example/?a=1"],
    ["--url", "https://portal.example", "--ca", "missing-authority.pem"],
])
def test_an_unsafe_address_or_authority_is_refused_before_any_request(arguments, capsys):
    assert check.main(arguments) == 2
    assert "REFUSED" in capsys.readouterr().err
