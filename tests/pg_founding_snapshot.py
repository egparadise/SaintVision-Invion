"""Linux PG16 exercise on a disposable 0074 source only, never a field service."""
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


def trial(home, conn):
    tenant, epoch = conn.execute(
        "SELECT tenant_id::text,epoch::text FROM inv.tenants CROSS JOIN inv.control_epoch"
    ).fetchone()
    service, password = home / "service", home / "password"
    service.write_text("[fixture]\nhost=127.0.0.1\nport=55432\nuser=postgres\ndbname=saintvision\n")
    password.write_text("127.0.0.1:55432:*:postgres:fixture\n")
    out = home / "backup"
    partial = home / "backup.s3-partial"

    def call(action, *args, ok=True):
        proc = subprocess.run([sys.executable, "-B", "tools/founding_snapshot.py", action,
                               "--backup", out, *args], capture_output=True, text=True, timeout=45,
                              env=dict(os.environ, PGDATABASE="wrong", PGHOST="invalid.invalid"))
        assert proc.returncode == (0 if ok else 2), (action, proc.returncode, proc.stderr)
        if ok:
            return json.loads(proc.stdout)
        assert not proc.stdout and "password" not in proc.stderr

    options = ["--service", "fixture", "--service-file", service, "--pass-file", password,
               "--tenant", tenant, "--epoch", epoch]
    call("capture", *options[:-1], str(uuid4()), ok=False)
    password.chmod(0o644)
    call("capture", *options, ok=False)
    password.chmod(0o600)
    with conn.transaction():
        conn.execute("LOCK public.users IN ACCESS EXCLUSIVE MODE")
        start = time.monotonic()
        call("capture", *options, ok=False)
        elapsed = time.monotonic() - start
        assert 2 <= elapsed < 10 and not out.exists() and not partial.exists()
        print("busy source refused in seconds", round(elapsed, 3), flush=True)
    partial.mkdir()
    debris = partial / "snapshot.dump"
    debris.write_bytes(b"partial")
    call("capture", *options, ok=False)
    call("status", ok=False)
    call("cleanup", "--confirm", "0" * 64, ok=False)
    assert debris.read_bytes() == b"partial"
    debris.unlink()
    partial.rmdir()

    # Kill the real CLI at publication after retain_snapshot has fsynced both files.
    interrupt = """
import os, runpy, signal, sys
sys.path.insert(0, 'tools')
def stop(event, args):
    if event == 'os.rename' and args[0].endswith('.s3-partial/payload'):
        os.kill(os.getpid(), signal.SIGKILL)
sys.addaudithook(stop)
runpy.run_path('tools/founding_snapshot.py', run_name='__main__')
"""
    stopped = subprocess.run([sys.executable, "-B", "-c", interrupt, "capture", "--backup", out,
                              *options], timeout=45)
    assert stopped.returncode == -9 and not out.exists()
    debris = partial / "payload" / "snapshot.dump"
    assert debris.stat().st_size > 0
    before = call("status")
    debris.write_bytes(b"changed")
    call("cleanup", "--confirm", before["confirm"], ok=False)
    debris.unlink()
    debris.symlink_to(password)
    call("status", ok=False)
    debris.unlink()
    debris.write_bytes(b"partial")
    assert call("cleanup", "--confirm", call("status")["confirm"])["cleaned"]
    assert not partial.exists() and password.exists()

    def cluster():
        return conn.execute("SELECT oid,datname FROM pg_database ORDER BY oid").fetchall(), conn.execute(
            "SELECT oid,rolname FROM pg_roles ORDER BY oid").fetchall()

    original = cluster()
    pins = call("capture", *options)
    assert not pins["restoreVerified"] and set(p.name for p in out.iterdir()) == {"snapshot.dump", "manifest.json"}
    for name, key in (("snapshot.dump", "archiveSha256"), ("manifest.json", "manifestSha256")):
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == pins[key]
    call("capture", *options, ok=False)
    call("cleanup", "--confirm", before["confirm"], ok=False)
    assert call("status") == {"published": True, "partial": False}
    assert cluster() == original
    print("capture OK", pins["archiveBytes"], "bytes; no source DB or role changes", flush=True)
    import founding_prepare
    from argparse import Namespace
    witness = home / "witness"
    founding_prepare.restore(Namespace(out=witness, backup=out, image="postgres:16"))
    scope, _, receipt, _ = founding_prepare.verified_restore(witness)
    assert scope == dict(tenant=tenant, epoch=epoch)
    assert receipt["finalHeads"] == ["0091_single_operator_approval"] and cluster() == original
    print("independent restore verified", receipt["cleanup"]["status"], flush=True)


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() != 0:
        raise SystemExit("Disposable Linux runner only")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/root") as root, psycopg.connect(
        "host=127.0.0.1 port=55432 user=postgres dbname=saintvision password=fixture", autocommit=True
    ) as conn:
        trial(Path(root), conn)
