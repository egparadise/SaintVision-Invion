"""Which paths the browser asks for, and which of them anything actually serves.

This exists because I measured it twice by hand and got it wrong twice, in the
same direction. First against a control-plane that turned out to be far behind
the one under review, then with a pattern that matched ``@app.`` and ``@router.``
while the kernel registers its routes on ``@api.`` inside a factory. Both errors
inflated the gap, and an inflated gap argues for building things that already
exist.

So the extraction is a tested function rather than a regex typed at a prompt. The
decorator forms it must handle are the ones it previously missed.

    python tools/route_coverage.py --served . --served ../codex-workspace-bridge \\
        --client apps/web/src

``--served`` may be given more than once: a deployment is normally several trees,
and asking "does anything serve this" is a different question from "does this one
tree serve it".

What it cannot tell you: whether a served path means the same thing to both
sides. Matching ``/v1/runs/{id}/result`` proves a route exists at that shape, not
that its response is what the screen expects.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

# Deliberate exclusions are reported even when the web client stops calling them.
# A remaining browser call to any of them is still an error.
EXCLUDED = {
    ("POST", "/v1/nodes"): "Device enrollment requires certificate provisioning.",
    ("POST", "/v1/nodes/{}/heartbeats"): "Only authenticated observer challenges prove liveness.",
    ("POST", "/v1/nodes/liveness-sweeps"): "Only the observer may evaluate missed heartbeats.",
    ("POST", "/v1/discovery/candidates/{}/admission"): "Discovery cannot issue device credentials.",
}

LIMITATION = (
    "Static path shapes only; dynamic prefixes may be omitted. HTTP methods, "
    "payloads, authentication, live availability and operating acceptance are not verified."
)


def registered_operations(api) -> set[tuple[str, str]]:
    """Inspect the constructed application, not every Python file in its tree.

    BusinessDispatch deliberately exposes only a subset of the business app.
    Respect its selection and shadowing instead of unioning both full apps.
    OpenAPI expands FastAPI's included routers, including lazy wrappers.
    """
    from inv.business_surface import BusinessDispatch
    from starlette.routing import WebSocketRoute

    def operations(app):
        return {(method.upper(), normalise(path)) for path, item in app.openapi()["paths"].items()
                for method in item if method.upper() in {"GET","HEAD","POST","PATCH","PUT","DELETE","OPTIONS"}}

    http = operations(api)
    websocket = set()
    for route in api.routes:
        # Older FastAPI flattens includes; newer versions expose effective
        # contexts. Use the resolved Starlette route so include prefixes survive.
        contexts = getattr(route, 'effective_route_contexts', None)
        candidates = [context.starlette_route for context in contexts()] if callable(contexts) else [route]
        websocket.update(normalise(candidate.path) for candidate in candidates
                         if isinstance(candidate, WebSocketRoute))
    for middleware in api.user_middleware:
        if middleware.cls is BusinessDispatch:
            business = middleware.kwargs['business']
            selected = {(method, normalise(route.path)) for route in
                        BusinessDispatch(None, business).routes for method in route.methods}
            available = operations(business)
            http = (http - selected) | (selected & available)
    return {(method,path) for method,path in http | {("WS", p) for p in websocket} if path.startswith("/v1/")}


def registered_routes(api) -> set[str]:
    return {path for _,path in registered_operations(api)}


def configured_routes() -> set[tuple[str, str]]:
    from saintvision.server import create_app
    return registered_operations(create_app())


def browser_operations(root):
    """Resolve client calls with the web project's pinned TypeScript parser."""
    import subprocess
    run = subprocess.run(["node", str(Path(__file__).with_name("browser_routes.cjs")), str(root.resolve())],
                         capture_output=True, text=True, timeout=60, check=True)
    result = json.loads(run.stdout)
    return {(m,normalise(path)) for m,path in result["calls"]}, result["unresolved"]


#: Route decorators. ``@api.get`` is here because the kernel builds its
#: application inside a factory and names it ``api``; missing that form is what
#: made a 54-route service look like a 10-route one.
_DECORATOR = re.compile(
    r"@(?:\w+)\.(get|post|put|patch|delete|websocket)\(\s*f?[\"']([^\"']+)[\"']"
)
#: A router's prefix applies to every path it declares.
_PREFIX = re.compile(r"APIRouter\([^)]*prefix\s*=\s*[\"']([^\"']+)", re.DOTALL)
#: Literal paths in client source, including the head of an interpolated one.
_CLIENT = re.compile(r"""[\"'`](/v1/[A-Za-z0-9_\-/{}$:.]*)[\"'`]""")
_CLIENT_HEAD = re.compile(r"""[\"'`](/v1/[^\"'`]*?)\$\{""")
# Client trees also contain deployment descriptions. A quoted ``location``
# property is configuration data, not a request made by the browser.
_DEPLOYMENT_LOCATION_FIELD = re.compile(r"\blocation\s*:\s*[\"'`]$")
# The Nginx template in deploymentEngine.ts uses directive lines such as
# ``location ~ ^/v1/...``. Keep those shapes out of the client-request set.
_NGINX_LOCATION_DIRECTIVE = re.compile(r"^\s*location\s+(?:~\s*)?\^?\s*$")
#: A template hole glued directly onto a path segment, e.g. ``${prj}runs`` where
#: ``prj`` already ends in ``projects/<id>/``. The leftover ``{}runs`` is a tool
#: artefact, not a path the SPA asks for.
_GLUED_HOLE = re.compile(r"\{\}(?=[A-Za-z])")
#: A hole glued to the end of a segment: ``resolve${query}`` → ``resolve{}``.
_TRAILING_GLUED_HOLE = re.compile(r"(?<=[A-Za-z0-9_\-])\{\}$")


def normalise(path: str) -> str:
    """Collapse every parameter spelling to one, so paths compare.

    ``/v1/runs/{run_id}``, ``/v1/runs/${runId}`` and ``/v1/runs/{id}`` are the
    same route named three ways by three languages.
    """
    path = re.sub(r"\$\{[^}]*\}", "{}", path)
    path = re.sub(r"\{[^}]*\}", "{}", path)
    path = re.sub(r"//+", "/", path)
    return path.rstrip("/") or "/"


def served_routes(text: str) -> set[str]:
    """Routes one Python source file declares, prefix applied."""
    prefix_match = _PREFIX.search(text)
    prefix = prefix_match.group(1) if prefix_match else ""
    return {normalise(prefix + path) for _, path in _DECORATOR.findall(text)}


def _flatten_template_holes(text: str) -> str:
    """Rewrite every ``${...}`` inside a backtick template literal to ``${x}``.

    Found 2026-09-22 (PR #36 review): the literal/head regexes only allow a
    hole made of identifier characters, so ``/v1/nodes/${encodeURIComponent(id)}``
    -- a hole containing a *call* -- matched nothing, and the fallback head
    ``/v1/nodes/`` ends in ``/`` and is dropped as a prefix. The path vanished
    and the scan reported 0 unserved: a false green over 13 distinct SPA paths.
    Holes are parsed with brace balancing (nested ``{}`` and nested template
    literals inside the hole are consumed), so what is inside no longer matters.
    A query string after the path (``...?path=${x}``) is cut at ``?`` for
    ``/v1`` literals: the route is the part before it.
    """
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch != "`":
            out.append(ch); i += 1; continue
        # inside a template literal
        j = i + 1
        body: list[str] = []
        while j < n and text[j] != "`":
            if text[j] == "\\" and j + 1 < n:
                body.append(text[j:j + 2]); j += 2; continue
            if text.startswith("${", j):
                depth, k = 1, j + 2
                while k < n and depth:
                    c = text[k]
                    if c == "`":  # nested template literal inside the hole
                        k += 1
                        while k < n and text[k] != "`":
                            k += 2 if text[k] == "\\" else 1
                    elif c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                    k += 1
                body.append("${x}"); j = k; continue
            body.append(text[j]); j += 1
        literal = "".join(body)
        if literal.startswith("/v1/") and "?" in literal:
            literal = literal.split("?", 1)[0]
        out.append("`" + literal + "`")
        i = j + 1
    return "".join(out)


def client_paths(text: str) -> set[str]:
    """``/v1`` paths a client source file mentions.

    A bare ``/v1`` base-URL constant is not a call and is dropped, and a
    template hole fused to the next segment (``/v1/{}runs`` from ``/v1/${prj}runs``,
    where ``prj`` already ends in ``projects/<id>/``) is a tool artefact rather
    than a request, so it is dropped too rather than reported as unserved.
    """
    def is_deployment_location(match: re.Match[str]) -> bool:
        line_start = text.rfind("\n", 0, match.start(1)) + 1
        prefix = text[line_start:match.start(1)]
        return bool(
            _DEPLOYMENT_LOCATION_FIELD.search(prefix)
            or _NGINX_LOCATION_DIRECTIVE.fullmatch(prefix)
        )

    text = _flatten_template_holes(text)

    # Full literal/template matches retain the path after interpolation. Do not
    # treat a quoted Nginx ``location`` field as a browser request.
    found = {
        normalise(match.group(1))
        for match in _CLIENT.finditer(text)
        if not is_deployment_location(match)
    }

    # Some templates splice query strings after a complete endpoint, e.g.
    # ``/v1/storage/resolve${query}``; the fallback is useful there. But a head
    # ending in ``/`` before an interpolated path segment is only a prefix, not
    # a separate endpoint (``/v1/workspaces/${id}/terminal-tickets``).
    for match in _CLIENT_HEAD.finditer(text):
        head = match.group(1)
        if head.endswith("/") or is_deployment_location(match):
            continue
        found.add(normalise(head))
    # A hole glued to the END of a segment (``/v1/storage/resolve${query}``,
    # ``.../attempts${cursor}``) is a query/suffix splice, not a new segment:
    # credit the endpoint before it instead of reporting ``resolve{}`` as unserved.
    found = {_TRAILING_GLUED_HOLE.sub("", p) for p in found}
    return {
        p
        for p in found
        if p.startswith("/v1/") and not _GLUED_HOLE.search(p)
    }


def scan_served(root: Path) -> set[str]:
    routes: set[str] = set()
    for path in root.rglob("*.py"):
        if any(part in {".work", "node_modules", "__pycache__"} for part in path.parts):
            continue
        routes |= served_routes(path.read_text(encoding="utf-8", errors="replace"))
    return routes


def scan_client(root: Path) -> set[str]:
    paths: set[str] = set()
    for pattern in ("*.ts", "*.tsx", "*.js", "*.jsx"):
        for path in root.rglob(pattern):
            if "node_modules" in path.parts:
                continue
            paths |= client_paths(path.read_text(encoding="utf-8", errors="replace"))
    return paths


def write_report(path: Path):
    """Only count observed 2xx writes in tests with passing setup, call and teardown."""
    from xml.etree import ElementTree as xml
    routes, passed = set(), {}
    for case in xml.parse(path).iter("testcase"):
        if any(case.find(status) is not None for status in ("failure", "error", "skipped")):
            continue
        for prop in case.findall("./properties/property"):
            if prop.get("name") == "integrated.inventory":
                routes.update(json.loads(prop.attrib["value"]))
            if prop.get("name") == "integrated.write":
                status, operation = json.loads(prop.attrib["value"])
                if 200 <= status < 300:
                    passed.setdefault(operation, set()).add(case.attrib["name"])
    return {"inventory":sorted(routes), "unproved":sorted(routes - passed.keys()),
            "passed":{op:sorted(cases) for op,cases in passed.items() if op in routes}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--served", action="append", type=Path)
    mode.add_argument("--configured-surface", action="store_true",
                      help="Use the validated INV_API_CONFIG factory; never scan demo source")
    mode.add_argument("--write-junit", type=Path, help="Require a successful integrated test for every write")
    parser.add_argument("--client", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    if args.write_junit:
        report = write_report(args.write_junit)
        print(json.dumps(report, indent=2))
        return 2 if not report["inventory"] else int(bool(report["unproved"]))
    if not args.client or not args.client.is_dir() or any(not root.is_dir() for root in args.served or []):
        parser.error('Client and source inputs must be existing directories')
    if args.configured_surface:
        try:
            configured = configured_routes()
            requests, unresolved = browser_operations(args.client)
            per_tree = {"configured-factory": {path for _,path in configured}}
        except Exception:
            # Configuration/database failures can contain private file names or
            # credentials. Never print them or fall back to source-tree scans.
            parser.exit(2, 'Configured factory validation failed; no source fallback performed.\n')
    else:
        per_tree = {str(root): scan_served(root) for root in args.served}
    served = set().union(*per_tree.values()) if per_tree else set()
    wanted = scan_client(args.client)
    if args.configured_surface:
        wanted = {path for _, path in requests}
        missing = sorted(f"{verb} {path}" for verb, path in requests - configured) + unresolved
        missing += sorted(f"unexpectedly exposed: {m} {p}" for m,p in configured.intersection(EXCLUDED))
    else:
        missing = sorted(wanted - served)
    exit_code = 2 if not wanted else (1 if missing else 0)

    if args.json:
        print(json.dumps(
            {
                "servedByTree": {k: sorted(v) for k, v in per_tree.items()},
                "clientPaths": sorted(wanted),
                "clientOperations": sorted(requests) if args.configured_surface else None,
                "servedOperations": sorted(configured) if args.configured_surface else None,
                "assessment": "inconclusive-no-client-paths" if not wanted else "compared",
                "unserved": missing,
                "excluded": {f"{m} {p}": why for (m,p),why in EXCLUDED.items()} if args.configured_surface else {},
                "measurement": "configured-factory" if args.configured_surface else "source-declarations",
                "operationalAcceptanceAssessed": False,
                "limitations": ("Static client call analysis against the configured server. Payloads and authorization "
                                "require separate tests.") if args.configured_surface else LIMITATION,
            },
            indent=2,
        ))
        return exit_code

    for root, routes in per_tree.items():
        print(f"  {len(routes):4} routes  {root}")
    print(f"  {len(served):4} distinct once combined")
    print(f"  {len(wanted):4} paths the client asks for")
    print(f"  {len(missing):4} unserved\n")
    for path in missing:
        print(f"    {path}")
    if not wanted:
        print('INCONCLUSIVE: no client paths discovered; coverage was not assessed.')
    print('\n' + LIMITATION)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
