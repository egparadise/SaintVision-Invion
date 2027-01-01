"""CI only. No host database or saved credentials are used."""

from datetime import datetime, timezone
import hashlib, os, secrets, subprocess, sys, tempfile, time
from pathlib import Path
from uuid import uuid4
import psycopg
from psycopg.conninfo import make_conninfo
from restore_roles import prepare, policy
from inv.ids import new_id
from rehearse_lan_upgrade import retain_snapshot, inventory
from rehearse_independent_restore import docker, rehearse, RehearsalFailure, Postgres


def run(revision, directory):
    assert os.getenv("GITHUB_ACTIONS") == "true"
    name = "sv-role-source-" + uuid4().hex
    password = secrets.token_hex(24)
    target = "postgres:16"
    container = docker(
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_PASSWORD",
        target,
        env={**os.environ, "POSTGRES_PASSWORD": password},
    ).stdout.strip()
    try:
        port = docker("port", container, "5432/tcp").stdout.strip().split(":")[-1]
        owner = make_conninfo(
            host="127.0.0.1", port=port, user="postgres", dbname="postgres", password=password
        )
        for _ in range(120):
            try:
                with psycopg.connect(owner):
                    break
            except psycopg.OperationalError:
                time.sleep(0.25)
        if revision == "0074_device_withdrawal":
            with psycopg.connect(owner, autocommit=True) as c:
                c.execute("CREATE DATABASE saintvision")
            owner=make_conninfo(owner,dbname="saintvision")
        with psycopg.connect(owner) as conn:
            conn.execute("CREATE ROLE inv_kernel NOLOGIN NOINHERIT")
            try:
                prepare(conn, {"inv_app": True, "inv_kernel": True})
            except ValueError:
                assert conn.execute(
                    "SELECT rolname,rolinherit FROM pg_roles WHERE rolname LIKE 'inv_%'"
                ).fetchall() == [("inv_kernel", False)]
            else:
                raise AssertionError("mismatched role accepted")
            conn.rollback()
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/postgres"
        if revision == "0074_device_withdrawal":
            url=url.rsplit("/",1)[0]+"/saintvision"
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", revision],
            env={**os.environ, "INV_MIGRATION_DSN": url, "INV_DATABASE_URL": url},
            capture_output=True,
        )
        assert proc.returncode == 0, "source migration"
        tenant, epoch = str(uuid4()), str(uuid4())
        with psycopg.connect(owner) as conn:
            conn.execute(
                "INSERT INTO inv.control_epoch(singleton,epoch) VALUES (true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",
                (epoch,),
            )
            conn.execute("INSERT INTO inv.tenants VALUES (%s,'synthetic')", (tenant,))
            conn.execute(
                "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES (%s,%s,'online',%s,0)",
                (tenant, new_id("nod"), epoch),
            )
        if revision == "0074_device_withdrawal":
            import json
            root = Path(subprocess.check_output(["sudo","-n","mktemp","-d","/root/pc4trial.XXXXXXXX"],text=True).strip())
            original = root/"backup"
            copy = directory.parent/"pc4-copy"
            copy.mkdir(mode=0o700)
            out = directory.parent/"verified"
            py = ["sudo","-n","env","PYTHONPATH="+os.environ["PYTHONPATH"],sys.executable,"-B"]
            config = f"[fixture]\nhost=127.0.0.1\nport={port}\nuser=postgres\ndbname=saintvision\n"
            for fname, value in (("service",config),("pass",f"127.0.0.1:{port}:*:postgres:{password}\n")):
                subprocess.run(py+["-c","import os,sys;os.umask(0o077);open(sys.argv[1],'xb').write(sys.stdin.buffer.read())",root/fname],input=value.encode(),check=True)
            pins=json.loads(subprocess.check_output(py+["tools/founding_snapshot.py","capture","--backup",original,
                "--service","fixture","--service-file",root/"service","--pass-file",root/"pass","--tenant",tenant,"--epoch",epoch]))
            os.umask(0o077)
            for f in ("manifest.json","snapshot.dump"):
                (copy/f).write_bytes(subprocess.check_output(["sudo","-n","cat",original/f]))
            assert json.loads((copy/"manifest.json").read_bytes())["sourceHeads"] == [revision]
            subprocess.run([sys.executable,"-I","tools/pc4_founding_restore.py","--copy",copy,"--original",original,
                "--pin",pins["manifestSha256"],"--archive",pins["archiveSha256"],"--out",out,
                "--tools",os.environ["PC4_TOOLS"],"--postgres",os.environ["RESTORE_IMAGE"]],check=True)
            subprocess.run(py+["-c", """import sys,shutil,os,founding_prepare
from pathlib import Path
os.umask(0o077)
root=Path(sys.argv[1])
dest=root/'proof'
dest.mkdir()
for f in ('witness.json','result.json'):
    shutil.copyfile(Path(sys.argv[2])/f,dest/f)
scope,_,result,_=founding_prepare.verified_restore(dest)
assert scope==dict(tenant=sys.argv[3],epoch=sys.argv[4]) and result['finalHeads']==['0091_single_operator_approval']
""",root,out,tenant,epoch],check=True)
            for f in ("manifest.json","snapshot.dump"):
                (copy/f).unlink()
            copy.rmdir()
            assert not copy.exists()
            print("0074 product capture -> PC4 -> original verified_restore 0091 PASS",flush=True)
            return
        with psycopg.connect(owner) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
            columns, before = inventory(conn)
            roles = conn.execute(
                """SELECT rolname,rolinherit,rolcanlogin FROM pg_roles WHERE oid IN (
                SELECT refobjid FROM pg_shdepend WHERE refclassid='pg_authid'::regclass AND dbid=(SELECT oid FROM pg_database WHERE datname=current_database())) ORDER BY 1"""
            ).fetchall()
            assert not any(login for _, _, login in roles)
            assert {r: i for r, i, _ in roles} == policy([revision], set())
            dump = Postgres(container).run(
                "pg_dump",
                [
                    "--dbname",
                    make_conninfo(owner, port=5432),
                    "--format=custom",
                    "--snapshot",
                    snapshot,
                ],
            )
            assert dump.returncode == 0
            archive = dump.stdout
            retain_snapshot(
                directory,
                archive,
                dict(
                    scope="local-pilot-database-snapshot",
                    createdAt=datetime.now(timezone.utc).isoformat(),
                    sourceHeads=[revision],
                    columns=columns,
                    sourceInventory=before,
                    tenantId=tenant,
                    recoveryEpoch=epoch,
                ),
            )
        pin = hashlib.sha256(archive).hexdigest()
        if os.environ.get("PC4_TOOLS"):
            import shutil
            import json
            copy = directory.parent / "pc4-copy"
            out = directory.parent / "verified"
            original = "/root/synthetic/isolated"
            shutil.copytree(directory, copy)
            manifest = hashlib.sha256((copy / "manifest.json").read_bytes()).hexdigest()
            command = [sys.executable, "-I", "tools/pc4_founding_restore.py", "--copy", str(copy),
                       "--original", original, "--pin", manifest, "--archive", pin, "--out", str(out),
                       "--tools", os.environ["PC4_TOOLS"], "--postgres", os.environ["RESTORE_IMAGE"]]
            subprocess.run(command, check=True)
            result = (out / "result.json").read_bytes()
            assert json.loads((out / "witness.json").read_bytes()) == dict(
                backup=original, manifest=manifest, archive=pin, result=hashlib.sha256(result).hexdigest())
            assert json.loads(result)["status"] == "passed"
            for f in ("manifest.json", "snapshot.dump"):
                (copy / f).unlink()
            copy.rmdir()
            assert not copy.exists() and (directory / "snapshot.dump").read_bytes() == archive
            print("S3 verified_restore and copy cleanup PASS", flush=True)
        try:
            report = rehearse(directory, pin, target)
        except RehearsalFailure as exc:
            print(
                "failed",
                exc.report["failedStage"],
                exc.report["errorType"],
                exc.report.get("unknownRoleCount"),
                flush=True,
            )
            raise
        assert report["securitySchemaMatched"] and report["disposableClusterRemoved"]
        assert report["bootstrapRoles"] == [r[0] for r in roles]
        print("independent restore, security comparison, replay, isolation and cleanup PASS")
        with psycopg.connect(owner) as conn:
            conn.execute('CREATE ROLE "Unlisted Reader" NOLOGIN')
            conn.execute('GRANT SELECT ON inv.nodes TO "Unlisted Reader"')
            conn.execute('CREATE ROLE "Policy Reader" NOLOGIN')
            conn.execute(
                'CREATE POLICY synthetic_reader ON inv.nodes FOR SELECT TO "Policy Reader" USING (false)'
            )
        other = directory.parent / "unlisted"
        dump = Postgres(container).run(
            "pg_dump", ["--dbname", make_conninfo(owner, port=5432), "--format=custom"]
        )
        assert dump.returncode == 0
        retain_snapshot(
            other,
            dump.stdout,
            dict(
                scope="local-pilot-database-snapshot",
                sourceHeads=[revision],
                columns=columns,
                sourceInventory=before,
                tenantId=tenant,
                recoveryEpoch=epoch,
            ),
        )
        try:
            rehearse(other, hashlib.sha256(dump.stdout).hexdigest(), target)
        except RehearsalFailure as exc:
            assert exc.report["failedStage"] == "inspect-archive-roles"
            assert exc.unknown_roles == ["Policy Reader", "Unlisted Reader"]
            assert exc.report["unknownRoleCount"] == 2
            assert exc.report["unknownRoleNameSha256"] == [
                hashlib.sha256(name.encode()).hexdigest() for name in exc.unknown_roles
            ]
            assert all(name not in str(exc.report) for name in exc.unknown_roles)
            assert exc.report["disposableClusterRemoved"]
        else:
            raise AssertionError("unlisted roles accepted")
        print("Existing role mismatch and unknown grant and policy roles refused before restore")
    finally:
        docker("rm", "-f", container)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        run(sys.argv[1], Path(tmp) / "backup")
