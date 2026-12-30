"""Read-only look at a running portal, before anybody logs in.

Three questions, each answered by the product server itself:

* page: does it serve the built portal page, and the script that page names as a script?
* ready: does `/readyz` say `ready`?  A web server that answers every unknown path with the page
  returns 200 here too, so the body decides, not the status.
* session: does `/v1/session` refuse a caller without a token, with the product's own error code?

Only GET is sent, without a token, and no redirect is followed.  TLS is always verified; name the
site's own authority with --ca.  Nothing here logs in: what a person sees after login is checked
in the acceptance procedure (deploy/intranet/portal/IDP-CUTOVER.md).

Exit codes: 0 all three hold, 1 at least one does not, 2 the address was refused.
"""

from __future__ import annotations

import argparse
import json
import re
import ssl
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

LIMIT = 4 * 1024 * 1024
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def reader(base: str, ca: str | None, timeout: float):
    # Not the environment's proxy: the answer has to come from the named server.
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=ca)))

    def get(path: str):
        try:
            response = opener.open(base + path, timeout=timeout)
        except urllib.error.HTTPError as error:
            response = error  # an answer all the same; 401 is the one the session check wants
        with response:
            media = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            return response.status, media, response.read(LIMIT)
    return get


def document(body: bytes) -> dict:
    try:
        value = json.loads(body)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def page(get) -> str | None:
    status, media, body = get("/")
    text = body.decode("utf-8", "replace")
    script = re.search(r'src="(/assets/[^"]+\.js)"', text)
    if status != 200 or media != "text/html" or '<div id="root">' not in text or not script:
        return f"the first page is not the built portal page (HTTP {status}, {media or 'no type'})"
    status, media, body = get(script.group(1))
    if status != 200 or "javascript" not in media or not body:
        return f"the script the page names is not served as a script (HTTP {status}, {media or 'no type'})"
    return None


def ready(get) -> str | None:
    status, _, body = get("/readyz")
    value = document(body)
    if status == 200 and value.get("status") == "ready":
        return None
    return f"the server does not say it is ready (HTTP {status}, {value.get('reason') or value.get('code') or 'no reason given'})"


def session(get) -> str | None:
    status, _, body = get("/v1/session")
    code = document(body).get("code")
    if status == 401 and code == "AUTH-0050":
        return None
    return f"a caller without a token was not refused by the product (HTTP {status}, {code or 'no code'})"


CHECKS = (("page", page), ("ready", ready), ("session", session))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--url", required=True, help="portal address, for example https://portal.example")
    parser.add_argument("--ca", help="PEM file of the authority that issued the portal certificate")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)
    parts = urlsplit(args.url)
    if (parts.scheme not in {"https", "http"} or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.path not in {"", "/"}):
        print("REFUSED: give only the scheme, host and port of the portal", file=sys.stderr)
        return 2
    if parts.scheme == "http" and parts.hostname not in LOOPBACK:
        print("REFUSED: plain http is accepted for this machine only", file=sys.stderr)
        return 2
    try:
        get = reader(f"{parts.scheme}://{parts.netloc}", args.ca, args.timeout)
    except (OSError, ssl.SSLError) as error:
        print(f"REFUSED: the --ca file cannot be used ({type(error).__name__})", file=sys.stderr)
        return 2
    failures = 0
    for name, check in CHECKS:
        try:
            problem = check(get)
        except OSError as error:  # URLError, TLS and timeouts are all OSError
            problem = f"no usable answer ({getattr(error, 'reason', None) or type(error).__name__})"
        failures += problem is not None
        print(f"{'FAIL' if problem else 'PASS'} {name}" + (f": {problem}" if problem else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
