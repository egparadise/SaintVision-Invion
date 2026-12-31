"""Run only in a disposable GitHub Ubuntu job with a fresh PG16 source."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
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
        print("unexpected restore command outcome")
        raise AssertionError((args[0], result.returncode))
    if not expected:
        print(result.stdout, flush=True)
        return json.loads(result.stdout)
    assert not result.stdout
    return result.stderr


def approval(root, tenant, epoch):
    from test_transition_approval import sample, Ed25519PrivateKey, serialization, DOMAIN
    from node_transition_approval import TRUST

    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and not TRUST.exists()
    key = Ed25519PrivateKey.generate()
    grant = sample() | dict(tenant=tenant, epoch=epoch)
    raw = json.dumps(grant).encode()
    pub = key.public_key()
    pem = pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    der = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    subprocess.run(["sudo", "mkdir", "-p", str(TRUST.parent)], check=True)
    subprocess.run(["sudo", "mkdir", str(TRUST)], check=True)
    for name, value in (("operator.pub", pem), ("operator.spki-sha256", hashlib.sha256(der).hexdigest().encode())):
        subprocess.run(["sudo", "tee", str(TRUST / name)], check=True, input=value, stdout=subprocess.DEVNULL)
    (root / "grant").write_bytes(raw)
    (root / "signature").write_bytes(key.sign(DOMAIN + raw))
    return grant


def malformed_manifests(dest, restore):
    path = dest / "manifest.json"
    original = path.read_bytes()
    for kind in ("tables", "sequences", "databaseACL"):
        m = json.loads(original)
        if kind == "databaseACL":
            m["databaseACL"][0][1] = "unlisted_fixture"
        else:
            m["inventory"][kind][0][2] += 1
        changed = json.dumps(m).encode()
        path.write_bytes(changed)
        error = call(*restore, "--manifest-sha256", hashlib.sha256(changed).hexdigest(), expected=2)
        assert ("unlisted_fixture" if kind == "databaseACL" else "data mismatch") in error
    path.write_bytes(original)


def assert_clean():
    assert not subprocess.check_output(["docker", "ps", "-aq", "--filter", "name=pc3-restore-"]).strip()
    assert not subprocess.check_output(["docker", "volume", "ls", "-q", "--filter", "name=pc3-restore-"]).strip()


def interrupt_restore(restore, pin):
    # Wait for the actual database load, not pg_restore's preflight schema read.
    with subprocess.Popen([sys.executable, "tools/pc3_restore.py", *restore,
                           "--manifest-sha256", pin], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children")
        deadline = time.monotonic() + 120
        while proc.poll() is None and time.monotonic() < deadline:
            for pid in children.read_text().split():
                try:
                    argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(bytes([0]))
                except FileNotFoundError:
                    continue
                if b"--single-transaction" in argv and b"pc3_verify" in argv:
                    proc.terminate()
                    out, error = proc.communicate(timeout=60)
                    assert proc.returncode == 2 and not out and b"InterruptedError" in error
                    assert_clean()
                    print("SIGTERM during pg_restore: exit 2, zero containers and volumes", flush=True)
                    return
            time.sleep(.01)
        if proc.poll() is None:
            proc.terminate()
        raise AssertionError("missed restore subprocess")


def test_case(root, phase):
    revision = "0074_device_withdrawal" if phase == "0074" else "0089_project_authority"
    transition = phase in ("transition", "migration-only", "extended")
    if phase == "no-ledger":
        revision = "0074_device_withdrawal"
    if phase == "extended":
        revision = "0090_renewal_survivors"
    operator = "sv_transition_op"
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", revision], check=True)
    with psycopg.connect("", autocommit=True) as c:
        tenant, epoch = str(uuid4()), str(uuid4())
        c.execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) "
                  "ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch", (epoch,))
        c.execute("ALTER DATABASE postgres SET statement_timeout='5min'")
        c.execute("ALTER ROLE inv_app IN DATABASE postgres SET lock_timeout='2s'")
        c.execute("INSERT INTO inv.tenants VALUES (%s,'pc3-fixture')", (tenant,))
        c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,'online',%s,0)",
                  (tenant, new_id("nod"), str(uuid4())))
        if phase == "0089":
            # Real, incompressible input past the old pilot archive ceiling.
            c.execute("CREATE TABLE public.restore_size_fixture(payload bytea NOT NULL)")
            with c.cursor().copy("COPY public.restore_size_fixture FROM STDIN (FORMAT binary)") as cp:
                cp.set_types(["bytea"])
                for _ in range(260):
                    cp.write_row((os.urandom(1024**2),))
        c.execute("CREATE SEQUENCE public.proof_seq START 1234")
        c.execute("SELECT nextval('public.proof_seq')")
        c.execute("CREATE SEQUENCE public.not_called START 9001")
        c.execute("CREATE ROLE sv_transition_op LOGIN NOINHERIT")
        c.execute("GRANT CREATE ON DATABASE postgres TO sv_transition_op")
    if transition:
        for action in ("install", "sync-reader"):
            subprocess.run([sys.executable, "tools/install_transition_guards.py", action,
                            "--ledger-owner", operator], check=True)
    if phase in ("migration-only","no-ledger"):
        revision = "0090_renewal_survivors"
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", revision], check=True)
    dest = root / "snapshot"
    import re
    blocks = json.loads(Path("tests/isolated_commands.json").read_bytes())
    tools = Path(os.environ["RUNNER_TEMP"]) / "verified"
    password = root / "pass"
    password.write_text("127.0.0.1:5432:postgres:postgres:fixture\n")
    values = dict(repo=Path.cwd(), sha="21d1c2a36332247922126e2c146c614503d91af6", private=root, mode=phase, service="fixture",
                  config=service, password=password, owner=operator, tools=tools, python=sys.executable,
                  dest=dest, image=os.environ["RESTORE_IMAGE"])

    def execute(*steps):
        command = ""
        for step in steps:
            block = blocks[step]
            for key, value in values.items():
                assert "'" not in str(value)
                block = block.replace("'<" + key + ">'", "'" + str(value) + "'")
            assert not re.search("'<[a-z]+>'", block)
            command += block
        print("line", steps[-1], "start", flush=True)
        proc = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=240)
        print("line", steps[-1], "exit", proc.returncode, flush=True)
        if proc.returncode:
            print([int(x) for x in re.findall(r"line (\d+)", proc.stderr)],flush=True)
        assert proc.returncode == 0
        assert not subprocess.check_output(["git", "-C", tools, "status", "--porcelain", "--ignored", "--", "tools"])
        return proc.stdout

    backup, restore = ("37", "52") if phase == "0074" else ("70", "87")
    stdout = execute("12", "46", backup)
    run, _ = json.JSONDecoder().raw_decode(stdout[stdout.index("{"):])
    assert run["pinConfirmed"] is False
    values["pin"] = run["transferSha256"]
    m = json.loads((dest / "manifest.json").read_bytes())
    if phase != "0074":
        assert m["renewalProfile"] == phase
    stdout = execute("12", restore)
    path, = root.glob("out.*/restore-result.json")
    result = json.loads(path.read_bytes())
    assert result["revision"] == revision and result["rebind"] == transition
    assert result["manifestSha256"] == run["transferSha256"] and result["archiveSha256"] == m["archiveSha256"]
    assert result["pinConfirmed"] is True and result["contentMatched"] is True
    assert result["removed"] and result["network"] == "none"
    assert result["sequences"] >= 2 and result["tables"] > 0
    assert "RESTORE_OK " + revision in stdout
    print("PASS", phase, "pinConfirmed contentMatched sequences removed network-none clean", flush=True)


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true"
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as tmp:
        root = Path(tmp)
        service = root / "pg_service.conf"
        service.write_text("[fixture]\nhost=127.0.0.1\nport=5432\nuser=postgres\ndbname=postgres\n")
        os.environ.update(PGSERVICE="fixture", PGSERVICEFILE=str(service))
        try:
            test_case(root, sys.argv[1])
        finally:
            assert_clean()
