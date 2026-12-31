"""Only on a fresh hosted runner, with a disposable PostgreSQL cluster and signing key."""
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from retire_preserved_db import PURPOSE, TRUST, digest


def main():
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
    assert os.environ["INV_RELEASE_COMPOSE_PROJECT"] == "pc3fixture"
    root = Path(os.environ["PRIVATE"])
    backup = root / "held"
    name = "saintvision_preserved_20000101_000000"
    dsn = os.environ["INV_MIGRATION_DSN"].replace("+psycopg", "")
    assert psycopg.conninfo.conninfo_to_dict(dsn)["host"] == "127.0.0.1"
    key = Ed25519PrivateKey.generate()
    pub = key.public_key()
    assert not TRUST.exists()
    subprocess.run(["sudo", "install", "-d", "-m", "0755", TRUST.parent, TRUST], check=True)
    for file, blob in [
        ("operator.pub", pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)),
        ("operator.spki-sha256", digest(pub.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).encode()),
    ]:
        subprocess.run(["sudo", "tee", TRUST / file], input=blob, stdout=subprocess.DEVNULL, check=True)
        subprocess.run(["sudo", "chmod", "0644", TRUST / file], check=True)
    report = root / "held.checked"
    approval = root / "grant"
    signature = root / "signature"
    manifest = backup / "manifest.json"
    m = json.loads(manifest.read_bytes())
    oid = m["sourceOid"]
    now = datetime.now(timezone.utc)
    with psycopg.connect(dsn, autocommit=True) as c:
        def attempt(expected, *, target=name, confirm=name, execute=True, missing=False, invalid=False, **changes):
            grant = dict(purpose=PURPOSE, operation=operation, database=name, databaseOid=oid,
                         systemIdentifier=m["operational"]["systemIdentifier"], manifestSha256=digest(manifest.read_bytes()),
                         restoreSha256=digest(report.read_bytes()), expires=(now + timedelta(minutes=10)).isoformat())
            grant.update(changes)
            raw = json.dumps(grant).encode()
            approval.write_bytes(raw)
            signature.write_bytes(key.sign(PURPOSE.encode()+b"\0"+raw) if not invalid else bytes(64))
            cmd = [sys.executable, "tools/retire_preserved_db.py", "--database", target, "--directory", backup,
                   "--report", report, "--approval", root/"missing" if missing else approval, "--signature", signature]
            master, slave = pty.openpty()
            try:
                if execute:
                    cmd.append("--execute")
                    os.write(master, (confirm+"\n").encode())
                proc = subprocess.run(cmd, stdin=slave, capture_output=True, timeout=60)
            finally:
                os.close(master)
                os.close(slave)
            observed = json.loads(proc.stdout)
            assert proc.returncode == (2 if expected == "validation" else 0) and observed["status"] == expected, observed
            if expected in ("retired", "already-absent"):
                assert observed["rolesReady"] is True
            else:
                assert c.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone() == (oid,)
            return observed.get("reason")

        operation = str(uuid4())
        attempt("checked", execute=False)
        for kwargs in [dict(target="saintvision"), dict(target=name+"x"), dict(missing=True), dict(invalid=True),
                       dict(confirm="saintvision"), dict(databaseOid=oid+1), dict(systemIdentifier="0"),
                       dict(expires=now.isoformat()), dict(manifestSha256="0"*64), dict(restoreSha256="1"*64)]:
            attempt("validation", **kwargs)
        original = report.read_bytes()
        for field in ("contentMatched", "pinConfirmed", "ownerAclMatched", "sequencesMatched", "rowCountsMatched",
                      "databasePropertiesMatched", "removed", "manifestSha256", "archiveSha256"):
            report.write_text(json.dumps({**json.loads(original), field: False}))
            assert attempt("validation") in ("restore", "archive")
        report.write_bytes(original)
        dump = backup / "snapshot.dump"
        original = dump.read_bytes()
        dump.write_bytes(original[:-1])
        assert attempt("validation") == "archive"
        dump.write_bytes(original)
        with psycopg.connect(dsn, dbname=name):
            assert attempt("validation") == "catalogue"
        c.execute("ALTER DATABASE saintvision_preserved_20000101_000000 CONNECTION LIMIT 1")
        assert attempt("validation") == "catalogue"
        c.execute("ALTER DATABASE saintvision_preserved_20000101_000000 CONNECTION LIMIT 0")
        with psycopg.connect(dsn, dbname=name, autocommit=True) as saved:
            saved.execute("CREATE SEQUENCE public.retirement_test_marker")
        assert attempt("validation") == "changed"
        with psycopg.connect(dsn, dbname=name, autocommit=True) as saved:
            saved.execute("DROP SEQUENCE public.retirement_test_marker")
        attempt("checked", execute=False)
        assert attempt("validation", database=name+"0") == "target"
        attempt("retired")
        attempt("already-absent")
        print("Retirement gates, verified retirement and absent retry passed")


if __name__ == "__main__":
    main()
