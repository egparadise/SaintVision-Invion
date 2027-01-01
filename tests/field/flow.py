"""Step 11 in one operator terminal: checks before the window, NB-121, the backup, WAL, the first record."""
import json
import os
from pathlib import Path
import re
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
        # The fixture admission reads only this one value before its command list is replaced below.
        write(folder(Path(request["workspace"]) / "operator/independent") / "backup.sha256", self.proof["sha"].encode())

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
        else:
            # The written withdrawal is only NOLOGIN, no password and no session. The login's own
            # CONNECT right from its issue is still on the database, and the backup tool stops on it.
            self.paste("second round, CONNECT right left", "NB-56a", dump(), 2, f'Unlisted roles: ["sv_cutover_login_{self.oid}"]')
            assert not (base / "backup").exists()
            self.connect("REVOKE", "FROM")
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

    def connect(self, action, side):
        self.sql(sql.SQL(f"{action} CONNECT ON DATABASE {{}} {side} {{}}").format(
            sql.Identifier(self.info["dbname"]), sql.Identifier(f"sv_cutover_login_{self.oid}")))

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

    # -- first record --------------------------------------------------------------------------
    def capture(self, original, state, home, initial, trust, execute, capture, limit, review=None):
        import five_fleet_first_record as admission
        from node_first_record import roles
        cells = dict(zip(execute.__code__.co_freevars, (c.cell_contents for c in execute.__closure__)))
        common = cells["common"]

        def use(proof):
            for option, value in (("--restore-report", proof["report"]), ("--independent-backup", proof["dump"]),
                                  ("--backup-sha256", proof["sha"])):
                common[common.index(option) + 1] = str(value)

        def run(action, *words):
            if action != "baseline":
                return execute(action, *words)
            left, = self.sql("SELECT extract(epoch FROM rolvaliduntil-now()) FROM pg_authid WHERE rolname=%s", (login,))
            assert left > 360, left
            # The document's two preparations were just done; drop only the fixture's own extra one.
            with patch.object(admission, "psycopg"):
                return execute(action, *words)
        with psycopg.connect(self.dsn) as conn:
            login = roles(conn)[0]
        verifier, = self.sql("SELECT rolpassword FROM pg_authid WHERE rolname=%s", (login,))
        ident = sql.Identifier(login)
        use(self.proof)
        self.prepare("first round")
        for trial in range(1, 5):
            attempt = folder(state / "capture-1")
            if (interrupt_scan(run, attempt, self.dsn, login)
                    and only_one_record(self.dsn, attempt, "sv_wal_review.pg_get_wal_records_info")):
                break
            attempt.rename(state / f"unused-{trial}")
        else:
            raise AssertionError("no single-record interval in four real scans")
        self.sql(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(ident))
        self.sql("SELECT pg_terminate_backend(pid,5000) FROM pg_stat_activity WHERE usename=%s", (login,))

        def scan(label, code, word):
            self.paste(label, "review-scan", (), code, word, bare={
                "STATE/capture-N": attempt, "APPROVAL": self.approval, "KEY": state / "key"})
        self.type("source service", "export PGSERVICE=source", 0)
        # The source may not decide, even when everything else it needs is there.
        for statement in ("CREATE SCHEMA sv_wal_review", "REVOKE ALL ON SCHEMA sv_wal_review FROM PUBLIC",
                          "CREATE EXTENSION pg_walinspect WITH SCHEMA sv_wal_review"):
            self.sql(statement)
        self.paste("on the source, extension installed for this case", "NB-06", {"관리 DB의 PGSERVICE": "source"}, 0, "READY")
        scan("on the source with the extension", 1, "refused (DURING_SCAN_CHANGE)")
        assert not (attempt / "restart-only").exists()
        self.sql("DROP EXTENSION pg_walinspect")
        self.sql("DROP SCHEMA sv_wal_review")
        self.type("review service", "export PGSERVICE=review", 0)
        scan("on the review database", 0, "RESTART_FROM_BASELINE_ONLY")
        attempt.rename(state / "refused-1")
        # Restart as written: a new backup, a new restore, a new pin, a new login, the same preparation.
        self.proof = self.independent("PGSERVICE")
        use(self.proof)
        self.connect("GRANT", "TO")
        self.sql(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {} VALID UNTIL {}").format(
            ident, sql.Literal(verifier), sql.Literal(self.sql("SELECT (now()+interval '15 minutes')::text")[0])))
        self.prepare("second round")
        began = time.monotonic()
        original(state, home, initial, trust, run, capture, limit, review=review)
        note("ok   first record", f"captures={len(list(state.glob('capture-*')))} seconds={time.monotonic() - began:.0f}")

    def after(self):
        assert self.sql("SELECT count(*) FROM sv_transition.first_records") == (1,)

        def reconcile(label, code, word):
            self.paste(label, "reconcile", (), code, word, bare={
                "<승인파일>": self.approval, "<복원보고서>": self.proof["report"]})
        reconcile("with the review service left", 2, "INDETERMINATE")
        self.type("source service again", "export PGSERVICE=source", 0)
        reconcile("after the record", 0, "RECORDED_FULL_RESTORE_CLOSED")
        self.steady("the first record", "PGSERVICE")
        assert not self.term.closed


class Done(Exception):
    pass


def stage():
    import five_fleet_first_record as admission
    import five_fleet_initial as initial
    import install_transition_guards as guards

    request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    flow = Flow(request)
    original, attempts = admission.admit, admission.capture_attempts

    def install(conn, owner):
        flow.before(owner, "fixture_writer_" + request["runId"])

    def admit(request, path):
        original(request, path)
        flow.after()
        raise Done

    try:
        with (where(), patch.object(guards, "install", install), patch.object(admission, "admit", admit),
              patch.object(admission, "independent_restore", flow.prepared),
              patch.object(admission, "capture_attempts", lambda *a, **k: flow.capture(attempts, *a, **k))):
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
