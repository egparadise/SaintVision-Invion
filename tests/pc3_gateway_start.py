"""Keep initial TLS readiness separate from timed Docker recovery."""

import json
import subprocess
import time
from collections import Counter

ERRORS = {
    "dns": "host not found in upstream",
    "certificate": "cannot load certificate",
    "key": "cannot load certificate key",
    "port_busy": "Address in use",
    "port_already_busy": "Address already in use",
    "permission": "Permission denied",
    "missing_file": "No such file or directory",
    "upstream_down": "Connection refused",
    "emergency": "[emerg]",
    "configuration_loaded": "Configuration complete",
}


def require_unoccupied_gateway_port():
    """Hosted fixture only. The field gateway is pre-existing and must stay up."""
    result = subprocess.run(
        ["ss", "-H", "-lnt", "sport = :443"],
        timeout=5,
        capture_output=True,
        text=True,
        check=True,
    )
    listeners = result.stdout.splitlines()
    if listeners:
        raise RuntimeError(
            f"hosted-gateway-port-443-in-use: {len(listeners)} listener(s) before Compose. "
            "Refusing wildcard Nginx startup without stopping the current owner."
        )


def failure_evidence(started, live, certs):
    """Only fixed fields and counts leave the runner. Never print raw Docker logs."""
    report = {"elapsedSeconds": round(time.monotonic() - started, 3)}
    for name in ("cp-gateway.conf", "idp.conf", "cp.crt", "cp.key", "portal.crt", "portal.key"):
        report[name] = ((live if name.endswith(".conf") else certs) / name).is_file()
    try:
        fmt = "{{.State.Status}} {{.RestartCount}} {{.State.ExitCode}} {{.State.OOMKilled}} {{.State.StartedAt}} {{.State.FinishedAt}}"
        fields = subprocess.check_output(
            ["docker", "inspect", "-f", fmt, "saintvision-web"],
            timeout=5,
            text=True,
            stderr=subprocess.DEVNULL,
        ).split()
        report.update(
            zip(("state", "restarts", "exit", "oom", "started", "finished"), fields, strict=True)
        )
        result = subprocess.run(
            ["docker", "logs", "--timestamps", "--tail", "150", "saintvision-web"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        events = Counter()
        for line in (result.stdout + "\n" + result.stderr).splitlines():
            for code, pattern in ERRORS.items():
                if pattern in line:
                    events[code] += 1
        report["logCounts"] = dict(events)
        report["configTest"] = subprocess.run(
            ["docker", "exec", "saintvision-web", "nginx", "-t"],
            capture_output=True,
            timeout=5,
        ).returncode
    except (OSError, ValueError, subprocess.SubprocessError):
        report["diagnosticsIncomplete"] = True
    print("Gateway startup failure", json.dumps(report, sort_keys=True), flush=True)


def wait_for_initial_api(live, certs):
    started = time.monotonic()
    try:
        subprocess.run(
            [
                "curl",
                "-fsS",
                "--cacert",
                str(certs / "ca.crt"),
                "--retry",
                "20",
                "--retry-all-errors",
                "--retry-delay",
                "1",
                "--max-time",
                "2",
                "--resolve",
                "cp.sv.lan:443:127.0.0.1",
                "https://cp.sv.lan/readyz",
            ],
            timeout=22,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        failure_evidence(started, live, certs)
        raise
