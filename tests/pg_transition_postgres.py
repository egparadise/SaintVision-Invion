"""Runs on a dedicated disposable PostgreSQL service in the Backend workflow."""
import os
import sys
from pathlib import Path
from hashlib import sha256
from uuid import uuid4

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
from node_transition_ledger import operation
from node_first_record_install import install


@pytest.mark.skipif(not os.getenv("TRANSITION_FIXTURE_DSN"),reason="dedicated synthetic PostgreSQL required")
def test_durable_operation_fence_and_consume():
    import psycopg
    dsn=os.environ["TRANSITION_FIXTURE_DSN"]
    doc=dict(enrollments={},batch="a"*64,tenant=str(uuid4()),epoch=str(uuid4()),operation=str(uuid4()))
    with psycopg.connect(dsn,autocommit=True) as a, psycopg.connect(dsn,autocommit=True) as b:
        a.execute((ROOT/"deploy/lan/transition/ledger.sql").read_text())
        with a.transaction():
            install(a,a.info.user)
        with pytest.raises(ValueError,match="first-record backup admission required"):
            with operation(a,doc,b"fixture",resume=False):
                pytest.fail("missing first-record evidence admitted")
        # Upstream evidence fixture for this ledger-only test. The real backup
        # admission CLI runs separately on the disposable fleet before begin.
        a.execute("INSERT INTO sv_transition.first_records(operation,scope,authority,batch,generation,archive,inventory,expires,contract) "
                  "VALUES (%s,%s,%s,%s,1,%s,%s,now()+interval '1 hour',repeat('d',64))",
                  (doc["operation"],doc["tenant"]+"/"+doc["epoch"],sha256(b"fixture").hexdigest(),
                   doc["batch"],"b"*64,"c"*64))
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
