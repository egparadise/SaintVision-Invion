"""Only one place may decide what a business inventory Node's status means (docs/node-status-readers.md)."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
# File -> why it may read the row. A new reader must use one of the two decisions instead.
READERS = {
    "services/control-plane/src/inv/business_auth.py": "the kernel's and the tools' decision",
    "tools/operational_readiness.py": "lists the tenant's node IDs, then asks business_auth",
    "tools/link_business_node.py": "shows an operator the row to confirm",
    "tools/provision_project_execution.py": "refuses a retired Node",
    "src/saintvision/identity/node_auth.py": "refuses a retired Node's credential",
    "src/saintvision/services/nodes.py": "kernel-less server; the configured one projects business_node_state",
    "src/saintvision/services/pools.py": "kernel-less server; the configured one uses authenticated_nodes",
    "src/saintvision/services/storage.py": "kernel-less server; the configured one uses authenticated_nodes",
}


def test_every_reader_of_the_inventory_status_is_a_reviewed_one():
    found = set()
    for folder in ("services/control-plane/src", "src", "tools"):
        for path in (ROOT / folder).rglob("*.py"):
            if path.name.startswith("test_"):
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(r"(?:FROM|JOIN)\s+public\.nodes\b|\bNode\.status\b|\bnode\.status\s*[=!]=", text):
                found.add(path.relative_to(ROOT).as_posix())
    assert found == set(READERS)


def test_the_configured_server_never_takes_the_kernel_less_branch():
    surface = (ROOT / "services/control-plane/src/inv/business_surface.py").read_text(encoding="utf-8")
    assert "business.state.integrated = True" in surface
    for name in ("nodes", "pools", "storage"):
        text = (ROOT / f"src/saintvision/services/{name}.py").read_text(encoding="utf-8")
        assert 'session.info.get("integrated")' in text and "authenticated_nodes import" in text
