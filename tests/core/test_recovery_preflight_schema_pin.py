"""The read-only collector pin must equal the single Alembic head of this tree.

If a later migration (for example 0068_first_workspace_intent) lands, this fails
until the pin is deliberately retargeted and reviewed; the collector itself refuses
any database whose revision differs from the pin.
"""
import ast
import sys
from pathlib import Path

ROOT=Path(__file__).parents[2]
sys.path.insert(0,str(ROOT/"tools/recovery_preflight"))
import common
import cp


def alembic_heads():
    revisions,parents={},set()
    for path in (ROOT/"migrations/versions").glob("*.py"):
        values={}
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name):
                if node.targets[0].id in ("revision","down_revision"):
                    values[node.targets[0].id]=ast.literal_eval(node.value)
        if "revision" not in values:
            continue
        revisions[values["revision"]]=path.name
        down=values.get("down_revision")
        parents.update(down if isinstance(down,(tuple,list)) else [down] if down else [])
    return sorted(set(revisions)-parents)


def test_collector_pin_is_the_single_unified_head():
    assert alembic_heads()==["0070_outbox_operator_tenant"]
    assert common.SCHEMA=="0070_outbox_operator_tenant"
    assert cp.SCHEMA is common.SCHEMA


def test_pin_is_never_the_workspace_revision_and_says_it_is_unreviewed():
    # 0068_first_workspace_intent is in the chain below 0069, but the collector
    # must refuse a database stamped exactly there, and the pin's retarget past it
    # stays an open, reviewed recovery-target decision.
    assert "first_workspace_intent" not in common.SCHEMA
    source=(ROOT/"tools/recovery_preflight/common.py").read_text(encoding="utf-8")
    assert "MECHANICAL, UNREVIEWED PIN" in source
