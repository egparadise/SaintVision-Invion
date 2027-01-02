"""Key and public-key blocks, the expiry list and the saved record of old runs, as root on a fresh runner."""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from uuid import uuid4

import psycopg
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from common import PRIVATE, REPO, Site, note, run
from terminal import where

TRUST = Path("/etc/saintvision/node-transition-approval")
OUT = "새로 만들 보호 폴더의 절대 경로. 부모는 root만 여는 폴더"
ROLE, SRC, PIN = "product, owner, operator 중 하나", "옮겨 온 공개키 파일의 절대 경로", "만든 PC의 화면에서 적은 지문 64자"


def public(path, key=None):
    key = key or Ed25519PrivateKey.generate()
    path.write_bytes(key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    from inv.single_receipt import fingerprint
    return fingerprint(key)


def keys():
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0 and not TRUST.exists()
    TRUST.mkdir(parents=True, mode=0o700)
    PRIVATE.mkdir(mode=0o700)
    home = PRIVATE / "product"
    with Site(pc3=True) as t:
        out = t.ok("NB-145", {OUT: home}, "PRODUCT_KEY_READY")
        pin = re.search(r"PRODUCT_KEY_READY ([0-9a-f]{64})", out)[1]
        assert "PRIVATE" not in out.replace("PRIVATE=", "") and {p.name for p in home.iterdir()} == {"product.pem", "product.pub", "product.spki-sha256"}
        assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in home.iterdir())
        t.no("existing folder", "NB-145", {OUT: home}, "아직 없는", 2)
        loose = PRIVATE / "loose"
        loose.mkdir()
        loose.chmod(0o755)
        t.no("open parent", "NB-145", {OUT: loose / "x"}, "0700", 2)
        from inv.single_receipt import fingerprint, read_key
        assert fingerprint(read_key(home / "product.pem")) == pin
        owner = PRIVATE / "operator.pub"
        owner_pin = public(owner)
        t.no("wrong fingerprint", "NB-147a", {ROLE: "product", SRC: home / "product.pub", PIN: owner_pin}, "지문이 적은 값과", 2)
        t.no("unknown role", "NB-147a", {ROLE: "transfer", SRC: home / "product.pub", PIN: pin}, "product, owner, operator", 2)
        assert not (TRUST / "issuance").exists()
        product = {ROLE: "product", SRC: home / "product.pub", PIN: pin}
        t.cut("NB-147a", product)
        assert not any(p.is_file() for p in (TRUST / "issuance").iterdir())
        t.cut("NB-147a", product, at=2)
        assert [p.name for p in (TRUST / "issuance").iterdir() if p.is_file()] == ["product.pub"]
        (TRUST / "issuance/product.pub").write_bytes(owner.read_bytes())
        t.no("another public key was left", "NB-147a", product, "이미 설치", 2)
        (TRUST / "issuance/product.pub").write_bytes((home / "product.pub").read_bytes())
        t.ok("NB-147a", product, "PUBLIC_KEY_INSTALLED product")
        t.no("installed twice", "NB-147a", {ROLE: "product", SRC: home / "product.pub", PIN: pin}, "이미 설치", 2)
        t.no("one key for two duties", "NB-147a", {ROLE: "owner", SRC: home / "product.pub", PIN: pin}, "같은 지문", 2)
        t.ok("NB-147a", {ROLE: "owner", SRC: owner, PIN: owner_pin}, "PUBLIC_KEY_INSTALLED owner")
        stop = PRIVATE / "stop.pub"
        stop_pin = public(stop)
        t.no("mode key as stop key", "NB-147a", {ROLE: "operator", SRC: owner, PIN: owner_pin}, "같은 지문", 2)
        t.ok("NB-147a", {ROLE: "operator", SRC: stop, PIN: stop_pin}, "PUBLIC_KEY_INSTALLED operator")
        rsa = PRIVATE / "rsa.pub"
        run("openssl", "genpkey", "-algorithm", "RSA", "-out", str(PRIVATE / "rsa.pem"))
        run("openssl", "pkey", "-in", str(PRIVATE / "rsa.pem"), "-pubout", "-out", str(rsa))
        t.no("not Ed25519", "NB-147a", {ROLE: "owner", SRC: rsa, PIN: "0" * 64}, "Ed25519", 2)
    sys.path.insert(0, str(REPO / "tools"))
    from approval_mode import public_key
    assert public_key(TRUST / "issuance", "product.pub", "product.spki-sha256")[1] == pin
    assert public_key(TRUST / "approval-mode", "owner.pub", "owner.spki-sha256")[1] == owner_pin
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    from node_transition_approval import digest, secure
    spki = load_pem_public_key(secure(TRUST / "operator.pub").read_bytes()).public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
    assert secure(TRUST / "operator.spki-sha256").read_text("ascii").strip() == digest(spki) == stop_pin
    shutil.rmtree(TRUST)  # a node PC without the folder yet
    with Site() as t:
        t.no("no folder", "NB-147a", {ROLE: "owner", SRC: owner, PIN: owner_pin}, "", None)
        t.ok("NB-147a", {ROLE: "operator", SRC: stop, PIN: stop_pin}, "PUBLIC_KEY_INSTALLED operator")
    note("keys PASS")


def record(revision):
    sys.path.insert(0, str(REPO / "tests"))
    from pg_full_schema import upgrade
    admin = os.environ["INV_TEST_ADMIN_DSN"]
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS saintvision")
        c.execute("CREATE DATABASE saintvision")
    dsn = psycopg.conninfo.make_conninfo(admin, dbname="saintvision")
    upgrade(dsn, revision)
    tenant, other, epoch, project = str(uuid4()), str(uuid4()), str(uuid4()), "prj_" + "0" * 26
    ids = ["run_" + "0" * 25 + str(i) for i in range(5)]
    with psycopg.connect(dsn) as c:
        c.execute("INSERT INTO inv.tenants VALUES(%s,'a'),(%s,'b')", (tenant, other))
        c.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)", (tenant, project))
        c.execute("SET session_replication_role=replica")  # old rows as they are, without their history
        for run_id, state in zip(ids, ["draft"] * 3 + ["awaiting_approval", "succeeded"]):
            c.execute("INSERT INTO inv.runs(tenant_id,project_id,run_id,state) VALUES(%s,%s,%s,%s)", (tenant, project, run_id, state))
        c.execute("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request) VALUES(%s,%s,'hidden-requester',true)", (tenant, project))
        mode = ("", "") if revision != "head" else (",approval_mode,approval_mode_version", ",'independent-two',0")
        c.execute(f"""INSERT INTO inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,action_digest,policy_decision_id,
            policy_version,recovery_epoch,bound_run_version,required_approvals,status,created_at,expires_at{mode[0]})
            VALUES(%s,%s,%s,%s,'hidden-requester',%s,'d','v',%s,1,2,'pending',now()-interval '2 days',now()-interval '1 day'{mode[1]})""",
                  (tenant, project, ids[3], "apr_" + "0" * 26, "1" * 64, epoch))
        c.execute("INSERT INTO inv.approval_nonces(tenant_id,approval_id,actor_id,nonce_hash,expires_at) VALUES(%s,%s,'hidden-actor',%s,now())",
                  (tenant, "apr_" + "0" * 26, "2" * 64))
    with Site(pc3=True, hide=["hidden-requester", "hidden-actor"]) as t:
        t.no("an organisation the screens do not know", "NB-157", {"조직 UUID": tenant}, "화면 목록의 조직이 없습니다", 2)
        with psycopg.connect(dsn) as c:
            c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'synthetic','synthetic')", (tenant,))
        out = t.ok("NB-157", {"조직 UUID": tenant}, "APPROVALS_OPEN 0")
        assert "실행 승인 | pending" in out and "지남" in out
        # The question whether S4 is done fails: nobody may take that for "not yet".
        fake = Path("/usr/local/bin/docker")
        assert not fake.exists()
        fake.write_text('#!/bin/sh\ncase "$*" in *to_regclass*) exit 1;; esac\nexec /usr/bin/docker "$@"\n')
        fake.chmod(0o755)
        try:
            t.no("the S4 question unanswered", "NB-157", {"조직 UUID": tenant}, "DB에서 읽지 못했습니다", 2)
        finally:
            fake.unlink()
        t.no("unknown tenant", "NB-157", {"조직 UUID": str(uuid4())}, "그 조직이 없습니다", 2)
        out = t.ok("NB-158", {"조직 UUID": tenant}, "OLD_RUNS_SAVED")
        path = Path(re.search(r"(/\S+old-runs\.jsonl)", out)[1])
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        rows = [json.loads(x) for x in path.read_text().splitlines()]
        runs = {x["row"]["run_id"] for x in rows if x["table"] == "inv.runs"}
        assert runs == set(ids[:4]) and any(x["table"] == "inv.approval_nonces" for x in rows) and "hidden-requester" in path.read_text()
        note("TABLES", revision, *(x for x in sorted({x["table"] for x in rows})))
        with psycopg.connect(dsn) as c:
            c.execute("SET session_replication_role=replica")
            c.execute("UPDATE inv.approval_requests SET created_at=now(),expires_at=now()+interval '1 hour'")
        t.no("an open approval", "NB-157", {"조직 UUID": tenant}, "APPROVALS_OPEN 1", 3)
        with psycopg.connect(dsn) as c:
            c.execute("SET session_replication_role=replica")
            c.execute("UPDATE inv.runs SET state='cancelled' WHERE run_id=%s", (ids[0],))
        count = len(list(PRIVATE.glob("old-runs.*")))
        t.no("three runs", "NB-158", {"조직 UUID": tenant}, "아무것도 저장하지 않았습니다", 3)
        assert len(list(PRIVATE.glob("old-runs.*"))) == count
    note("record", revision, "PASS")


if __name__ == "__main__":
    with where():
        keys()
        for revision in ("0074_device_withdrawal", "head"):
            record(revision)
