"""Real PostgreSQL admission history, signed checkpoints and a lost post-commit response."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import time
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from test_transition_approval import sample, digest, read_approval, DOMAIN
from node_first_record_install import install
from node_transition_ledger import admission_contract, operation
from node_transition_succession import admission_checkpoint, transfer_admission


def test_expired_admission_has_one_durable_signed_successor(tmp_path, monkeypatch):
    original = sample()
    original["expires"] = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
    key = Ed25519PrivateKey.generate()
    pub = key.public_key()
    (tmp_path/"operator.pub").write_bytes(pub.public_bytes(serialization.Encoding.PEM,
                                                          serialization.PublicFormat.SubjectPublicKeyInfo))
    (tmp_path/"operator.spki-sha256").write_text(digest(pub.public_bytes(serialization.Encoding.DER,
                                                                        serialization.PublicFormat.SubjectPublicKeyInfo)))
    def signed(doc):
        raw = json.dumps(doc).encode()
        return raw, key.sign(DOMAIN + raw)

    raw, _ = signed(original)
    state = dict(nodes=[{"nodeId": row["id"]} for row in original["nodes"].values()], caBundleSHA256=original["oldChain"])
    root = original["operation"]
    base = os.environ["TRANSITION_FIXTURE_DSN"]
    db = "admission_" + uuid4().hex
    dsn = make_conninfo(base, dbname=db)
    with ExitStack() as cleanup, psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
        cleanup.callback(lambda: drop_database(base,db))
        devices = tmp_path/"devices"
        for slot in original["deviceFiles"]:
            mount = devices/slot
            mount.mkdir(parents=True)
            for name in ("client-ca.pem","node-cert.pem","peer-policy.json"):
                (mount/name).write_bytes((slot+name).encode())
            subprocess.run(["sudo","mount","--bind",mount,mount],check=True)
            cleanup.callback(subprocess.run, ["sudo","umount",mount],check=True)
            subprocess.run(["sudo","mount","-o","remount,bind,ro",mount],check=True)
        with psycopg.connect(dsn,autocommit=True) as conn:
            conn.execute((Path(__file__).resolve().parents[1]/"deploy/lan/transition/ledger.sql").read_text())
            conn.execute("CREATE SCHEMA inv")
            conn.execute("CREATE TABLE inv.nodes(tenant_id uuid,node_id text,recovery_epoch uuid,status text)")
            conn.execute("CREATE TABLE inv.node_channels(tenant_id uuid,node_id text,recovery_epoch uuid,version int,"
                         "certificate_sha256 text,endpoint text,enabled boolean,certificate_not_after timestamptz)")
            with conn.transaction():
                install(conn,conn.info.user)
            # This boundary suite starts with the immutable product of admission. The five-fleet
            # suite obtains that record through the backup host's real baseline, seal and insert CLI.
            original["expires"] = (datetime.now(timezone.utc)+timedelta(seconds=2)).isoformat()
            raw, _ = signed(original)
            conn.execute("INSERT INTO sv_transition.first_records VALUES(%s,%s,%s,%s,1,%s,%s,%s,%s)",
                         (root,original["tenant"]+"/"+original["epoch"],digest(raw),original["batch"],
                          "a"*64,"b"*64,original["expires"],admission_contract(original)))
            with pytest.raises(ValueError,match="still valid"):
                admission_checkpoint(conn,original,root,state,{},devices)
            time.sleep(2.1)
            def child(parent, ttl):
                doc = dict(original, operation=str(uuid4()), expires=(datetime.now(timezone.utc)+timedelta(seconds=ttl)).isoformat())
                doc["succession"] = admission_checkpoint(conn,doc,parent,state,{},devices)
                return doc
            one = child(root,10)
            wrong = dict(one,batch="e"*64)
            def apply(doc):
                body, sig = signed(doc)
                assert read_approval(body,sig,trust=tmp_path)==doc
                with psycopg.connect(dsn) as session:
                    transfer_admission(session,doc,body,sig,state,{},devices)
            with pytest.raises(ValueError,match="contract differs"):
                apply(wrong)
            pid = os.fork()
            if pid == 0:
                try:
                    apply(one)
                    os.kill(os.getpid(),signal.SIGKILL)
                finally:
                    os._exit(2)
            assert os.waitstatus_to_exitcode(os.waitpid(pid,0)[1]) == -signal.SIGKILL
            apply(one)
            assert conn.execute("SELECT count(*) FROM sv_transition.admission_successions").fetchone()==(1,)
            with pytest.raises(ValueError,match="matching first-record"):
                with operation(conn,original,raw,resume=False):
                    pytest.fail("spent first record admitted")
            time.sleep(max(0,(datetime.fromisoformat(one["expires"])-datetime.now(timezone.utc)).total_seconds())+0.05)
            successors=[child(one["operation"],60) for _ in range(2)]
            def compete(candidate):
                try:
                    apply(candidate)
                    return True
                except ValueError as exc:
                    assert "already consumed" in str(exc)
                    return False
            with ThreadPoolExecutor(max_workers=2) as workers:
                won=list(workers.map(compete,successors))
            assert sum(won)==1
            last=successors[won.index(True)]
            rows=conn.execute("SELECT predecessor::text,operation::text FROM sv_transition.admission_successions").fetchall()
            assert set(rows)=={(root,one["operation"]),(one["operation"],last["operation"])}
            with operation(conn,last,signed(last)[0],resume=False,verify_admission=lambda: verify_tip(conn,last,state,devices)):
                pass
            assert conn.execute("SELECT digest FROM sv_transition.operations").fetchall()==[(digest(signed(last)[0]),)]
            with pytest.raises(ValueError, match="empty operations and reservations"):
                apply(last)
            assert conn.execute("SELECT authority FROM sv_transition.first_records").fetchall()==[(digest(raw),)]
            import node_first_release_lineage as release_lineage
            monkeypatch.setattr(release_lineage, "TRUST", tmp_path)
            scope = original["tenant"] + "/" + original["epoch"]
            assert release_lineage.admitted_tip(conn, root, scope) == (
                last["operation"], digest(signed(last)[0]), original["batch"],
                [digest(signed(one)[0]), digest(signed(last)[0])])
            with pytest.raises(ValueError, match="original backup admission missing"):
                release_lineage.admitted_tip(conn, root, str(uuid4()) + "/" + original["epoch"])


def verify_tip(conn,doc,state,devices):
    assert admission_checkpoint(conn,doc,doc["succession"]["operation"],state,{},devices,
                                successor=doc["operation"]) == doc["succession"]


def drop_database(base,db):
    with psycopg.connect(base,autocommit=True) as admin:
        oid=admin.execute("SELECT oid FROM pg_database WHERE datname=%s",(db,)).fetchone()[0]
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(db)))
        for kind in ("login","read","first"):
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(f"sv_cutover_{kind}_{oid}")))
