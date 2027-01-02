"""S3 to first renewal on a fresh hosted PG16. The same admin.dsn crosses 01b."""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from pg_full_schema import upgrade
from transition_operator_rights import operator_rights, operator_check

BLOCKS = Path(__file__).with_name("founding_blocks")
HEAD = "0091_single_operator_approval"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def clean():
    return {k: v for k, v in os.environ.items() if not k.startswith(("INV_", "PG"))}


def terminal(argv, replies, env):
    """Answer only known prompts in an isolated terminal. Never dump the transcript."""
    import pexpect

    child = pexpect.spawn(
        str(argv[0]), list(map(str, argv[1:])), env=env, encoding="utf-8", timeout=100, echo=False
    )
    try:
        for prompt, target in replies:
            if child.expect([prompt, pexpect.EOF]) != 0:
                raise RuntimeError("terminal stopped before confirmation")
            child.sendline(target + (" " + child.match.group(1) if child.match.groups() else ""))
        child.expect(pexpect.EOF)
        output = child.before
    finally:
        child.close(force=True)
    return child.exitstatus, output


STATE = Path("/etc/saintvision/founding-server")  # fixed in NB-159 and NB-256
DATA = Path("/root/new-data")
BACKUP = Path("/root/sv-backup-db")
INSTALL = Path("/run/sv-install-db")


def passed(number, step=""):
    print("BLOCK_OK NB-" + str(number), step, flush=True)


class Handover:
    receipts = {}

    def site_files(self):
        """Stand-ins for the files of NB-231 and NB-240a. The database, its container and its password are the real ones here."""
        from founding_linux import docker

        word = conninfo_to_dict(self.r.owner)["password"]
        assert re.fullmatch("[0-9a-f]{64}", word)
        for folder in (DATA, BACKUP):
            folder.mkdir(mode=0o700)
        spec = json.loads(docker("inspect", "saintvision-postgres"))[0]
        volume, = [m["Name"] for m in spec["Mounts"] if m["Destination"] == "/var/lib/postgresql/data"]
        listed = dict(project="second", postgres=dict(container=spec["Id"], image=spec["Image"], volume=volume))
        self.r.put(DATA / "data-services.json", json.dumps(listed).encode())
        self.r.put(DATA / "server.env", ("INV_RELEASE_COMPOSE_PROJECT=second\nINV_POSTGRES_VOLUME=" + volume
                                         + "\nPOSTGRES_PASSWORD=" + word + "\n").encode())
        self.r.put(BACKUP / "pass", ("127.0.0.1:5432:saintvision:postgres:" + word + "\n").encode())
        self.r.put(BACKUP / "service.conf", b"[sv_backup]\nhost=127.0.0.1\nport=5432\ndbname=saintvision\nuser=postgres\n"
                   b"passfile=/root/sv-backup-db/pass\noptions=-c default_transaction_read_only=on\n")

    def script(self, number, values):
        source = "".join((BLOCKS / ("NB-" + n + ".bash")).read_text(encoding="utf-8") for n in ("T0", "T1", number))
        values = dict(REPO=Path.cwd(), APPROVED_SHA=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                      PYTHON_BIN=sys.executable, PRIVATE=self.r.tmp, **values)
        return re.sub(r"([A-Z0-9_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
                      lambda m: m[1] + "=" + shlex.quote(str(values[m[1]])), source)

    def access(self, step, ledger="none"):
        """NB-256 as its own text."""
        path = self.r.tmp / ("access-" + step)
        self.r.put(path, self.script("256", dict(STEP=step, OUT=DATA, PIN=sha(DATA / "data-services.json"), LEDGER=ledger, WHO="none")).encode())
        code, output = terminal(["/bin/bash", path], [], clean())
        token = dict(state="ADMIN_DSN_PLACED", open="INSTALL_DB_OPEN PGSERVICE=sv_install", close="INSTALL_DB_CLOSED")[step]
        if code != 0 or token not in output:
            raise RuntimeError(("NB-256", step, code, re.findall(r"중단: [^:\r\n]{1,90}", output)))
        assert INSTALL.exists() == (step == "open")
        passed(256, step)

    def __init__(self, r, linux):
        self.r, self.linux = r, linux
        self.role = "founding_" + uuid4().hex[:12]
        self.name = conninfo_to_dict(r.owner)["dbname"]
        self.live = linux.dsn
        assert self.live == STATE / "admin.dsn"
        self.site_files()
        self.live.unlink()  # the harness wrote the runtime login here. The field has the installer's own, from NB-256
        self.access("state")
        self.before = sha(self.live)
        self.service = r.tmp / "install.conf"
        self.password = r.tmp / "install.pass"
        d = conninfo_to_dict(r.owner)
        r.put(
            self.service,
            (
                "[trial]\n" + "".join(k + "=" + d[k] + "\n" for k in ("dbname", "host", "port", "user"))
            ).encode(),
        )
        r.put(
            self.password,
            (":".join(d[k] for k in ("host", "port", "dbname", "user", "password")) + "\n").encode(),
        )
        self.block("read")

    def block(self, step, reject=False):
        """The database login is opened right before the block that needs it and closed right after."""
        if step not in ("install", "swap"):
            return self.show(step, reject)
        self.access("open", "none" if step == "install" else self.role)
        try:
            self.show(step, reject)
        finally:
            self.access("close")

    def show(self, step, reject=False):
        installer = step in ("install", "swap")
        number = "138" if step == "install" else "180"
        values = dict(
            REPO=Path.cwd(),
            APPROVED_SHA=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            PYTHON_BIN=sys.executable,
            PRIVATE=self.r.tmp,
            STEP=step,
            STATE=self.live.parent,
            TENANT=self.r.tenant,
            EPOCH=self.r.epoch,
            OWNER="none" if step == "read" else self.role,
            BEFORE=self.before if step == "swap" else "none",
            SERVICE="sv_install" if installer else "none",
            SERVICE_FILE=INSTALL / "service.conf" if installer else "none",
            PASS_FILE=INSTALL / "pass" if installer else "none",
        )

        def read(n):
            return (BLOCKS / ("NB-" + n + ".bash")).read_text(encoding="utf-8")

        source = read("T0") + read("T1") + read(number)
        source = re.sub(
            r"([A-Z_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
            lambda m: m[1] + "=" + shlex.quote(str(values[m[1]])),
            source,
        )
        source = source.replace(
            "{{C19_INSTALL_GUARDS_SHA256}}", sha(Path("tools/install_transition_guards.py"))
        )
        script = self.r.tmp / ("terminal-" + step)
        self.r.put(script, source.encode())
        replies = (
            [(r"번호 ([0-9]{4}): ", self.name if step == "install" else self.role)] if installer else []
        )
        code, output = terminal(["/bin/bash", script], replies, clean())
        if reject:
            if (
                code in (0, None)
                or "창설 표 계정의 접속이 아닙니다" not in output
                or sha(self.live) != self.before
            ):
                raise RuntimeError("missing explicit rejection of original login")
            print("NB180_UNSWAPPED_REJECTED wrong founding login, original unchanged", flush=True)
            return
        token = {"install": "FOUNDING_TABLES_INSTALLED", "read": "ADMIN_DSN"}.get(step, "FOUNDING_LOGIN_OK")
        if (
            code
            or code is None
            or token not in output
            or (step != "install" and "sha256=" + sha(self.live) not in output)
        ):
            raise RuntimeError(
                (
                    "NB-" + number,
                    step,
                    code,
                    re.findall(r"(?:중단: |refused|ERROR: )[^:\r\n]{1,65}", output),
                )
            )
        print("NB-" + number, step, token, flush=True)
        passed(number, step)

    def prepare(self, action):
        import founding_prepare as prep

        target = self.r.tmp / ("s3-" + action)
        args = [
            sys.executable,
            "tools/founding_prepare.py",
            action,
            "--public",
            self.linux.public,
            "--evidence",
            self.linux.evidence,
            "--dsn-file",
            self.live,
            "--out",
            target,
        ]
        replies = []
        if action == "installation":
            replies = [
                ("Confirm " + slot + " SHA256: ", prep.bundle(self.linux.public, slot))
                for slot in sorted(prep.SLOTS)
            ]
        else:
            args.extend(["--temporary", "--requester", self.r.person])
        code, out = terminal(args, replies, dict(clean(), PGOPTIONS="-c default_transaction_read_only=on"))
        if code != 0:
            raise RuntimeError(
                (
                    action,
                    code,
                    re.findall(r"\w+Error|InsufficientPrivilege|[a-z_]+\.py.*, line [0-9]+", out),
                )
            )
        assert sha(self.live) == self.before
        print("S3_READ_ONLY_OK", action, flush=True)
        return json.loads((target / (action + ".json")).read_bytes())

    def install(self):
        upgrade(self.r.owner, HEAD)
        self.block("install")
        with psycopg.connect(self.r.owner, autocommit=True) as db:
            for stmt in operator_rights(self.role):
                db.execute(stmt)
            query, expected = operator_check(self.role)
            if db.execute(query).fetchall() != expected:
                raise RuntimeError("S4 documented role check differs")
        subprocess.run(
            [
                sys.executable,
                "tools/check_transition_definer_profile.py",
                "--expect",
                "transition",
                "--operator-role",
                self.role,
            ],
            env=dict(clean(), INV_AUDIT_DSN=self.r.owner),
            check=True,
        )
        self.block("check", reject=True)
        self.block("swap")
        self.after = sha(self.live)
        assert (
            self.before != self.after
            and sha(self.live.with_name("admin.dsn.before-founding")) == self.before
        )
        self.check()
        return self.live.read_text().strip()

    def check(self):
        self.block("check")
        assert sha(self.live) == self.after
        with psycopg.connect(self.live.read_text().strip()) as db:
            assert db.execute("SELECT current_user,session_user").fetchone() == (self.role, self.role)

    def enable(self, db):
        from base64 import b64encode
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        import approval_mode
        from inv.ids import new_id
        from inv.single_receipt import fingerprint
        import single_operator_db as auth

        r = self.r
        r.single = True
        actor = r.jwt.subject("requester")
        user = new_id("usr")
        auth.tenant_scope(db, r.tenant)
        db.execute(
            "INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'synthetic') ON CONFLICT DO NOTHING",
            (r.tenant, "t" + r.tenant[:8]),
        )
        db.execute(
            """INSERT INTO public.users(user_id,tenant_id,external_subject,email,display_name,status)
                    VALUES(%s,%s,%s,%s,'synthetic','active')""",
            (user, r.tenant, actor, user + "@example.invalid"),
        )
        db.execute(
            "INSERT INTO inv.business_subjects(tenant_id,subject_id,user_id) VALUES(%s,%s,%s)",
            (r.tenant, actor, user),
        )
        db.execute(
            """INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve,can_git)
                   VALUES(%s,%s,%s,true,true,true,true)""",
            (r.tenant, actor, r.person),
        )

        def mode(action, *args):
            p = subprocess.run(
                [sys.executable, "tools/approval_mode.py", action, "--tenant", r.tenant, *args],
                capture_output=True,
                env=dict(clean(), INV_PROVISION_DSN=r.owner),
                timeout=30,
            )
            if p.returncode:
                raise RuntimeError((action, json.loads(p.stdout)["refused"]))
            return json.loads(p.stdout)

        mode("close-bootstrap")
        measurement, _ = auth.measure_login(db, r.tenant, actor)
        key = r.enable_key = Ed25519PrivateKey.generate()
        folder = r.trust / "approval-mode"
        r.put(
            folder / "owner.pub",
            key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
        )
        r.put(folder / "owner.spki-sha256", fingerprint(key).encode())
        decision, document, signature = [r.tmp / n for n in ("decision", "enable.json", "enable.sig")]
        r.put(decision, b"synthetic decision")
        mode(
            "prepare-enable",
            "--user-id",
            user,
            "--measurement",
            str(measurement),
            "--receipt-spki",
            fingerprint(r.product),
            "--decision",
            decision,
            "--reason",
            "synthetic",
            "--out",
            document,
        )
        r.put(signature, b64encode(key.sign(approval_mode.DOMAIN + document.read_bytes())))
        assert (
            mode(
                "enable-single",
                "--document",
                document,
                "--signature",
                signature,
                "--confirm",
                sha(document),
            )["version"]
            == 1
        )
        print("S5_S6_INSTALLER_OK", flush=True)

    def restore_check(self, directory, pin):
        from founding_linux import command, docker

        image = docker("inspect", "--format", "{{.Image}}", "saintvision-postgres")
        result = json.loads(
            command(
                sys.executable,
                "tools/pc3_restore.py",
                "restore",
                "--directory",
                directory,
                "--image",
                image,
                "--manifest-sha256",
                pin,
                "--ledger-owner",
                self.role,
                "--expect-renewal",
                "extended",
                env=clean(),
            )
        )
        assert result["manifestSha256"] == pin and result["revision"] == HEAD
        assert all(
            result[k]
            for k in ("removed", "contentMatched", "ownerAclMatched", "sequencesMatched", "rebind")
        )
        print("ISOLATED_RESTORE_OK", directory.name, flush=True)

    def stop_login(self, step):
        self.access("open", self.role)
        try:
            return self.stop_login_open(step)
        finally:
            self.access("close")

    def stop_login_open(self, step):
        """NB-181 reads the installation login from the files of NB-256. Nothing is typed but the confirmation."""
        import pexpect

        path = Path("/etc/saintvision/stop-permit/worker.dsn")
        if step == "create":
            assert not os.path.lexists(path.parent)
        else:
            prior = sha(path)
        source = "".join(
            (BLOCKS / ("NB-" + n + ".bash")).read_text(encoding="utf-8") for n in ("T0", "T1", "181")
        )
        params = dict(
            REPO=Path.cwd(),
            APPROVED_SHA=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            PYTHON_BIN=sys.executable,
            PRIVATE=self.r.tmp,
            STEP=step,
        )
        source = re.sub(
            r"([A-Z_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
            lambda m: m[1] + "=" + shlex.quote(str(params[m[1]])),
            source,
        )
        script = self.r.tmp / ("stop-login-" + step)
        self.r.put(script, source.encode())
        child = pexpect.spawn(
            "/bin/bash", [str(script)], env=clean(), encoding="utf-8", timeout=45, echo=False
        )
        try:
            child.expect_exact("DB=" + self.name + " 로그인=")
            child.expect(r"(sv_stop_[a-f0-9]{24}) ")
            worker = child.match[1]
            if step != "check":
                child.expect(r"번호 ([0-9]{4}): ")
                child.sendline(worker + " " + child.match[1])
            child.expect_exact(
                ("STOP_LOGIN_RETIRED " if step == "revoke" else "STOP_LOGIN_READY ") + worker
            )
            child.expect(pexpect.EOF)
        except (pexpect.EOF, pexpect.TIMEOUT):
            raise RuntimeError("NB-181 failed: " + step) from None
        finally:
            child.close(force=True)
        assert child.exitstatus == 0 and sha(self.live) == self.after
        assert step == "create" or sha(path) == prior
        dsn = path.read_text().strip()
        assert conninfo_to_dict(dsn)["user"] == worker and worker != self.role
        print("NB181_OK", step, flush=True)
        passed(181, step)
        return dsn

    def restart(self):
        from founding_linux import docker
        from inv.db import Database
        from inv.observer_worker import ObservationWorker
        from lan_execution import NodeTLSClient
        from lan_pilot import tls
        import time
        import httpx

        self.check()
        state = json.loads((self.live.parent / "private-state.json").read_bytes())
        if state["adminDSN"] != self.live.read_text().strip():
            raise RuntimeError("founding identity changed in saved state")
        docker("start", "saintvision-control-plane")
        for _ in range(100):
            try:
                with self.linux.api(None) as api:
                    result = api.get(
                        "/v1/operations/kill-switch",
                        headers={"Authorization": "Bearer " + self.r.jwt.token()},
                    )
                    assert result.json()["killSwitchActive"]
                    break
            except httpx.TransportError:
                time.sleep(0.2)
        else:
            raise RuntimeError("control plane failed restart")
        db = Database(self.r.runtime, recovery_epoch=self.r.epoch)
        client = NodeTLSClient(**{**tls(self.live.parent), "timeout": 35})
        assert ObservationWorker(db, client).once(self.r.tenant)["observed"] == 5
        print("S13_RUNTIME_OBSERVED_FIVE", flush=True)

    def kill(self):
        with self.linux.api(None) as api:

            def post(route, body, code):
                headers = {"Authorization": "Bearer " + self.r.jwt.token(), "Idempotency-Key": str(uuid4())}
                result = api.post("/v1/operations/" + route, headers=headers, json=body)
                assert result.status_code == code, (route, result.status_code)
                return result.json()

            data = dict(expectedVersion=0, reasonCode="maintenance")
            row = post("containment-approvals", dict(data, operation="kill", nodeId=None), 201)
            proposal = row["approvalId"]
            assert (
                post(
                    "containment-approvals/" + proposal + "/decision",
                    dict(contentDigest=row["contentDigest"], decision="protective"),
                    200,
                )["status"]
                == "approved"
            )
            assert post("kill-switch", dict(data, approvalId=proposal), 202)["applied"]
        self.r.kill = proposal
        print("S7_RUNTIME_KILL_OK", flush=True)
        return proposal


def test_read_only_to_founding_first_renewal(tmp_path, monkeypatch, request):
    from founding_linux import hosted
    from pg_founding_crash import exercise

    hosted()
    assert os.environ["INV_INITIAL_WINDOW"] == "1" and os.environ["INV_FOUNDING_CONTAINERS"] == "1"
    assert os.environ["INV_FOUNDING_REAL_WAIT"] == "1"
    from first_founding_real import install_normal
    install_normal(tmp_path)
    dsn = os.environ["INV_TEST_ADMIN_DSN"]
    d = conninfo_to_dict(dsn)
    assert d["host"] == "127.0.0.1" and d["dbname"] == "postgres"
    name = "saintvision"  # NB-137a literal. CREATE below must succeed on a fresh runner.
    epoch = str(uuid4())
    role = "sv_runtime"  # the name of the field. NB-256 knows no other runtime login
    STATE.mkdir(mode=0o700)
    (STATE / "public").mkdir(mode=0o700)
    (tmp_path / "state").mkdir(mode=0o700)  # the harness still reads this name. It is the same folder
    subprocess.run(["mount", "--bind", STATE, tmp_path / "state"], check=True)
    password = uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        assert admin.info.server_version // 10000 == 16
        assert sorted(admin.execute("SELECT datname FROM pg_database WHERE NOT datistemplate").fetchall()) == sorted([("postgres",),(name,)])
    installer = make_conninfo(dsn, dbname=name)
    upgrade(installer, "0074_device_withdrawal")
    with psycopg.connect(installer, autocommit=True) as db:
        db.execute("INSERT INTO inv.control_epoch(epoch) VALUES(%s)", (epoch,))
        db.execute(
            sql.SQL("CREATE ROLE {} LOGIN IN ROLE inv_kernel PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
        reader = make_conninfo(installer, user=role, password=password)
        exercise(
            (db, reader, epoch), tmp_path, monkeypatch, request, True, "single-operator", handover=Handover
        )
