"""Step 11 in one operator terminal: checks before the window, NB-121, the backup, WAL, the first record."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

import first_record
from first_record import interrupt_scan, only_one_record
from terminal import Terminal, block, expect, last_json, note, where

RESTORE = Path("/var/lib/field-restore")
ARCHIVE = ("-c", "archive_mode=on", "-c", "archive_timeout=6", "-c", "archive_command=cp %p /tmp/%f")
REVIEW_DB = "field_review"
PRECHECK_PYTHON = Path("/usr/bin/python3.12")


def write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(data)
    return path


def folder(path):
    path.mkdir(mode=0o700)
    return path


class Flow:
    """One shell is opened once. Nothing is reset between the blocks except what the document says."""

    def __init__(self, request):
        self.request, self.dsn = request, request["database"]["dsn"]
        self.product, self.tools = Path(request["repository"]), Path(os.environ["FIELD_TOOLS"])
        self.info = conninfo_to_dict(self.dsn)
        self.dba = folder(Path(request["workspace"]) / "field-dba")
        self.home, self.private = folder(self.dba / "home"), folder(self.dba / "private")
        write(self.home / ".pg_service.conf", "".join(
            f"[{name}]\nhost={self.info['host']}\nport={self.info['port']}\nuser={self.info['user']}\ndbname={db}\n"
            for name, db in (("source", self.info["dbname"]), ("review", REVIEW_DB))).encode())
        write(self.home / ".pgpass", ":".join((self.info["host"], self.info["port"], "*", self.info["user"],
                                                self.info["password"])).encode() + b"\n")
        self.outputs = self.rounds = 0
        self.term = Terminal(self.product, {"HOME": str(self.home)}, (self.info["password"],))

    def sql(self, query, values=None, dbname=None):
        with psycopg.connect(self.dsn, autocommit=True, **({"dbname": dbname} if dbname else {})) as conn:
            cursor = conn.execute(query, values)
            return cursor.fetchone() if cursor.description else None

    def paste(self, label, name, values, code, *words, asked=0, bare=(), **options):
        return expect(f"{name} {label}".strip(), self.term.paste(block(name, values, bare=bare), **options),
                      code, *words, asked=asked)

    def type(self, label, text, code, *words):
        return expect(label, self.term.paste(text), code, *words, asked=0)

    def held(self):
        """What the next block will find in this shell."""
        _, out, _ = self.term.paste(
            'printf "%s|" "$REPO" "$PYTHON_BIN" "$APPROVED_SHA" "$PRIVATE" "$PWD" "$-" "$(umask)" '
            '"${SERVICE-}${PIN-}${MODE-}${IMAGE-}${REPORT-}${SOURCE-}${REVIEW-}${CHECK-}${RESTORE_TOOLS_DIR-}'
            '${SERVICE_FILE-}${APPROVAL-}${TOOL_PYTHON-}"; compgen -e PG; echo; trap')
        return out

    def steady(self, label, services=""):
        now = self.held()
        if now.replace(services, "", 1).strip() != self.first:
            note("FAIL terminal changed after", label, repr(self.first), repr(now))
            raise AssertionError(label)
        note("ok   terminal unchanged after", label)

    # -- before the window ---------------------------------------------------------------------
    def before(self, operator, writer):
        self.operator = operator
        self.sql(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(REVIEW_DB)))
        system, self.oid = self.sql("SELECT (pg_control_system()).system_identifier::text,oid FROM pg_database "
                                    "WHERE datname=current_database()")
        write(self.private / "approved", f"{system}\n{self.oid}\n".encode())
        write(self.private / "settings", json.dumps({
            "service": "source", "expected": "source", "operator": operator,
            "services": str(self.home / ".pg_service.conf"), "passwords": str(self.home / ".pgpass")}).encode())
        self.term.helper("T0")
        code, out, _ = self.term.paste(block("T1", {
            "후보 저장소 폴더": self.product, "최종 승인 SHA 40자": os.environ["FIELD_SHA"],
            "비공개 작업 폴더": self.private}))
        assert code == 0 and "중단" not in out, out
        self.first = self.held().strip()
        self.paste("without the service names", "window-check", (), None, "원본 DB의 서비스 이름 미지정")
        self.type("service names", "SOURCE_SERVICE=source REVIEW_SERVICE=review", 0)
        assert self.paste("extension absent", "window-check", (), 0).splitlines()[-2:] == ["ABSENT", "확인 끝"]
        review = {"관리 DB의 PGSERVICE": "review"}
        pair = {"원본 DB의 PGSERVICE": "source", **review}
        self.paste("before NB-05", "NB-06", review, 1, "준비되지 않음")
        self.paste("same database twice", "NB-05", dict(pair, **{"관리 DB의 PGSERVICE": "source"}), 2, "같은 DB")
        self.paste("with another name", "NB-05", pair, 2, "대상이나 번호가 다릅니다", asked=1, target="postgres")
        assert self.paste("still absent", "window-check", (), 0).splitlines()[-2:] == ["ABSENT", "확인 끝"]
        self.paste("", "NB-05", pair, 0, asked=1, target=REVIEW_DB)
        version, = self.sql("SELECT extversion FROM pg_extension WHERE extname='pg_walinspect'", dbname=REVIEW_DB)
        assert self.paste("installed", "window-check", (), 0).splitlines()[-2:] == [version, "확인 끝"]
        self.paste("", "NB-06", review, 0, "READY")
        assert self.sql("SELECT count(*) FROM pg_extension WHERE extname='pg_walinspect'") == (0,)
        # The fixture's own writer login holds one table right which no approved profile has.
        self.ready_for_backup("with an unknown login", "NB-120", "0090", 1, "NB-120 0090", "MISMATCH objects 1")
        self.writer(writer, "REVOKE", "FROM")
        self.ready_for_backup("", "NB-120", "0090", 0, "NB-120 0090", "MATCH checked 0")
        self.steady("the checks before the window")
        # 11-3 begins: no block in the document, the written commands are typed.
        self.type("transition guards install", 'PGSERVICE=source "$PYTHON_BIN" tools/install_transition_guards.py '
                  f"install --ledger-owner {operator}", 0)
        self.writer(writer, "GRANT", "TO")

    def writer(self, login, action, side):
        self.sql(sql.SQL(f"{action} INSERT ON public.fixture_writer_sample {side} {{}}").format(sql.Identifier(login)))

    def ready_for_backup(self, label, name, mode, code, *words):
        self.outputs += 1
        values = {"새 판 precheck.py 절대 경로": RESTORE / "precheck.py",
                  "복원 가상 환경 bin/python 절대 경로": RESTORE / "venv/bin/python",
                  "별도 승인된 최종 Python 실행 파일 절대 경로": PRECHECK_PYTHON,
                  "승인한 복원 도구 체크아웃 절대 경로": self.tools,
                  "관리자 설정 파일 절대 경로": self.private / "settings",
                  "두 세션이 확인한 approved 절대 경로": self.private / "approved",
                  "새 빈 관리자 전용 폴더 절대 경로": folder(self.private / f"check-{self.outputs}")}
        if name == "NB-120":
            values["0090 또는 migration-only 또는 extended"] = mode
        out = self.paste(label, name, values, code, *words)
        assert out.splitlines()[-1] == f"종료 코드 {code}"

    # -- NB-121, independent backup and restore ------------------------------------------------
    def prepared(self, request, initial):
        self.approval, self.signature = initial / "approval.json", initial / "approval.sig"
        self.operation = json.loads(self.approval.read_bytes())["operation"]
        self.writer("fixture_writer_" + request["runId"], "REVOKE", "FROM")
        self.type("sync-reader", 'PGSERVICE=source "$PYTHON_BIN" tools/install_transition_guards.py sync-reader '
                  f"--ledger-owner {self.operator}", 0, "readerGranted")
        self.type("definer check", 'INV_AUDIT_DSN=service=source "$PYTHON_BIN" '
                  f"tools/check_transition_definer_profile.py --expect transition --operator-role {self.operator}",
                  0, "matches_reviewed_policy")
        self.type("a service left exported", "export PGSERVICE=source", 0)
        self.ready_for_backup("with a PG value left in the shell", "NB-121", None, 2, "NB-121 extended",
                              "UNKNOWN unconfirmed 0")
        self.type("the value removed", "unset PGSERVICE", 0)
        self.ready_for_backup("", "NB-121", None, 0, "NB-121 extended", "MATCH checked 0")
        self.steady("NB-121")
        self.proof = self.independent()

    def independent(self, services=""):
        from node_transition_approval import TRUST
        self.rounds += 1
        again, base = self.rounds > 1, folder(self.private / f"independent-{self.rounds}")
        image = subprocess.check_output(["docker", "image", "inspect", "-f", "{{.Id}}", "postgres:16"], text=True).strip()
        python = RESTORE / "venv/bin/python"

        def dump(operator=self.operator):
            return {"원본 DB의 PGSERVICE": "source", "서비스 파일": self.home / ".pg_service.conf",
                    "암호 파일": self.home / ".pgpass", "11단계 승인서 파일": self.approval,
                    "11단계 승인서의 서명 파일": self.signature, "승인 SHA 복원 도구 체크아웃 폴더": self.tools,
                    "복원 도구 python": python, "아직 없는 새 백업 폴더": base / "backup", "승인된 운영자 역할": operator}
        if not again:
            self.paste("with a blank left", "NB-56a", dump(None), 2, "채우지 않은 값")
            assert not (base / "backup").exists()
        pin = last_json(self.paste("second round" if again else "", "NB-56a", dump(), 0, "백업할 서비스: source",
                                   limit=300))["transferSha256"]
        self.steady("NB-56a", services)
        moved = shutil.copytree(base / "backup", base / "moved")
        report = base / "verified.json"

        def restore(pin=pin, private=self.private):
            return {"이 서버의 비공개 작업 폴더": private, "최종 승인 SHA 40자": os.environ["FIELD_SHA"],
                    "백업이 준 transferSha256": pin, "sha256:으로 시작하는 원본 PG16 이미지 ID": image,
                    "복원 도구 python": python, "아직 없는 새 보고서 파일": report,
                    "승인 SHA 복원 도구 체크아웃 폴더": self.tools, "옮긴 백업 사본 폴더": moved,
                    "승인된 운영자 역할": self.operator}
        if not again:
            # NB-T1 left a good PRIVATE in this shell. The forgotten blank must not silently use it.
            self.paste("with its private folder left blank", "NB-56b", restore(private=None), None, "PRIVATE 값을 고쳐")
            self.paste("with another pin", "NB-56b", restore("0" * 64), 2, "Stopped: manifest pin", "저장하지 않았습니다")
            assert not report.exists()
        out = self.paste("second round" if again else "", "NB-56b", restore(), 0,
                         "RESTORE_OK 0090_renewal_survivors", limit=420)
        self.steady("NB-56b", services)
        for kind in (("ps", "-aq"), ("volume", "ls", "-q")):
            assert not subprocess.check_output(["docker", *kind, "--filter", "name=pc3-restore-"]).strip()
        sha = re.search(r"archiveSha256=([0-9a-f]{64})", out)[1]
        digest = re.search(r"^([0-9a-f]{64})  " + re.escape(str(report)) + "$", out, re.M)[1]
        found = json.loads(report.read_bytes())
        # The service of this block, not one left in the shell, decided which database was saved.
        assert (found["databaseOid"], found["operation"], found["backupSHA256"]) == (self.oid, self.operation, sha)
        installed = TRUST / "restore-verifications" / (self.operation + ".sha256")
        if again:
            write(base / "previous-pin", installed.read_bytes())
            installed.unlink()
        installed.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write(installed, digest.encode())
        return dict(report=report, dump=base / "backup/snapshot.dump", sha=sha)

    # -- WAL position and the two preparations -------------------------------------------------
    def quiet(self):
        return self.sql("""SELECT pg_current_wal_insert_lsn()::text,
            (SELECT count(*) FROM pg_stat_activity WHERE pid<>pg_backend_pid() AND backend_type NOT IN
              ('archiver','autovacuum launcher','background writer','checkpointer','walwriter',
               'logical replication launcher')) + (SELECT count(*) FROM pg_prepared_xacts)""")

    def wal_rows(self):
        code, out, _ = self.term._run(block("wal-position"), 20)
        lines = [line for line in out.splitlines() if "|" in line or len(line) == 24]
        assert code is None and len(lines) == 2, out
        done, failed, last = lines[1].split("|")
        return lines[0], int(done), int(failed), last

    def prepare(self, label):
        names, = self.sql("SELECT array_agg(datname::text ORDER BY datname) FROM pg_database WHERE datallowconn")
        assert set(names) == {"postgres", "template1", REVIEW_DB}
        for attempt in range(1, 4):
            began = time.monotonic()
            self.term._run("psql -X -At -d service=source", 20)
            start = self.wal_rows()
            self.term._run("\\q", 20)
            for options in ("FREEZE, ANALYZE", "FREEZE"):
                for name in names:
                    self.type(f"vacuum {options} {name}",
                              f"psql -X -q -v ON_ERROR_STOP=1 -d 'service=source dbname={name}' -c 'VACUUM ({options})'", 0)
            self.type("checkpoint", "psql -X -q -v ON_ERROR_STOP=1 -d service=source -c CHECKPOINT", 0)
            self.term._run("psql -X -At -d service=source", 20)
            row = target = self.wal_rows()
            for _ in range(45):
                if row[3] == target[0]:
                    break
                time.sleep(1)
                row = self.wal_rows()
            self.term._run("\\q", 20)
            kept = row[3] == target[0] and row[1] > start[1] and row[2] == start[2]
            time.sleep(30)
            first = self.quiet()
            time.sleep(10)
            second = self.quiet()
            good = kept and first == second and first[1] == 0
            note("ok  " if good else "info", "wal-position", label, f"try={attempt} archived={kept}",
                 f"start={start} target={target} last={row}", f"unchanged={first == second} others={first[1]} seconds={time.monotonic() - began:.0f}")
            if good:
                return
        note("FAIL wal-position", label)
        raise AssertionError("no quiet interval in three preparations")

    # -- NB-131, NB-132, NB-133 and the first record -------------------------------------------
    def access(self):
        """Everything these three blocks may change, read by an own administrator connection."""
        return self.sql("""SELECT d.datconnlimit, (SELECT jsonb_agg(jsonb_build_array(x.grantor::int8,x.grantee::int8,
              x.privilege_type,x.is_grantable) ORDER BY x.grantor,x.grantee,x.privilege_type)
              FROM aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) x),
            r.rolcanlogin, r.rolpassword, r.rolvaliduntil::text, r.oid::int8,
            (SELECT setconfig FROM pg_db_role_setting WHERE setrole=r.oid AND setdatabase=0),
            (SELECT jsonb_agg(to_jsonb(o) ORDER BY o.oid) FROM pg_authid o WHERE o.oid<>r.oid)
            FROM pg_database d JOIN pg_authid r ON r.rolname='sv_cutover_login_'||d.oid
            WHERE d.datname=current_database()""")

    def without(self, state, role):
        return [row for row in state[1] if (row[1], row[2]) != (role, "CONNECT")]

    def login_block(self, label, name, code, *words, **options):
        values = {"원본 DB의 PGSERVICE": "source", "서비스 파일": self.home / ".pg_service.conf",
                  "암호 파일": self.home / ".pgpass"}
        if name == "NB-131":
            values["승인 SHA 복원 도구 체크아웃 폴더"] = self.tools
        if name != "NB-132" and not options:
            options = {"target": self.info["dbname"]}
        return self.paste(label, name, values, code, *words, asked=int(name != "NB-132"), limit=90, **options)

    def unchanged(self, label, name, *words, **options):
        before, files = self.access(), self.files()
        self.login_block(label, name, 2, *words, **options)
        assert self.access() == before and self.files() == files, label

    def files(self):
        return {str(p): p.read_bytes() if p.is_file() else None for p in
                (self.private / "first-record-access.json", *sorted(self.keys.glob("*")), self.keys) if p.exists()}

    def issue(self, label):
        before = self.access()
        out = self.login_block(label, "NB-131", 0, "FIRST_RECORD_LOGIN_ISSUED")
        password = (self.keys / "pass").read_text().strip().rsplit(":", 1)[1]
        assert len(password) == 48 and password not in self.passwords and password not in out
        self.passwords.append(password)
        self.term.hide.append(password)
        now = self.access()
        role, mine = now[5], [row for row in now[1] if row[1] == now[5]]
        assert now[0] == 1 and now[2] and now[3].startswith("SCRAM-SHA-256$") and [r[2] for r in mine] == ["CONNECT"]
        assert self.without(now, role) == [row for row in before[1] if (row[1], row[2]) != (0, "CONNECT")]
        assert now[7] == before[7]
        left, = self.sql("SELECT extract(epoch FROM rolvaliduntil-clock_timestamp()) FROM pg_authid WHERE oid=%s", (role,))
        assert 840 < left <= 900, left
        assert self.keys.stat().st_mode & 0o777 == 0o700
        assert all(p.stat().st_mode & 0o777 == 0o600 and p.stat().st_uid == 0 for p in self.keys.iterdir())
        self.clean_tools(label)
        self.steady("NB-131")

    def clean_tools(self, label):
        """NB-56a and NB-131 refuse a tool folder with any extra file, so no block may leave one."""
        left = subprocess.check_output(["git", "-C", str(self.tools), "status", "--porcelain", "--untracked-files=all",
                                        "--ignored", "--", "tools"], text=True).splitlines()
        if left:
            note("FAIL the restore tool folder is no longer clean after NB-131", label, left)
            raise AssertionError(label)
        assert not (self.tools / "tools/__pycache__").exists()
        note("ok   restore tool folder clean after NB-131", label)

    def withdraw(self, label):
        before = self.access()
        self.login_block(label, "NB-132", 0, "FIRST_RECORD_LOGIN_WITHDRAWN")
        now = self.access()
        role = now[5]
        assert (now[0], now[1]) == (before[0], self.without(before, role)) and now[2:4] == (False, None)
        assert now[7] == before[7] and not self.keys.exists()
        assert self.sql("SELECT count(*) FROM pg_stat_activity WHERE usesysid=%s", (role,)) == (0,)
        self.steady("NB-132")

    def command(self, label, action, *words, limit=180):
        """The written prefix, then the product's own command. A subshell hides the test's short pause from bash."""
        common = ["--guard-key", self.state / "key", "--inventory", self.state / "relations.json", "--generation", "1",
                  "--approval", self.approval, "--signature", self.signature, "--restore-report", self.proof["report"],
                  "--independent-backup", self.proof["dump"], "--backup-sha256", self.proof["sha"]]
        return self.term.paste('( PGSERVICEFILE="$PRIVATE/first-record-login/service.conf" PGSERVICE=first-record '
                               '"$PYTHON_BIN" tools/node_first_record_command.py '
                               + shlex.join(map(str, (action, *common, *words))) + "; exit $? )", limit=limit)

    def execute(self, action, *words):
        import five_fleet_first_record as admission
        code, out, _ = self.command(action, action, *words)
        if code:
            match = re.search(r"First-record admission refused \(([A-Za-z_]+)\)\.", out)
            if not match:
                note("FAIL", action, f"exit={code}", out[-800:])
                raise AssertionError(action)
            raise admission.FixtureGuardRefusal(action, match[1])

    def capture(self, reader):
        """The inspection backup through the same service file, as written for the new backup."""
        import five_fleet_backup as backup
        real = subprocess.run

        def run(command, **options):
            if command[:2] == ["docker", "exec"] and "pg_dump" in command:
                env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
                env.update(PGSERVICEFILE=str(self.keys / "service.conf"), PGSERVICE="first-record")
                command = ["pg_dump", "--role", reader, "--no-password", "-Fc"]
                options["env"] = env
            return real(command, **options)
        with patch.object(backup.subprocess, "run", run):
            backup.recovery_set(self.request, create=True, inspection=("", reader, ""))

    def record(self, request, initial):
        import five_fleet_first_record as admission
        from node_first_record import roles
        self.keys, self.passwords = self.private / "first-record-login", []
        for setting in ("log_statement='all'", "log_min_duration_statement=0"):
            self.sql("ALTER SYSTEM SET " + setting)
        self.sql("SELECT pg_reload_conf()")
        self.prepared(request, initial)
        home = Path(request["workspace"]) / "operator"
        self.state = folder(home / "first-record")
        folder(self.state / "attempts")
        names, = self.sql("""SELECT array_agg(n.nspname||'.'||c.relname) FROM pg_class c JOIN pg_namespace n
            ON n.oid=c.relnamespace WHERE c.relkind IN ('r','p','S','m','f')
            AND NOT (n.nspname IN ('pg_catalog','information_schema') AND c.oid<16384)
            AND NOT (n.nspname='pg_toast' AND EXISTS(SELECT FROM pg_class p WHERE p.reltoastrelid=c.oid))""")
        write(self.state / "relations.json",
              json.dumps({name: admission.CATEGORIES.get(name, "other") for name in names}).encode())
        write(self.state / "key", os.urandom(32))
        with psycopg.connect(self.dsn) as conn:
            login, reader, _ = roles(conn)
        self.first_issue()
        original = self.original
        self.prepare("first round")
        for trial in range(1, 5):
            attempt = folder(self.state / "capture-1")
            if (interrupt_scan(self.execute, attempt, self.dsn, login)
                    and only_one_record(self.dsn, attempt, "sv_wal_review.pg_get_wal_records_info")):
                break
            attempt.rename(self.state / f"unused-{trial}")
        else:
            raise AssertionError("no single-record interval in four real scans")
        self.unchanged("before the withdrawal", "NB-133", "NB-132를 먼저 실행합니다")
        service = dict(host=self.info["host"], port=self.info["port"], dbname=self.info["dbname"])
        session = psycopg.connect(**service, user=login, password=self.passwords[-1], autocommit=True)
        assert session.execute("SELECT session_user::text").fetchone() == (login,)
        self.withdraw("with an open session")
        try:
            session.execute("SELECT 1")
            raise AssertionError("the session survived")
        except psycopg.OperationalError:
            session.close()
        self.withdraw("again")
        try:
            psycopg.connect(**service, user=login, password=self.passwords[-1], connect_timeout=5).close()
            raise AssertionError("the old password still opens the database")
        except psycopg.OperationalError:
            note("ok   the withdrawn password is refused")
        self.type("review service", "export PGSERVICE=review", 0)
        self.paste("on the review database", "review-scan", (), 0, "RESTART_FROM_BASELINE_ONLY", bare={
            "STATE/capture-N": attempt, "APPROVAL": self.approval, "KEY": self.state / "key"})
        self.type("review service removed", "unset PGSERVICE", 0)
        # No right is taken away by hand here: the second backup must pass after NB-132 alone.
        self.proof = self.independent()
        saved = (self.private / "first-record-access.json").read_bytes()
        self.issue("second round")
        assert (self.private / "first-record-access.json").read_bytes() == saved
        self.prepare("second round")
        attempt = folder(self.state / "capture-2")
        left, = self.sql("SELECT extract(epoch FROM rolvaliduntil-clock_timestamp()) FROM pg_authid WHERE rolname=%s", (login,))
        assert left > 360, left
        began, recovery = time.monotonic(), home / "recovery"
        self.execute("baseline", "--output", attempt / "before", "--capture-dir", attempt)
        self.capture(reader)
        self.execute("seal", "--before", attempt / "before", "--output", attempt / "sealed", "--recovery", recovery,
                     "--capture-dir", attempt)
        self.execute("insert", "--attempts", self.state / "attempts", "--recovery", recovery, "--sealed",
                     attempt / "sealed", "--confirm", admission.CONFIRM, "--capture-dir", attempt)
        note("ok   baseline, backup, seal, insert", f"seconds={time.monotonic() - began:.0f} login left={left:.0f}")
        self.withdraw("after the record")
        assert self.sql("SELECT count(*) FROM sv_transition.first_records") == (1,)
        self.type("source service", "export PGSERVICE=source", 0)
        self.paste("after the record", "reconcile", (), 0, "RECORDED_FULL_RESTORE_CLOSED", bare={
            "<승인파일>": self.approval, "<복원보고서>": self.proof["report"]})
        self.type("source service removed", "unset PGSERVICE", 0)
        database = sql.Identifier(self.info["dbname"])
        self.sql(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 7").format(database))
        self.unchanged("with another limit", "NB-133", "저장해 둔 원래 값과도, 막은 값과도 다릅니다")
        self.sql(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 1").format(database))
        self.unchanged("with another name", "NB-133", "대상이나 번호가 다릅니다", target=REVIEW_DB)
        self.login_block("", "NB-133", 0, "DATABASE_ACCESS_RESTORED 접속 한도")
        now = self.access()
        assert now[:2] == original[:2] and now[2:4] == (False, None) and now[7] == original[7], "not restored"
        assert not (self.private / "first-record-access.json").exists()
        assert len(list(self.private.glob("first-record-access.restored-*.json"))) == 1
        self.steady("NB-133")
        self.search()

    def first_issue(self):
        self.original = self.access()
        database, other = sql.Identifier(self.info["dbname"]), sql.Identifier("field_other_login")
        with psycopg.connect(self.dsn):
            self.unchanged("with another connection", "NB-131", "다른 접속이나 준비된 거래가 남아 있습니다")
        self.sql(sql.SQL("CREATE ROLE {} LOGIN").format(other))
        self.sql(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, other))
        self.unchanged("with another login's own right", "NB-131", "따로 받은 다른 로그인이 있습니다")
        self.sql(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(database, other))
        self.sql(sql.SQL("DROP ROLE {}").format(other))
        self.unchanged("with another name", "NB-131", "대상이나 번호가 다릅니다", target=REVIEW_DB)
        self.unchanged("with another number", "NB-131", "대상이나 번호가 다릅니다",
                       answer=lambda number: f"{self.info['dbname']} {int(number) % 9000 + 1000}")
        assert self.access() == self.original and not self.files()
        self.issue("first round")
        self.unchanged("while already issued", "NB-131", "이미 발급돼 있습니다")

    def search(self):
        """The issued passwords must be nowhere but in the two removed files."""
        shown = self.home / "history"
        self.type("command history", f"history -w {shown}", 0)
        typed = shown.read_text(encoding="utf-8")
        container = "sv5h-" + self.request["runId"] + "-pg"
        logs = subprocess.run(["docker", "logs", container], capture_output=True, check=True)
        text = (logs.stdout + logs.stderr).decode("utf-8", "replace")
        assert "FIRST_RECORD_LOGIN_ISSUED" in typed and "NOLOGIN PASSWORD NULL" in text and "REVOKE CONNECT" in text
        counts = [(typed.count(p), text.count(p)) for p in self.passwords]
        note("ok  " if counts == [(0, 0)] * 2 else "FAIL", "issued passwords in the history and the database log", counts,
             "stored verifiers in the log", text.count("SCRAM-SHA-256$"))
        assert counts == [(0, 0)] * 2
        left = [str(p) for p in self.private.rglob("*") if p.is_file()
                and any(w.encode() in p.read_bytes() for w in self.passwords)]
        assert not left, left
        assert not self.term.closed


class Done(Exception):
    pass


def stage():
    import five_fleet_first_record as admission
    import five_fleet_initial as initial
    import install_transition_guards as guards

    request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    flow = Flow(request)

    def install(conn, owner):
        flow.before(owner, "fixture_writer_" + request["runId"])

    def admit(request, path):
        flow.record(request, path)
        raise Done

    try:
        with where(), patch.object(guards, "install", install), patch.object(admission, "admit", admit):
            try:
                initial.run(request)
            except Done:
                Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]).write_text(json.dumps({"result": "PASS"}))
                return
    finally:
        flow.term.close()
    raise AssertionError("admission was bypassed")


if __name__ == "__main__":
    stage() if sys.argv[1:2] == ["_stage"] else first_record.main(__file__, "flow", ARCHIVE)
