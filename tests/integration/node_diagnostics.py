"""Failure-only diagnostics for the synthetic Node daemon used by integration tests.

The serving Node answers a failed Execute/Observe with HTTP 503 and keeps the cause
to itself, so a setup error such as NODE-0030 shows nothing about the daemon. When a
test that started a daemon fails, the integration conftest attaches one bounded,
masked report section: the daemon's own stderr and exit state, the Docker state of
the containers labelled for the test's Node with the size (never the content) of
their output artifact, and the names and sizes in its private journal directory. Passing tests attach nothing, and no timeout or assertion changes.

Everything leaving the test goes through ``mask``: PEM blocks, JWT-like tokens,
credential values, long hex and base64 runs (keys, fingerprints, digests) and
non-loopback IP addresses are replaced before the text reaches the report.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import re
import subprocess
from pathlib import Path

#: Daemons started by the current test, in start order. ``start`` registers; the
#: conftest reads the list when a phase fails and clears it after teardown.
ACTIVE: list[tuple[object, Path]] = []

#: Tail kept from the daemon's stderr; Docker and journal parts have their own caps.
MAX_LINES = 120
MAX_LINE = 400
DOCKER_SECONDS = 10

_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]+-----.*?(?:-----END [A-Z0-9 ]+-----|\Z)", re.S)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*")
_CREDENTIAL = re.compile(
    r"(?i)\b(authorization|bearer|token|secret|password|passwd|api[_-]?key|private[_-]?key)"
    r"(\s*[:=]\s*|\s+)(?:\"[^\"]*\"|'[^']*'|\S+)"
)
_URL_CREDENTIAL = re.compile(r"(://[^:@/\s]+:)[^@/\s]+(@)")
_HEX = re.compile(r"\b[0-9A-Fa-f]{32,}\b")
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_-]{40,}={0,2}(?![A-Za-z0-9+/=_-])")
_IPV4 = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")
_IPV6 = re.compile(r"(?<![0-9A-Za-z:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![0-9A-Za-z:])")
_HOME = re.compile(r"/(home|Users)/[^/\s]+")


def _address(match: re.Match) -> str:
    text = match.group(0)
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return text
    return text if address.is_loopback or address.is_unspecified else "<address>"


def _encoded(match: re.Match) -> str:
    # Random key material mixes cases and digits and has few slashes; a file path of
    # the same length has a slash every few characters and stays readable.
    text = match.group(0)
    mixed = any(c.isdigit() for c in text) and any(c.isupper() for c in text) and any(c.islower() for c in text)
    return "<base64>" if mixed and text.count("/") <= len(text) / 32 + 1 else text


def mask(text: str) -> str:
    """Remove secrets and real addresses; keep the words that explain a failure."""
    text = _PEM.sub("<pem removed>", text)
    text = _JWT.sub("<token>", text)
    text = _URL_CREDENTIAL.sub(r"\1<redacted>\2", text)
    text = _CREDENTIAL.sub(lambda m: m.group(1) + m.group(2) + "<redacted>", text)
    text = _HEX.sub("<hex>", text)
    text = _BASE64.sub(_encoded, text)
    text = _IPV4.sub(_address, text)
    text = _IPV6.sub(_address, text)
    text = _HOME.sub(r"/\1/<user>", text)
    return text


def _bounded(text: str) -> str:
    lines = text.splitlines()
    dropped = max(0, len(lines) - MAX_LINES)
    kept = [line[:MAX_LINE] + (" …" if len(line) > MAX_LINE else "") for line in lines[-MAX_LINES:]]
    head = [f"… {dropped} earlier lines omitted"] if dropped else []
    return "\n".join(head + kept)


def register(owner, stderr_path: Path) -> None:
    ACTIVE.append((owner, stderr_path))


def _docker(*args: str) -> str:
    try:
        result = subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=DOCKER_SECONDS
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker unavailable: {type(exc).__name__}"
    output = (result.stdout or "") + (result.stderr or "")
    return output.strip() if result.returncode == 0 else f"docker exit {result.returncode}: {output.strip()}"


def _containers(node_id: str) -> list[str]:
    ids = _docker("ps", "-aq", "--no-trunc", "--filter", f"label=ai.saintvision.node={node_id}")
    if ids.startswith("docker "):
        return [ids]
    lines = []
    for container in ids.split()[:5]:
        state = _docker(
            "inspect",
            "-f",
            "status={{.State.Status}} exit={{.State.ExitCode}} oom={{.State.OOMKilled}} "
            "started={{.State.StartedAt}} finished={{.State.FinishedAt}} error={{.State.Error}}",
            container,
        )
        lines.append(f"container {container[:12]}: {state}")
        lines.append("  " + _log_summary(_docker("logs", container)))
    return lines or ["no container carries this Node's label"]


def _log_summary(raw: str) -> str:
    """Shape of the container log, never its content.

    The supervisor writes the workload's stdout and stderr once, at exit, as base64
    inside one JSON artifact. Short base64 escapes any pattern mask and decodes back
    to workload output, so only sizes and flags leave the runner.
    """
    if raw.startswith("docker "):
        return "log " + raw.split(":", 1)[0]
    if not raw.strip():
        return "log empty: no output artifact yet"
    try:
        artifact = json.loads(raw.strip().splitlines()[-1])
        sizes = {
            name: len(base64.b64decode(artifact[name], validate=True))
            for name in ("stdout", "stderr")
            if isinstance(artifact.get(name), str)
        }
    except (ValueError, binascii.Error, AttributeError):
        return f"log {len(raw)} characters, not an output artifact; content withheld"
    flags = {k: artifact[k] for k in ("truncated",) if isinstance(artifact.get(k), bool)}
    return f"output artifact: bytes {sizes}, flags {flags}, keys {sorted(artifact)}; content withheld"


def _journal(state: Path) -> list[str]:
    try:
        entries = sorted(state.rglob("*"))
    except OSError as exc:
        return [f"journal unreadable: {type(exc).__name__}"]
    rows = [
        f"{entry.relative_to(state).as_posix()} {entry.stat().st_size}"
        for entry in entries[:60]
        if entry.is_file()
    ]
    return rows or ["journal directory empty or absent"]


def describe(owner, stderr_path: Path) -> str:
    """One daemon's masked report; never raises, so it cannot hide the real failure."""
    parts = []
    daemon = getattr(owner, "daemon", None)
    code = daemon.poll() if daemon is not None else None
    parts.append(f"daemon exit code: {'running' if daemon is not None and code is None else code}")
    try:
        stderr = stderr_path.read_text("utf-8", errors="replace")
    except OSError as exc:
        stderr = f"stderr unreadable: {type(exc).__name__}"
    # Mask the whole text before cutting it, so a key block cannot lose its BEGIN line.
    parts.append("daemon stderr:\n" + (_bounded(mask(stderr.strip())) or "(empty)"))
    env = getattr(owner, "e", None)
    node_id = getattr(env, "node", None)
    if node_id:
        parts.append("containers for this Node:\n" + "\n".join(_containers(str(node_id))))
    base = getattr(owner, "path", None)
    if base is not None:
        parts.append("journal files (name bytes):\n" + "\n".join(_journal(Path(base) / "state")))
    return "\n".join(
        line[:MAX_LINE] + (" …" if len(line) > MAX_LINE else "")
        for line in mask("\n".join(parts)).splitlines()
    )


def report() -> str:
    sections = []
    for index, (owner, stderr_path) in enumerate(list(ACTIVE), 1):
        try:
            sections.append(f"[daemon {index}]\n" + describe(owner, stderr_path))
        except Exception as exc:  # noqa: BLE001 - diagnostics must never replace the failure
            sections.append(f"[daemon {index}] diagnostics unavailable: {type(exc).__name__}")
    return "\n\n".join(sections)
