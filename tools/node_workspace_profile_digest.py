"""Hash only an operator-selected workspace profile projection, never a full API configuration."""
import argparse
import hashlib
import json
import sys
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/control-plane/src'))
from inv.sandbox import SandboxProfile

FIELDS = {"version", "images", "executables", "max_cpu_millis", "max_memory_bytes",
          "max_timeout_seconds", "allow_terminal", "renewable"}


def profile(value):
    if not isinstance(value, dict) or not {"version", "images", "executables"} <= value.keys() <= FIELDS:
        raise ValueError("unsupported workspace profile shape")
    typed = dict(value)
    for name in ("images", "executables"):
        items = typed[name]
        if not isinstance(items, list) or not all(isinstance(s, str) for s in items):
            raise ValueError("invalid profile allowlist")
        typed[name] = frozenset(items)
    # Validate with the same contract used to construct the running CP.
    # Hash explicit fields, so adding a previously implicit setting counts as a change.
    SandboxProfile(**typed)
    result = dict(value)
    for name in ("images", "executables"):
        result[name] = sorted(typed[name])
    return result


def fingerprint(projection):
    if not isinstance(projection, dict) or set(projection) != {"default", "destinations"}:
        raise ValueError("expected only the workspace profile projection")
    destinations = projection["destinations"]
    if not isinstance(destinations, list) or len(destinations) > 4:
        raise ValueError("invalid workspace destination count")
    # Preserve destination positions so exchanging two distinct profiles changes the digest.
    body = {"default": profile(projection["default"]), "destinations": [profile(p) for p in destinations]}
    raw = json.dumps(body, ensure_ascii=True, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(b"saintvision/cp-workspace-profiles/v1\0" + raw).hexdigest()


def check(projection, expected):
    actual = fingerprint(projection)
    if actual != expected:
        raise ValueError("Control Plane workspace profile changed; stop transition.")
    return actual


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ambiguous workspace profile")
        result[key] = value
    return result


def check_installed(trust, tenant, epoch, *, protect):
    """Read the independently installed baseline and the live CP config mounted at its approved path."""
    scope = trust / "workspace-profiles" / tenant / epoch
    baseline = protect(scope / "baseline.sha256").read_text("ascii").strip()
    pointer = protect(scope / "source.path").read_text("utf-8").strip()
    source = protect(Path(pointer))
    # Keep all other configuration out of the adapter process, logs and diagnostics.
    query = ('if (.workspace | type) != "object" then error("workspace") else '
             '{default: .workspace.profile, destinations: '
             '((.workspace | if has("destinations") then .destinations else [] end) | if type == "array" then map(.profile) else error("destinations") end)} end')
    try:
        with source.open("rb") as incoming:
            result = subprocess.run(["/usr/bin/jq", "-ce", query], stdin=incoming,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
        if result.returncode or len(result.stdout) > 65536:
            raise ValueError("invalid profile projection")
        return check(json.loads(result.stdout, object_pairs_hook=unique), baseline)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        raise ValueError("Live CP workspace profile unavailable or changed; stop transition.") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect", help="independently retained pre-transition digest")
    args = parser.parse_args()
    try:
        selected = sys.stdin.buffer.read(65537)
        if len(selected) > 65536:
            raise ValueError("oversized selection")
        projection = json.loads(selected, object_pairs_hook=unique)
        print(check(projection, args.expect) if args.expect is not None else fingerprint(projection))
    except (ValueError, TypeError):
        sys.exit("Control Plane workspace profile missing, invalid, or changed; stop transition.")
