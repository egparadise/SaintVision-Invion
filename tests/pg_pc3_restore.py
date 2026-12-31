"""Run only in a disposable GitHub Ubuntu job with a fresh PG16 source."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

import psycopg

from inv.ids import new_id


def call(*args, expected=0):
    env = os.environ.copy()
    if args[0] == "restore":
        env.update(PGSERVICE="absent", PGHOSTADDR="127.0.0.1", PGPORT="1")
    result = subprocess.run([sys.executable, "tools/pc3_restore.py", *args], env=env,
                            capture_output=True, text=True)
    if result.returncode != expected:
        print(result.stderr if "Unlisted" not in result.stderr else "unexpected role mismatch")
        raise AssertionError((args[0], result.returncode))
    if not expected:
        print(result.stdout, flush=True)
        return json.loads(result.stdout)
    assert not result.stdout
    return result.stderr


def test_case(root, phase):
    revision = "0074_device_withdrawal" if phase == "0074" else "0089_project_authority"
    operator = "sv_transition_op"
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", revision], check=True)
    with psycopg.connect("", autocommit=True) as c:
        tenant = str(uuid4())
        c.execute("INSERT INTO inv.tenants VALUES (%s,'pc3-fixture')", (tenant,))
        c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,'online',%s,0)",
                  (tenant, new_id("nod"), str(uuid4())))
        c.execute("CREATE SEQUENCE public.proof_seq START 1234")
        c.execute("SELECT nextval('public.proof_seq')")
        c.execute("CREATE SEQUENCE public.not_called START 9001")
        c.execute("CREATE ROLE sv_transition_op LOGIN NOINHERIT")
        c.execute("GRANT CREATE ON DATABASE postgres TO sv_transition_op")
    if phase == "transition":
        for action in ("install", "sync-reader"):
            subprocess.run([sys.executable, "tools/install_transition_guards.py", action,
                            "--ledger-owner", operator], check=True)
    dest = root / "snapshot"
    options = ["--ledger-owner", operator]
    backup = ["backup", "--revision", revision, *options]
    run = call(*backup, "--directory", dest)
    assert run["roles"] == {"0074":7,"0089":15,"transition":25}[phase]
    call(*backup, "--directory", dest, expected=2)
    restore = ["restore", "--directory", dest, *options, "--image", os.environ["RESTORE_IMAGE"]]
    call(*restore, "--manifest-sha256", "0"*64, expected=2)
    result = call(*restore, "--manifest-sha256", run["manifestSha256"])
    assert result["sequences"] >= 2 and result["tables"] > 0
    assert result["rebind"] == (phase == "transition")
    assert result["removed"] and result["network"] == "none"
    raw = dest / "snapshot.dump"
    with raw.open("ab") as f:
        f.write(b"X")
    call(*restore, "--manifest-sha256", run["manifestSha256"], expected=2)
    with psycopg.connect("", autocommit=True) as c:
        c.execute('CREATE ROLE unlisted_fixture')
        c.execute('GRANT SELECT ON inv.nodes TO unlisted_fixture')
    assert "unlisted_fixture" in call(*backup, "--directory", root/"unknown", expected=2)
    assert not (root/"unknown").exists()
    print("PASS", phase, flush=True)


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        service = root / "pg_service.conf"
        service.write_text("[fixture]\nhost=127.0.0.1\nport=5432\nuser=postgres\ndbname=postgres\n")
        os.environ.update(PGSERVICE="fixture", PGSERVICEFILE=str(service))
        test_case(root, sys.argv[1])
