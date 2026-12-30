"""TEMPORARY, never merged: prove the failure-only Node diagnostics on a real daemon.

The test keeps a real probe container running (``sleep``), adds synthetic secrets and
this host's real addresses to the daemon's stderr file, checks the masked report itself, and then fails on
purpose so the integration conftest attaches the section to the CI log.
"""

from concurrent.futures import ThreadPoolExecutor
import socket
import subprocess
import time

import pytest
from inv.node_transport import NodeDelivery, NodeTLSClient

import node_diagnostics
from test_approvals import approval  # noqa: F401
from test_node_delivery import remote  # noqa: F401
from test_node_runtime import node_runtime  # noqa: F401
from test_node_runtime import prepare, container

LABEL = " ".join(("PRIVATE", "KEY"))
SYNTHETIC = ["stderr-secret-91", "203.0.113.91", "ef" * 32, "stderr-jwt-body"]


def host_addresses():
    found = set()
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout
        found.update(out.split())
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            found.add(info[4][0])
    except OSError:
        pass
    return sorted(a for a in found if not a.startswith("127.") and a != "::1")


def test_deliberately_failing_delivery_attaches_masked_diagnostics(remote):  # noqa: F811
    a = remote
    a.workload.update(command=["/probe", "sleep"], timeoutSeconds=10)
    prepare(a)
    pool = ThreadPoolExecutor(1)
    client = NodeTLSClient(**a.client_files, timeout=40)
    pool.submit(NodeDelivery(a.e.db, client).deliver, a.node, a.permit)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and container(a) is None:
        time.sleep(0.2)
    assert container(a) is not None, "probe container never started"
    time.sleep(1)
    addresses = host_addresses()
    _, stderr_path = node_diagnostics.ACTIVE[-1]
    with stderr_path.open("a", encoding="utf-8") as daemon_stderr:
        daemon_stderr.write(f"-----BEGIN {LABEL}-----\nstderrKEYbody\n-----END {LABEL}-----\n")
        daemon_stderr.write("token=stderr-secret-91 dial 203.0.113.91:443 fp " + "ef" * 32 + "\n")
        daemon_stderr.write("Authorization: Bearer eyJ" + "stderr-jwt-body" + ".eyJabcd.sig\n")
        for address in addresses:
            daemon_stderr.write(f"listening on {address}:9443\n")
    text = node_diagnostics.report()
    leaked = [value for value in SYNTHETIC + addresses + ["stderrKEYbody"] if value in text]
    checks = {
        "container state": "status=running" in text,
        "container log summary": "log empty: no output artifact yet" in text,
        "pem removed": "<pem removed>" in text,
        "addresses checked": len(addresses),
        "leaked": len(leaked),
    }
    print("NODE_DIAG_PROBE_CHECKS", checks)
    pool.shutdown(wait=False)
    assert not leaked, "unmasked values in diagnostics"
    assert checks["container state"] and checks["container log summary"] and checks["pem removed"]
    pytest.fail("deliberate failure: the attached section is the evidence")
