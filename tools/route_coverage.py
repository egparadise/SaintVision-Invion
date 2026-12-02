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
import ast
import collections
import itertools
import json
import re
from pathlib import Path

LIMITATION = (
    "Static path shapes only; dynamic prefixes may be omitted. HTTP methods, "
    "payloads, authentication, live availability and operating acceptance are not verified."
)


def registered_routes(api) -> set[str]:
    """Inspect the constructed application, not every Python file in its tree.

    BusinessDispatch deliberately exposes only a subset of the business app.
    Respect its selection and shadowing instead of unioning both full apps.
    OpenAPI expands FastAPI's included routers, including lazy wrappers.
    """
    from inv.business_surface import BusinessDispatch
    from starlette.routing import WebSocketRoute

    http = {normalise(path) for path in api.openapi()['paths']}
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
            selected = {normalise(route.path) for route in
                        BusinessDispatch(None, business).routes}
            available = {normalise(path) for path in business.openapi()['paths']}
            http = (http - selected) | (selected & available)
    return {path for path in http | websocket if path.startswith('/v1/')}


def configured_routes() -> set[str]:
    from inv.app import create_configured_app
    return registered_routes(create_configured_app())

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


#: ``const name: 'a' | 'b' = ...`` -- a binding TypeScript checks against a finite
#: literal union: the evidence that a later template hole ``${name}`` is one of
#: those path segments and nothing else.
_LITERAL_UNION_BINDING = re.compile(
    r"\b(?:const|let)\s+([A-Za-z_$][\w$]*)\s*:\s*"
    r"((?:['\"][\w\-]+['\"]\s*\|\s*)+['\"][\w\-]+['\"])(?!\s*\|)"
)

def _code_blocks(text: str) -> list[tuple[int, int]] | None:
    """``(open, close)`` offsets of every ``{...}`` in code, or ``None`` if unsure."""
    return _scan_code(text)[0]


def _scan_code(text: str) -> tuple[list[tuple[int, int]] | None, bytearray]:
    """Code blocks, and a mask that is 1 exactly where ``text`` is code.

    Strings, comments and template text are skipped; template holes are code. Any
    imbalance (a regex literal with a brace, JSX text with a stray quote) returns
    ``None`` blocks and the caller then trusts no binding in the file: scope that
    cannot be measured is not evidence. The mask is what keeps a declaration
    written in a comment or a string from being taken for one.
    """
    code = bytearray(len(text))
    blocks: list[tuple[int, int]] = []
    opened: list[int] = []
    # Mode stack: "code" or "template"; a hole pushes "code" with its brace depth.
    modes: list[tuple[str, int]] = [("code", 0)]
    i, n = 0, len(text)
    while i < n:
        mode, hole_depth = modes[-1]
        ch = text[i]
        if mode == "template":
            if ch == "\\":
                i += 2; continue
            if ch == "`":
                modes.pop(); i += 1; continue
            if text.startswith("${", i):
                modes.append(("code", len(opened))); i += 2; continue
            i += 1; continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end < 0 else end; continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                return None, code
            i = end + 2; continue
        if ch in "'\"":
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = j + 1; continue
        if ch == "`":
            modes.append(("template", 0)); i += 1; continue
        code[i] = 1
        if ch == "{":
            opened.append(i)
        elif ch == "}":
            if len(modes) > 1 and len(opened) == hole_depth:
                modes.pop()  # closes a template hole
            elif not opened:
                return None, code
            else:
                blocks.append((opened.pop(), i))
        i += 1
    return (blocks if not opened and len(modes) == 1 else None), code


class Unions:
    """``const``/``let`` bindings to a literal union, and the block scope around them."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.blocks, self.code = _scan_code(text)
        # A binding counts only when its keyword and its name are code: the same
        # words in a ``//`` or ``/* */`` comment, or inside a string, declare nothing.
        self.bindings = [
            (match.start(), match.group(1),
             tuple(sorted(set(re.findall(r"['\"]([\w\-]+)['\"]", match.group(2))))))
            for match in _LITERAL_UNION_BINDING.finditer(text)
            if self._complete_binding(match)
        ]

    def _complete_binding(self, match: re.Match[str]) -> bool:
        """The whole ``const name: 'a' | 'b' = `` is code, and the type ends at ``=``.

        Every character of the match except the quoted values themselves must be
        code, so a union written partly in a comment is not one. After the union,
        skipping only whitespace and comments, the next code must be the
        initializer's ``=``: ``'a' | 'b' /* note */ | string`` widens the type to
        any string, and ``'a' | 'b'[]`` is an array, so neither is a finite set.
        """
        values = {
            index
            for quoted in re.finditer(r"['\"][\w\-]+['\"]", match.group(2))
            for index in range(match.start(2) + quoted.start(), match.start(2) + quoted.end())
        }
        if any(not self.code[index] for index in range(match.start(), match.end())
               if index not in values and not self.text[index].isspace()):
            return False
        index = match.end()
        while index < len(self.text) and (self.text[index].isspace() or not self.code[index]):
            index += 1
        return (self.text.startswith("=", index)
                and not self.text.startswith(("==", "=>"), index))

    def _chain(self, offset: int) -> list[tuple[int, int]]:
        return [b for b in self.blocks or () if b[0] < offset < b[1]]

    def _innermost(self, offset: int) -> tuple[int, int] | None:
        chain = self._chain(offset)
        return max(chain, key=lambda b: b[0]) if chain else None

    def _shadowed(self, name: str, binding: int, hole: int,
                  binding_block: tuple[int, int] | None) -> bool:
        chain = self._chain(hole)
        word = re.escape(name)
        # A block between the binding's block and the hole whose header (a
        # function's or catch's parameter list) names it again.
        for start, _ in chain:
            if binding_block is not None and start <= binding_block[0]:
                continue
            boundary = max(self.text.rfind(c, 0, start) for c in ";{}")
            header = self.text[boundary + 1:start]
            if re.search(rf"[(,]\s*{word}\s*(?:[?:,)]|=(?![=>]))", header):
                return True
        # A redeclaration, or an arrow parameter, on the hole's scope chain.
        on_chain = set(chain)
        for match in re.finditer(
            rf"\b(?:const|let|var|function|class)\s+{word}\b|\b{word}\s*=>|\([^()]*\b{word}\b[^()]*\)\s*=>",
            self.text[binding + 1:hole],
        ):
            where = binding + 1 + match.start()
            block = self._innermost(where)
            if block is None or block in on_chain:
                return True
        return False

    def before(self, name: str, offset: int) -> tuple[str, ...] | None:
        """The values of the binding of ``name`` actually in scope at ``offset``.

        That is the nearest earlier binding whose block encloses the hole, with no
        parameter or redeclaration of the same name between them. A binding in an
        unrelated function -- or any binding, when the file's braces cannot be
        measured -- is not evidence, and the hole stays an unknown ``{}``.
        """
        if self.blocks is None:
            return None
        chain = self._chain(offset)
        for position, bound, values in reversed(self.bindings):
            if bound != name or position >= offset:
                continue
            block = self._innermost(position)
            if block is not None and block not in chain:
                continue
            return None if self._shadowed(name, position, offset, block) else values
        return None


def literal_unions(text: str) -> Unions:
    """Literal-union bindings of this file with their measured block scope."""
    return Unions(text)


def _binding_before(unions: Unions | None, name: str, offset: int) -> tuple[str, ...] | None:
    return unions.before(name, offset) if unions is not None else None


def _flatten_template_holes(text: str, unions: Unions | None = None,
                            expansions: dict[str, list[str]] | None = None) -> str:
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
        bound: dict[str, tuple[str, ...]] = {}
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
                hole = text[j + 2:k - 1].strip()
                values = _binding_before(unions, hole, j)
                if values:
                    bound[hole] = values
                    body.append(f"\x00{hole}\x00")
                else:
                    body.append("${x}")
                j = k; continue
            body.append(text[j]); j += 1
        literal = "".join(body)
        if literal.startswith("/v1/") and "?" in literal:
            literal = literal.split("?", 1)[0]
        if "\x00" in literal:
            # ``${targetAction}`` after ``const targetAction: 'drain' | 'resume'`` is
            # two requests, each of which must be served on its own.
            parts = literal.split("\x00")
            names = sorted(set(parts[1::2]))
            expanded = []
            for combination in itertools.product(*(bound[name] for name in names)):
                chosen = dict(zip(names, combination))
                expanded.append("".join(
                    chosen[part] if index % 2 else part for index, part in enumerate(parts)))
            if expansions is not None and literal.startswith("/v1/"):
                shape = "".join("${x}" if index % 2 else part for index, part in enumerate(parts))
                expansions[normalise(shape)] = sorted({normalise(e) for e in expanded})
            out.append(" ".join("`" + e + "`" for e in expanded))
        else:
            out.append("`" + literal + "`")
        i = j + 1
    return "".join(out)


def client_paths(text: str, expansions: dict[str, list[str]] | None = None) -> set[str]:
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

    text = _flatten_template_holes(text, literal_unions(text), expansions)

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


#: Router methods that register a route without a decorator.
_REGISTER_METHODS = {"add_api_route", "add_api_websocket_route"}


def _string_value(node: ast.AST, constants: dict[str, str]) -> str | None:
    """A module-level path expression: a literal, a name, or ``a + b`` of those."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _string_value(node.left, constants)
        right = _string_value(node.right, constants)
        return None if left is None or right is None else left + right
    return None


def _binding_counts(tree: ast.AST) -> "collections.Counter[str]":
    """How many times each name is bound anywhere in the module, in any scope."""
    counts: collections.Counter[str] = collections.Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            counts[node.id] += 1
        elif isinstance(node, ast.arg):
            counts[node.arg] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            counts[node.name] += 1
        elif isinstance(node, ast.alias):
            counts[(node.asname or node.name).split(".")[0]] += 1
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            counts.update(node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            counts[node.name] += 1
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            counts[node.name] += 1
        elif isinstance(node, ast.MatchMapping) and node.rest:
            counts[node.rest] += 1
    return counts


def _may_exit(statement: ast.stmt) -> bool:
    """Whether ``statement`` can leave the enclosing function (``return``/``raise``).

    Nested functions, lambdas and classes are not entered: their ``return`` leaves
    them, not the function being read.
    """
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    stack: list[ast.AST] = [statement]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Return, ast.Raise)):
            return True
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                stack.append(child)
    return False


class _ModuleRoutes:
    """What one module registers through ``add_api_route`` instead of a decorator.

    Card VF-CX-01 found the source scan reporting twelve served business routes as
    unserved: ``saintvision.api.v1.projects`` builds ``APIRouter(prefix="/v1")``
    and calls ``model_versions.register(router)``, whose body is
    ``router.add_api_route(REGISTER_PATH, ...)`` with ``REGISTER_PATH`` a module
    constant. The decorator regex sees none of that. The real router does.
    """

    def __init__(self, path: Path, text: str) -> None:
        self.path = path
        self.constants: dict[str, str] = {}
        self.prefixes: dict[str, str] = {}
        #: Routers whose prefix is not a literal this scan can evaluate. FastAPI
        #: registers ``prefix + path`` on them, so nothing on them is credited.
        self.unknown_prefix: set[str] = set()
        #: Paths registered on a module-level router, prefix applied.
        self.direct: set[str] = set()
        #: function name -> unprefixed paths it adds to the router it is given.
        self.deferred: dict[str, set[str]] = {}
        #: (sibling module, function, router name) calls made at module level.
        self.calls: list[tuple[str, str, str]] = []
        #: ``file:line`` of registrations whose path could not be resolved.
        self.unresolved: list[str] = []
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return
        siblings = set()
        # A name bound more than once anywhere in the file -- reassigned, augmented,
        # a parameter, a local, an import alias, a def -- is not a constant: the
        # literal it was first given may not be the value a route sees.
        bound = _binding_counts(tree)
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None:
                siblings.update(alias.asname or alias.name for alias in node.names)
            target, value = None, None
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target, value = node.targets[0], node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                target, value = node.target, node.value
            if not isinstance(target, ast.Name) or bound[target.id] != 1:
                continue
            text_value = _string_value(value, self.constants)
            if text_value is not None:
                self.constants[target.id] = text_value
            elif (isinstance(value, ast.Call) and getattr(value.func, "id", getattr(value.func, "attr", None)) == "APIRouter"):
                prefix: str | None = ""
                for keyword in value.keywords:
                    if keyword.arg == "prefix":
                        prefix = _string_value(keyword.value, self.constants)
                    elif keyword.arg is None:  # **options may carry a prefix
                        prefix = None
                if prefix is None:
                    self.unknown_prefix.add(target.id)
                    self.unresolved.append(f"{self.path}:{node.lineno} router prefix")
                else:
                    self.prefixes[target.id] = prefix
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                params = {arg.arg for arg in node.args.args}
                # Only an unconditional statement of the function body registers on
                # every call. One under ``if``/``for``/``try``/``with`` or in a nested
                # function may never run, so it is reported and withheld.
                # A statement after an unconditional ``return``/``raise`` never runs,
                # and one after a statement that only *may* return or raise runs
                # conditionally; neither is credited.
                top_level: set[int] = set()
                unreachable: set[int] = set()
                exit_seen = may_exit = False
                for statement in node.body:
                    if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                        if exit_seen:
                            unreachable.add(id(statement.value))
                        elif not may_exit:
                            top_level.add(id(statement.value))
                    if isinstance(statement, (ast.Return, ast.Raise)):
                        exit_seen = True
                    elif _may_exit(statement):
                        may_exit = True
                for call in ast.walk(node):
                    receiver = self._registration_receiver(call)
                    if receiver not in params:
                        continue
                    if id(call) in unreachable:
                        self.unresolved.append(f"{self.path}:{call.lineno} unreachable registration")
                        continue
                    if id(call) not in top_level:
                        self.unresolved.append(f"{self.path}:{call.lineno} conditional registration")
                        continue
                    path_value = self._registered_path(call)
                    if path_value is not None:
                        self.deferred.setdefault(node.name, set()).add(path_value)
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                call = node.value
                receiver = self._registration_receiver(call)
                if receiver in self.prefixes:
                    path_value = self._registered_path(call)
                    if path_value is not None:
                        self.direct.add(normalise(self.prefixes[receiver] + path_value))
                elif receiver is not None:
                    self.unresolved.append(f"{self.path}:{call.lineno} unknown router {receiver}")
                elif (isinstance(call.func, ast.Attribute)
                      and isinstance(call.func.value, ast.Name)
                      and call.func.value.id in siblings
                      and len(call.args) == 1
                      and isinstance(call.args[0], ast.Name)):
                    if call.args[0].id in self.prefixes:
                        self.calls.append((call.func.value.id, call.func.attr, call.args[0].id))
                    elif call.args[0].id in self.unknown_prefix:
                        self.unresolved.append(f"{self.path}:{call.lineno} router prefix")
            elif not isinstance(node, ast.ClassDef):
                # A module-level registration inside ``if``/``try``/``for`` is conditional.
                for call in ast.walk(node):
                    if self._registration_receiver(call) is not None:
                        self.unresolved.append(f"{self.path}:{call.lineno} conditional registration")

    @staticmethod
    def _registration_receiver(node: ast.AST) -> str | None:
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _REGISTER_METHODS
                and isinstance(node.func.value, ast.Name)):
            return node.func.value.id
        return None

    def _registered_path(self, call: ast.Call) -> str | None:
        expr = call.args[0] if call.args else next(
            (k.value for k in call.keywords if k.arg == "path"), None)
        value = None if expr is None else _string_value(expr, self.constants)
        if value is None:
            self.unresolved.append(f"{self.path}:{call.lineno}")
        return value


def registered_by_call(modules: dict[Path, "_ModuleRoutes"]) -> tuple[set[str], list[str]]:
    """Routes added by ``module.register(router)``, resolved across sibling files."""
    routes: set[str] = set()
    for info in modules.values():
        routes |= info.direct
        for sibling, function, router in info.calls:
            callee = modules.get(info.path.parent / f"{sibling}.py")
            for path_value in (callee.deferred.get(function, ()) if callee else ()):
                routes.add(normalise(info.prefixes[router] + path_value))
    unresolved = sorted(item for info in modules.values() for item in info.unresolved)
    return routes, unresolved


def scan_served(root: Path, unresolved: list[str] | None = None) -> set[str]:
    routes: set[str] = set()
    modules: dict[Path, _ModuleRoutes] = {}
    for path in root.rglob("*.py"):
        if any(part in {".work", "node_modules", "__pycache__"} for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        info = None
        # Callers hold the prefixed router; callees hold the registrations.
        if "APIRouter" in text or any(method in text for method in _REGISTER_METHODS):
            info = modules[path] = _ModuleRoutes(path, text)
        if info is not None and info.unknown_prefix:
            # The decorator regex would apply an empty prefix to these; FastAPI
            # applies one this scan cannot evaluate. Withhold them (reported above).
            continue
        routes |= served_routes(text)
    # Callers import their registering siblings; parse those too.
    for info in list(modules.values()):
        for sibling, _, _ in info.calls:
            sibling_path = info.path.parent / f"{sibling}.py"
            if sibling_path not in modules and sibling_path.is_file():
                modules[sibling_path] = _ModuleRoutes(
                    sibling_path, sibling_path.read_text(encoding="utf-8", errors="replace"))
    registered, missed = registered_by_call(modules)
    if unresolved is not None:
        unresolved.extend(missed)
    return routes | registered


def scan_client(root: Path, expansions: dict[str, list[str]] | None = None) -> set[str]:
    paths: set[str] = set()
    for pattern in ("*.ts", "*.tsx", "*.js", "*.jsx"):
        for path in root.rglob(pattern):
            if "node_modules" in path.parts:
                continue
            paths |= client_paths(path.read_text(encoding="utf-8", errors="replace"), expansions)
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--served", action="append", type=Path)
    mode.add_argument("--configured-surface", action="store_true",
                      help="Use the validated INV_API_CONFIG factory; never scan demo source")
    parser.add_argument("--client", required=True, type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    if not args.client.is_dir() or any(not root.is_dir() for root in args.served or []):
        parser.error('Client and source inputs must be existing directories')
    if args.configured_surface:
        try:
            per_tree = {'configured-factory': configured_routes()}
        except Exception:
            # Configuration/database failures can contain private file names or
            # credentials. Never print them or fall back to source-tree scans.
            parser.exit(2, 'Configured factory validation failed; no source fallback performed.\n')
    unresolved: list[str] = []
    if not args.configured_surface:
        per_tree = {str(root): scan_served(root, unresolved) for root in args.served}
    served = set().union(*per_tree.values()) if per_tree else set()
    client_dynamic: dict[str, list[str]] = {}
    wanted = scan_client(args.client, client_dynamic)
    missing = sorted(wanted - served)
    exit_code = 2 if not wanted else (1 if missing else 0)

    if args.json:
        print(json.dumps(
            {
                "servedByTree": {k: sorted(v) for k, v in per_tree.items()},
                "clientPaths": sorted(wanted),
                "assessment": "inconclusive-no-client-paths" if not wanted else "compared",
                "unserved": missing,
                "clientDynamic": client_dynamic,
                "unresolvedRegistrations": unresolved,
                "measurement": "configured-factory" if args.configured_surface else "source-declarations",
                "operationalAcceptanceAssessed": False,
                "limitations": LIMITATION,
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
    if client_dynamic:
        print(f"\n  {len(client_dynamic):4} client-only shapes expanded from a literal union")
        for path, variants in sorted(client_dynamic.items()):
            print(f"    {path}  ->  {', '.join(variants)}")
    if unresolved:
        print(f"\n  {len(unresolved):4} registrations whose path could not be resolved statically")
        for item in unresolved:
            print(f"    {item}")
    if not wanted:
        print('INCONCLUSIVE: no client paths discovered; coverage was not assessed.')
    print('\n' + LIMITATION)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
