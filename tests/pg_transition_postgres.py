"""Runs on a dedicated disposable PostgreSQL service in the Backend workflow."""
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
from node_transition_ledger import operation


@pytest.mark.skipif(not os.getenv("TRANSITION_FIXTURE_DSN"),reason="dedicated synthetic PostgreSQL required")
def test_durable_operation_fence_and_consume():
    import psycopg
    dsn=os.environ["TRANSITION_FIXTURE_DSN"]
    doc=dict(enrollments={},batch="a"*64,tenant=str(uuid4()),epoch=str(uuid4()),operation=str(uuid4()))
    with psycopg.connect(dsn,autocommit=True) as a, psycopg.connect(dsn,autocommit=True) as b:
        a.execute((ROOT/"deploy/lan/transition/ledger.sql").read_text())
        with operation(a,doc,b"fixture",resume=False):
            with pytest.raises(ValueError,match="active"):
                with operation(b,doc,b"fixture",resume=False): pass
    with psycopg.connect(dsn,autocommit=True) as b:
        with pytest.raises(ValueError,match="consumed"):
            with operation(b,doc,b"fixture",resume=False): pass
        with pytest.raises(ValueError,match="matching"):
            with operation(b,doc,b"changed",resume=True): pass
        with operation(b,doc,b"fixture",resume=True) as phase:
            assert phase=="prepared"
            b.execute("UPDATE sv_transition.operations SET phase='complete' WHERE operation=%s",(doc["operation"],))
        with pytest.raises(ValueError,match="matching"):
            with operation(b,doc,b"fixture",resume=True): pass
