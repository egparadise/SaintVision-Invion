"""Cold restores only, on a freshly provisioned hosted runner."""
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from founding_linux import docker
from node_transition_approval import TRUST, digest
import node_founding_backup as b
import node_founding_status as status
import pc3_restore


def before_begin(h, folder, pin):
    from pg_founding_handover import BLOCKS, clean, sha

    home = h.r.tmp
    doc = json.loads((home / "final/founding.json").read_bytes())
    assert h.name == "saintvision" and doc["epoch"] == h.r.epoch
    password = home / "restore.pass"
    fields = h.password.read_text().strip().split(":")
    assert fields[2] == h.name and len(fields) == 5
    h.r.put(password, "".join(":".join(fields[:2]+[db]+fields[3:])+"\n"
                             for db in (h.name, "pc3_verify", "postgres")).encode())
    source = "".join((BLOCKS / f"NB-{n}.bash").read_text() for n in ("T0", "T1", "137a"))
    source = source.replace("{{C19_PC3_RESTORE_SHA256}}", sha(Path("tools/pc3_restore.py")))
    source = re.sub(r"tooldir '<[^']+>'", "tooldir /root/approved-tools", source)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()

    def check(path, epoch, label, error=None):
        values = dict(REPO=Path.cwd(), APPROVED_SHA=head, PYTHON_BIN=sys.executable, PRIVATE=home,
                      SERVICE="trial", SERVICE_FILE=h.service, PASS_FILE=password, OWNER=h.role,
                      EPOCH=epoch, OPERATION=doc["operation"], BACKUP=path, PIN=sha(path/"manifest.json"),
                      ROLLBACK=Path("tests/begin_rollback.py").resolve(), TOOL_PYTHON=sys.executable)
        script = re.sub(r"([A-Z_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
                        lambda m: m[1]+"="+shlex.quote(str(values[m[1]])), source)
        out = subprocess.run(["bash", "-c", script], env=clean(), capture_output=True, text=True, timeout=180)
        reason = re.findall(r"^Stopped: ([a-zA-Z0-9 ]+)", out.stderr, re.M)
        with psycopg.connect(h.r.owner) as c:
            assert c.execute("SELECT FROM pg_database WHERE datname='pc3_verify'").fetchone() is None
        if error:
            if out.returncode != 2 or [x.strip() for x in reason] != [error] or "RESTORE_CHECK_OK" in out.stdout:
                raise RuntimeError(label, out.returncode, reason)
        else:
            if out.returncode or "RESTORE_CHECK_OK" not in out.stdout:
                raise RuntimeError(label, out.returncode, reason)
            proof, = home.glob("out.*/begin-restore-check.json")
            result = json.loads(proof.read_bytes())
            assert result["action"] == "check" and result["manifestSha256"] == pin
            assert result["contentMatched"] and result["rebound"] and result["foundingBefore"] == ["none"]
        print("NB137A", label, "rejected" if error else "restored, compared, removed", flush=True)

    missing = home/"missing-dump"
    missing.mkdir(mode=0o700)
    shutil.copy2(folder/"manifest.json", missing/"manifest.json")
    check(missing, h.r.epoch, "incomplete", "FileNotFoundError")
    check(folder, str(uuid4()), "other-epoch", "epoch")
    check(home/"before-plan", h.r.epoch, "prior-S8", "approval state is not the one just before begin")
    check(folder, h.r.epoch, "S11")


def after_close(r, doc, folder, identity):
    raw = (folder/"backup.json").read_bytes()
    inv = b.parse(raw)
    signature = (folder/"backup.sig").read_bytes()
    b.validate(raw, doc, inv["backups"], inv["expires"])

    def verify(target, expected):
        return b.check_cutover(confirmation=b.CONFIRM, raw=raw, signature=signature, directory=target,
                               trust=TRUST, authenticate=b.age_authenticator(identity), **b.scope(expected))

    with pytest.raises(ValueError, match="backup approval scope differs"):
        verify(folder, dict(doc, epoch=str(uuid4())))
    with tempfile.TemporaryDirectory(dir=r.tmp) as temp:
        root = Path(temp)
        partial = root/"partial"
        shutil.copytree(folder, partial)
        (partial / next(n for n in b.names(doc) if n.endswith("-state.tar"))).unlink()
        with pytest.raises((FileNotFoundError, ValueError)):
            verify(partial, doc)
        assert verify(folder, doc) == digest(raw)
        with b.retained_backups(folder, inv["backups"]) as retained:
            retained(contents=True)
            evidence = {}
            for name in sorted(b.names(doc)):
                path = root/name
                with (folder/name).open("rb") as encrypted, path.open("xb") as plain:
                    subprocess.run([b.AGE, "-d", "-i", identity], stdin=encrypted, stdout=plain,
                                   env=b.ENV, check=True, stderr=subprocess.DEVNULL, timeout=60)
                if name == b.DB:
                    continue
                node, role = name[:-4].split("-")
                member, = [m for m in doc["members"].values() if m["id"] == node]
                with path.open("rb") as tar:
                    evidence[name] = b.inspect_tar(tar, member, role)
                target = root/node/role
                target.mkdir(parents=True)
                with tarfile.open(path) as tar:
                    tar.extractall(target, filter="data")
                if role == "state":
                    assert digest((target/"peer-policy.json").read_bytes()) == member["policy"]
                else:
                    leaf = b.x509.load_pem_x509_certificate((target/"node-cert.pem").read_bytes())
                    assert leaf.fingerprint(b.hashes.SHA256()).hex() == member["leaf"]
            b.verify_objects(doc, evidence, TRUST)
            restore_database(r, doc, root/b.DB)
            retained(contents=True)
    print("COLD_RESTORE_OK db, ledger, five node configurations and states; missing and epoch refused", flush=True)


def restore_database(r, doc, archive):
    image = docker("inspect", "--format", "{{.Image}}", "saintvision-postgres")
    with psycopg.connect(r.handover.live.read_text().strip()) as c:
        c.read_only = True
        roles = c.execute("SELECT rolname FROM pg_roles WHERE left(rolname,3)<>'pg_' AND rolname<>'postgres'").fetchall()
        size, = c.execute("SELECT pg_database_size(current_database())").fetchone()
    with pc3_restore.isolated(image, size) as env:
        opts = dict(host=env["PGHOST"], dbname="postgres", port=5432, user="postgres")
        with psycopg.connect(**opts) as c:
            for role, in roles:
                c.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(role)))
        with archive.open("rb") as dump:
            subprocess.run(["pg_restore", "-w", "--single-transaction", "--exit-on-error", "-d", "postgres"],
                           stdin=dump, env=env, stderr=subprocess.DEVNULL, check=True, timeout=180)
        with psycopg.connect(**opts) as c:
            report = status.inspect(c, b.canonical(doc), "complete", TRUST)
            assert c.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton").fetchone() == (doc["epoch"],)
            assert report["ok"] and report["archiveOK"] and len(report["nodes"]) == 5
            assert all(row["channelVersion"] == 1 and row["hashOK"] for row in report["nodes"])
