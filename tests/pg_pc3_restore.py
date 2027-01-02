"""Run only in a disposable GitHub Ubuntu job with a fresh PG16 source.

    python -m pytest tests/pg_pc3_restore.py             every phase, each on its own source cluster
    python tests/pg_pc3_restore.py <phase>               one phase on a source that already listens
"""
from contextlib import contextmanager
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
import pytest

from inv.ids import new_id

PHASES = ("0074", "0089", "no-ledger", "transition", "migration-only", "extended")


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
                except (FileNotFoundError, ProcessLookupError):
                    continue  # This child ended between the listing and the read.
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
        revision = "0091_single_operator_approval"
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
        # An installation at 0089 was made by the 0090 release; only "extended" has the current one.
        tools = "tools" if phase == "extended" else "tests/transition_0090/tools"
        for action in ("install", "sync-reader"):
            subprocess.run([sys.executable, tools + "/install_transition_guards.py", action,
                            "--ledger-owner", operator], check=True)
    if phase in ("migration-only","no-ledger"):
        revision = "0090_renewal_survivors" if transition else "0091_single_operator_approval"
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", revision], check=True)
    dest = root / "snapshot"
    options = ["--ledger-owner", operator]
    if phase in ("migration-only","extended","no-ledger"):
        options.extend(["--expect-renewal",phase])
    backup = ["backup", "--revision", revision, *options]
    if transition:
        grant = approval(root, tenant, epoch)
        backup.extend(["--approval", root/"grant", "--signature", root/"signature"])
    if phase in ("migration-only","extended","no-ledger"):
        wrong = "extended" if phase == "migration-only" else "migration-only"
        for amend in ([], ["--expect-renewal",wrong]):
            call("backup","--revision",revision,"--ledger-owner",operator,*amend,
                 "--directory",root/"mismatch",expected=2)
            assert not (root/"mismatch").exists()
    run = call(*backup, "--directory", dest)
    if os.environ.get("PC4_TOOLS") and phase in ("0074", "extended", "no-ledger"):
        import shutil
        copy = root / "pc4-copy"
        shutil.copytree(dest, copy)
        command = [sys.executable, "-I", "tools/pc4_restore.py", "--tools", os.environ["PC4_TOOLS"],
                   "--postgres", os.environ["RESTORE_IMAGE"], "--copy", str(copy),
                   "--profile", phase, "--ledger-owner", operator, "--pin", run["transferSha256"]]
        assert subprocess.run(command[:-1]+["0"*64], capture_output=True).returncode != 0
        try:
            result = json.loads(subprocess.check_output(command))
            assert all(result[k] is True for k in ("pinConfirmed", "contentMatched", "rowCountsMatched",
                       "ownerAclMatched", "sequencesMatched", "removed", "databasePropertiesMatched"))
            assert result["network"] == "none" and result["rebind"] == transition
            assert result["manifestSha256"] == run["transferSha256"]
            print("PC4 verified", phase, flush=True)
        finally:
            for f in ("manifest.json", "snapshot.dump"):
                (copy / f).unlink()
            copy.rmdir()
            assert not copy.exists() and (dest / "snapshot.dump").is_file()
            assert_clean()
            print("PC4 copy removed, source retained", flush=True)
    assert not run["pinConfirmed"] and "manifestSha256" not in run and "archiveSha256" not in run
    if phase == "0089":
        assert run["archiveBytes"] > 256 * 1024**2
    assert run["roles"] == {"0074":7,"0089":15,"transition":25,"migration-only":25,"extended":29,"no-ledger":16}[phase]
    call(*backup, "--directory", dest, expected=2)
    restore = ["restore", "--directory", dest, *options, "--image", os.environ["RESTORE_IMAGE"]]
    call(*restore, "--manifest-sha256", "0"*64, expected=2)
    m = json.loads((dest/"manifest.json").read_bytes())
    assert len(m["operational"]["settings"]) == 2 and m["operational"]["connectionLimit"] == -1
    if phase in ("migration-only","extended","no-ledger"):
        assert m["renewalProfile"] == phase
        for amend in ([], ["--expect-renewal",wrong]):
            call("restore","--directory",dest,"--ledger-owner",operator,*amend,
                 "--image",os.environ["RESTORE_IMAGE"],"--manifest-sha256",run["transferSha256"],expected=2)
    if transition:
        restore.extend(["--restore-report", root/"verified.json"])
    if phase == "0089":
        interrupt_restore(restore, run["transferSha256"])
    from datetime import datetime, timezone
    started = datetime.now(timezone.utc)
    result = call(*restore, "--manifest-sha256", run["transferSha256"])
    finished = datetime.fromisoformat(result["restoredAt"])
    assert finished.tzinfo == timezone.utc and started <= finished <= datetime.now(timezone.utc)
    assert result["pinConfirmed"] and result["manifestSha256"] == run["transferSha256"]
    assert result["contentMatched"]
    assert result["sequences"] >= 2 and result["tables"] > 0
    assert result["rebind"] == (transition)
    assert result["removed"] and result["network"] == "none"
    if transition:
        report = json.loads((root/"verified.json").read_bytes())
        assert report == dict(purpose="pc3-independent-restore/v1", operation=grant["operation"],
                              approvalSHA256=hashlib.sha256((root/"grant").read_bytes()).hexdigest(),
                              backupSHA256=result["archiveSha256"], restoreResult="verified",
                              databaseOid=m["sourceOid"], systemIdentifier=m["operational"]["systemIdentifier"])
        assert "report exists" in call(*restore, "--manifest-sha256", run["transferSha256"], expected=2)
    if phase == "0074":
        assert "first record scope" in call(*restore, "--manifest-sha256", run["transferSha256"],
                                             "--restore-report", root/"no-report.json", expected=2)
        malformed_manifests(dest, restore)
        path = dest/"manifest.json"
        raw = dest/"snapshot.dump"
        original = raw.read_bytes()
        metadata = path.read_bytes()
        for kind in ("content", "truncated"):
            if kind == "content":
                modified = dict(m, contentSha256="0"*64)
            else:
                raw.write_bytes(original[:len(original)*9//10])
                modified = dict(m, archiveSha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
                                archiveBytes=raw.stat().st_size)
            changed = json.dumps(modified).encode()
            path.write_bytes(changed)
            error = call(*restore, "--manifest-sha256", hashlib.sha256(changed).hexdigest(), expected=2)
            if kind == "content":
                assert "content mismatch" in error
            print("REFUSED", kind, flush=True)
            path.write_bytes(metadata)
            raw.write_bytes(original)
            assert_clean()
    if transition:
        restore = restore[:-2]
    raw = dest / "snapshot.dump"
    with raw.open("ab") as f:
        f.write(b"X")
    assert "archive size" in call(*restore, "--manifest-sha256", run["transferSha256"], expected=2)
    with psycopg.connect("", autocommit=True) as c:
        c.execute('CREATE ROLE unlisted_fixture')
        c.execute('GRANT SELECT ON inv.nodes TO unlisted_fixture')
    assert "unlisted_fixture" in call(*backup, "--directory", root/"unknown", expected=2)
    assert not (root/"unknown").exists()
    print("PASS", phase, flush=True)


@contextmanager
def private_root():
    assert os.environ["GITHUB_ACTIONS"] == "true"
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        service = root / "pg_service.conf"
        service.write_text("[fixture]\nhost=127.0.0.1\nport=5432\nuser=postgres\ndbname=postgres\n")
        os.environ.update(PGSERVICE="fixture", PGSERVICEFILE=str(service))
        try:
            yield root
        finally:
            for name in ("PGSERVICE", "PGSERVICEFILE"):
                del os.environ[name]
            assert_clean()


@pytest.fixture(params=PHASES)
def phase(request):
    """A new source cluster: every phase creates cluster-wide roles."""
    from node_transition_approval import TRUST

    assert os.environ["GITHUB_ACTIONS"] == "true" and not TRUST.exists()
    source = subprocess.check_output(
        ["docker", "run", "--pull=never", "-d", "-p", "127.0.0.1:5432:5432", "-e", "POSTGRES_PASSWORD",
         os.environ["RESTORE_IMAGE"]], env=os.environ | {"POSTGRES_PASSWORD": os.environ["PGPASSWORD"]}, text=True).strip()
    try:
        # The server that initdb starts for its own use does not listen on TCP.
        for _ in range(60):
            if not subprocess.run(["pg_isready", "-h", "127.0.0.1", "-p", "5432"], stdout=subprocess.DEVNULL).returncode:
                break
            time.sleep(1)
        else:
            raise AssertionError("source startup")
        yield request.param
    finally:
        subprocess.run(["docker", "rm", "-fv", source], check=True, stdout=subprocess.DEVNULL)
        if TRUST.exists():  # created by this phase
            subprocess.run(["sudo", "rm", "-r", str(TRUST)], check=True)


@pytest.fixture
def root(phase):
    with private_root() as path:
        yield path


if __name__ == "__main__":
    with private_root() as directory:
        test_case(directory, sys.argv[1])
