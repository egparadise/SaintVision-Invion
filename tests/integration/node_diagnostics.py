"""Failure-only diagnostics for the synthetic Node daemon used by integration tests.

The serving Node answers a failed Execute/Observe with HTTP 503 and keeps the cause
to itself, so a setup error such as NODE-0030 shows nothing about the daemon. When a
test that started a daemon fails, the integration conftest attaches one report
section. Passing tests attach nothing, and no timeout or assertion changes.

The repository is public, so nothing the daemon, Docker or the workload wrote leaves
the runner, masked or not. Every word in the report is chosen here: predefined Node
error codes and their category, predefined line kinds, exit codes, states, durations,
sizes and counts. A line that matches nothing predefined is counted, never shown.
Collection has one overall deadline and a cap on every input it reads, and it never
raises, so it cannot replace the failure it describes.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

#: Daemons started by the current test, in start order. ``register`` adds one; the
#: conftest reads the list when a phase fails and clears it after teardown.
ACTIVE: list[tuple[object, Path, float]] = []

#: Whole report, every daemon included.
TOTAL_SECONDS = 20.0
#: One Docker call, further limited by what is left of ``TOTAL_SECONDS``.
CALL_SECONDS = 5.0
#: Bytes read from any one source: daemon stderr (its tail), one Docker output stream.
MAX_INPUT = 1 << 20
MAX_CONTAINERS = 5
MAX_ENTRIES = 2000

#: Error codes the inv-node daemon itself writes, with the category shown for each.
#: ``test_node_diagnostics`` keeps this table equal to the codes in the Go sources.
CODES = {
    "NODE-0003": "request",
    "NODE-0004": "request",
    "NODE-0005": "configuration",
    "NODE-0006": "permit",
    "NODE-0007": "permit",
    "NODE-0008": "sandbox",
    "NODE-0009": "allocation",
    "NODE-0010": "permit",
    "NODE-0011": "journal",
    "NODE-0012": "journal",
    "NODE-0013": "journal",
    "NODE-0014": "allocation",
    "NODE-0015": "request",
    "NODE-0016": "cancellation",
    "NODE-0017": "journal",
    "NODE-0020": "container",
    "NODE-0021": "engine",
    "NODE-0022": "engine",
    "NODE-0023": "image",
    "NODE-0024": "engine",
    "NODE-0025": "container",
    "NODE-0026": "container",
    "NODE-0027": "container",
    "NODE-0032": "quarantine",
    "NODE-0040": "transport",
    "NODE-0041": "peer-policy",
    "NODE-0042": "listener",
    "NODE-0043": "mtls",
    "NODE-0060": "storage",
    "NODE-0061": "storage",
    "NODE-0070": "output",
    "NODE-0080": "workspace",
    "NODE-0081": "workspace",
    "NODE-0090": "terminal",
}

#: Kinds of daemon stderr line without a Node code. Only the kind name is reported.
KINDS = (
    ("go-panic", re.compile(r"^panic: ")),
    ("go-fatal", re.compile(r"^fatal error: ")),
    ("go-stack", re.compile(r"^(goroutine \d+ \[|\t\S+:\d+|\S+\(.*\)$|created by )")),
    ("flag-usage", re.compile(r"^(flag provided but not defined: |Usage of |  -\S+)")),
    ("blank", re.compile(r"^\s*$")),
)

_CODE = re.compile(rb"\bNODE-\d{4}\b")
_CONTAINER_ID = re.compile(r"^[0-9a-f]{64}$")
_STATUSES = {"created", "running", "paused", "restarting", "removing", "exited", "dead"}
_TIME = re.compile(r"^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d{1,9}))?Z$")
#: Output artifact fields whose decoded size or boolean value may be shown.
_ARTIFACT_BYTES = ("stdout", "stderr")
_ARTIFACT_FLAGS = ("truncated",)
_JOURNAL_SUFFIXES = (".intent", ".receipt", ".stopped", ".fence", ".lock")
_JOURNAL_NAMES = ("identity.json", "policy.json")


def register(owner, stderr_path: Path) -> None:
    ACTIVE.append((owner, stderr_path, time.monotonic()))


def classify(data: bytes) -> dict:
    """Counts of predefined codes and line kinds in daemon output; never its text."""
    codes: dict[str, int] = {}
    kinds: dict[str, int] = {}
    unlisted = unknown = 0
    lines = data.splitlines()
    for line in lines:
        found = _CODE.search(line)
        if found:
            code = found.group(0).decode("ascii")
            if code in CODES:
                codes[code] = codes.get(code, 0) + 1
            else:
                unlisted += 1
            continue
        text = line.decode("utf-8", errors="replace")
        kind = next((name for name, pattern in KINDS if pattern.search(text)), None)
        if kind is None:
            unknown += 1
        else:
            kinds[kind] = kinds.get(kind, 0) + 1
    return {"lines": len(lines), "codes": codes, "kinds": kinds,
            "unlistedCodeLines": unlisted, "unknownLines": unknown}


def summarize(data: bytes) -> str:
    """One line for an assertion message: codes with categories and counts only."""
    c = classify(data)
    codes = ", ".join(f"{code} ({CODES[code]}) x{n}" for code, n in sorted(c["codes"].items()))
    kinds = ", ".join(f"{kind} x{n}" for kind, n in sorted(c["kinds"].items()))
    return (f"{len(data)} bytes, {c['lines']} lines; codes: {codes or 'none'}; "
            f"other kinds: {kinds or 'none'}; unlisted-code lines {c['unlistedCodeLines']}; "
            f"unknown lines {c['unknownLines']} (text withheld)")


def _tail(path: Path) -> tuple[bytes, int]:
    with path.open("rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        handle.seek(max(0, size - MAX_INPUT))
        return handle.read(MAX_INPUT), size


def read_stderr(path: Path) -> bytes:
    """The capped tail of a daemon's stderr file, or empty bytes if it is unreadable."""
    try:
        return _tail(path)[0]
    except OSError:
        return b""


class _Out:
    """Result of one Docker call: status word, exit code and the capped stdout."""

    def __init__(self, status, code=None, out=b"", out_size=0, err_size=0):
        self.status, self.code, self.out = status, code, out
        self.out_size, self.err_size = out_size, err_size

    def ok(self) -> bool:
        return self.status == "ok" and self.code == 0

    def failure(self) -> str:
        return self.status if self.status != "ok" else f"exit {self.code}"


def _docker(deadline: float, *args: str) -> _Out:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _Out("deadline")
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            process = subprocess.Popen(["docker", *args], stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        except OSError:
            return _Out("unavailable")
        try:
            code = process.wait(timeout=min(remaining, CALL_SECONDS))
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            return _Out("timeout")
        out_size, err_size = os.fstat(out.fileno()).st_size, os.fstat(err.fileno()).st_size
        out.seek(0)
        return _Out("ok", code, out.read(MAX_INPUT), out_size, err_size)


def _instant(text) -> datetime | None:
    match = _TIME.match(text) if isinstance(text, str) else None
    if not match or match.group(1) == "0001":
        return None
    *parts, fraction = match.groups()
    micro = int((fraction or "0").ljust(6, "0")[:6])
    return datetime(*map(int, parts), micro, tzinfo=UTC)


def _state(result: _Out) -> str:
    if not result.ok():
        return f"state unavailable ({result.failure()})"
    try:
        state = json.loads(result.out)
        status = state.get("Status")
        shown = status if status in _STATUSES else "other"
        exit_code = state.get("ExitCode") if type(state.get("ExitCode")) is int else "?"
        oom = state.get("OOMKilled") if isinstance(state.get("OOMKilled"), bool) else "?"
        error = state.get("Error") if isinstance(state.get("Error"), str) else ""
        started, finished = _instant(state.get("StartedAt")), _instant(state.get("FinishedAt"))
    except (ValueError, AttributeError, TypeError):
        return "state not understood"
    ran = f"{(finished - started).total_seconds():.1f}s" if started and finished else "n/a"
    engine_error = f"present, {len(error)} chars" if error else "none"
    return f"status={shown} exit={exit_code} oom={oom} ran={ran} engine-error={engine_error}"


def _artifact(line: bytes) -> str:
    """Shape of the supervisor's output artifact: decoded sizes and flags only."""
    try:
        artifact = json.loads(line)
    except ValueError:
        return "last stdout line is not JSON"
    if not isinstance(artifact, dict):
        return "last stdout line is JSON but not an object"
    sizes = {}
    for name in _ARTIFACT_BYTES:
        value = artifact.get(name)
        if isinstance(value, str):
            try:
                sizes[name] = len(base64.b64decode(value, validate=True))
            except (binascii.Error, ValueError):
                sizes[name] = "not base64"
    flags = {k: artifact[k] for k in _ARTIFACT_FLAGS if isinstance(artifact.get(k), bool)}
    other = len(set(artifact) - set(_ARTIFACT_BYTES) - set(_ARTIFACT_FLAGS))
    return f"output artifact: decoded bytes {sizes}, flags {flags}, other keys {other}"


def _logs(result: _Out) -> str:
    if not result.ok():
        return f"log unavailable ({result.failure()})"
    capped = result.out_size > MAX_INPUT
    head = (f"log stdout {result.out_size} bytes, stderr {result.err_size} bytes"
            + (" (read capped)" if capped else ""))
    lines = result.out.splitlines()
    if not lines:
        return head + "; no output artifact yet"
    if capped:
        return head + "; artifact not parsed"
    return head + "; " + _artifact(lines[-1])


def _containers(node_id: str, deadline: float) -> list[str]:
    listed = _docker(deadline, "ps", "-aq", "--no-trunc", "--filter", f"label=ai.saintvision.node={node_id}")
    if not listed.ok():
        return [f"container list unavailable ({listed.failure()})"]
    ids = listed.out.decode("ascii", errors="replace").split()
    valid = [i for i in ids if _CONTAINER_ID.match(i)]
    rows = [f"labelled containers {len(ids)}, malformed IDs {len(ids) - len(valid)}"]
    for index, container in enumerate(valid[:MAX_CONTAINERS], 1):
        rows.append(f"container {index}: " + _state(_docker(deadline, "inspect", "-f", "{{json .State}}", container)))
        rows.append(f"container {index}: " + _logs(_docker(deadline, "logs", container)))
    return rows


def _journal(state: Path, deadline: float) -> str:
    counts: dict[str, list[int]] = {}
    seen = 0
    stack = [state]
    try:
        while stack and seen <= MAX_ENTRIES and time.monotonic() < deadline:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if seen > MAX_ENTRIES:
                        break
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                        continue
                    name = entry.name
                    kind = next((s for s in _JOURNAL_SUFFIXES if name.endswith(s)), None)
                    kind = kind or (name if name in _JOURNAL_NAMES else None)
                    kind = kind or ("temporary" if name.startswith(".") else "other")
                    slot = counts.setdefault(kind, [0, 0])
                    slot[0] += 1
                    slot[1] += entry.stat(follow_symlinks=False).st_size
    except FileNotFoundError:
        return "journal directory absent"
    except OSError as exc:
        return f"journal unreadable ({type(exc).__name__})"
    stopped = " (walk stopped at a cap)" if stack or seen > MAX_ENTRIES else ""
    if not counts:
        return "journal directory empty" + stopped
    rows = ", ".join(f"{kind} {n} files {size} bytes" for kind, (n, size) in sorted(counts.items()))
    return f"journal: {rows}{stopped}"


def describe(owner, stderr_path: Path, started: float, deadline: float) -> str:
    """One daemon's report. Only words and numbers chosen above appear in it."""
    daemon = getattr(owner, "daemon", None)
    code = daemon.poll() if daemon is not None else None
    state = "not adopted" if daemon is None else ("running" if code is None else f"exited {code}")
    parts = [f"daemon: {state}, {time.monotonic() - started:.1f}s since start"]
    try:
        data, size = _tail(stderr_path)
        capped = f", last {len(data)} bytes read" if size > len(data) else ""
        parts.append(f"daemon stderr total {size} bytes{capped}: " + summarize(data))
    except OSError as exc:
        parts.append(f"daemon stderr unreadable ({type(exc).__name__})")
    node_id = getattr(getattr(owner, "e", None), "node", None)
    if node_id:
        parts.extend(_containers(str(node_id), deadline))
    base = getattr(owner, "path", None)
    if base is not None:
        parts.append(_journal(Path(base) / "state", deadline))
    return "\n".join(parts)


def report() -> str:
    deadline = time.monotonic() + TOTAL_SECONDS
    sections = []
    for index, (owner, stderr_path, started) in enumerate(list(ACTIVE), 1):
        try:
            sections.append(f"[daemon {index}]\n" + describe(owner, stderr_path, started, deadline))
        except Exception as exc:  # noqa: BLE001 - diagnostics must never replace the failure
            sections.append(f"[daemon {index}] diagnostics unavailable: {type(exc).__name__}")
    if time.monotonic() >= deadline:
        sections.append(f"collection stopped at the {TOTAL_SECONDS:.0f}s limit")
    return "\n\n".join(sections)
