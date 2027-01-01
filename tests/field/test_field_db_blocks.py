"""Paste the remaining changeable database and file blocks against a disposable PostgreSQL 16."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

from terminal import Terminal, block, expect, last_json, note
from test_approvals import approval  # noqa: F401
from test_control_api import api  # noqa: F401
from test_node_catalogue_integration import current, inventory, observe
from test_operator_grants import uid
from test_server_container import business_login  # noqa: F401
from test_studio_browser import studio_business  # noqa: F401

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[2]
IMAGE = "postgres:16"


def terminal(hide, **env):
    return Terminal(ROOT, {k: str(v) for k, v in env.items()}, (conninfo_to_dict(hide)["password"],))


def site_terminal(dsn, private):
    t = terminal(dsn)
    t.helper("T0")
    text = block("T1", {"후보 저장소 폴더": ROOT, "최종 승인 SHA 40자": os.environ["FIELD_SHA"], "비공개 작업 폴더": private})
    code, out, _ = t.paste(text.replace("/opt/saintvision/venv/bin/python", sys.executable))
    assert code == 0 and "중단" not in out, out
    return t


@pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="function")
def test_nb07_installs_the_departure_extension(env, postgres, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import install_renewal_departures as extension
    import install_transition_guards as guards
    private = Path.home() / "field-private"
    private.mkdir(mode=0o700, exist_ok=True)
    weak, password = "field_" + uuid4().hex, secrets.token_hex(12)

    def ready():
        with psycopg.connect(postgres.owner) as c:
            try:
                extension.ready(c)
            except ValueError:
                return False
            return True
    with site_terminal(postgres.owner, private) as t:
        def paste(label, code, *words, dsn=postgres.owner, asked=1):
            return expect("NB-07 " + label, t.paste(block("NB-07"), dsn=dsn), code, *words, asked=asked)
        paste("before the transition guards", 1, "sv_transition.installation_authority")
        with psycopg.connect(postgres.owner, autocommit=True) as c:
            operator = "renewal_" + uuid4().hex
            c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(operator)))
            c.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(c.info.dbname), sql.Identifier(operator)))
            c.execute(sql.SQL("GRANT USAGE ON SCHEMA inv TO {}").format(sql.Identifier(operator)))
            guards.install(c, operator)
            # The site case for this block: 0090 exists, its additional SQL does not.
            extension.install(c, remove=True)
            c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(weak), sql.Literal(password)))
        assert not ready()
        paste("with a blank answer", 2, "DSN이 비었습니다", dsn="")
        paste("with an ordinary login", 1, "installation DBA required",
              dsn=make_conninfo(postgres.owner, user=weak, password=password))
        assert not ready()
        paste("", 0)
        assert ready()
        paste("again", 0)
        assert ready()


def test_remaining_project_authority(studio_business):
    from importlib import import_module
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine
    a = studio_business
    revision, alice = import_module("migrations.versions.0089_project_authority"), uid(a, "alice")
    engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(a.e.owner))
    with engine.begin() as c, Operations.context(MigrationContext.configure(c)):
        revision.downgrade()
        c.exec_driver_sql("DELETE FROM public.project_members WHERE user_id=%s", (alice,))
        revision.upgrade()
    engine.dispose()
    plan = json.loads(subprocess.run(
        [sys.executable, "tools/provision_project_role.py", "--tenant", str(a.e.tenant), "--cleanup", "--check"],
        cwd=ROOT, env=dict(os.environ, INV_PROVISION_DSN=a.e.owner), capture_output=True, check=True).stdout)
    assert alice in [c["userId"] for c in plan["changes"]]
    with terminal(a.e.owner, INV_PROVISION_DSN=a.e.owner) as t:
        def paste(label, code, *words, confirm=plan["confirm"]):
            return expect("role cleanup " + label, t.paste(block("role-cleanup", {
                "조직UUID": a.e.tenant, "확인값": confirm, "사유": "field block check"})), code, *words, asked=0)
        paste("with another confirmation", 2, "CHECK_AGAIN", confirm="0" * 24)
        paste("with the blank left empty", 1, "확인값 미지정", confirm="")
        out = paste("", 0, '"applied": true')
        assert last_json(out)["changes"] == []


def test_reviewed_node_link(env):
    n = inventory(env)
    with psycopg.connect(env.owner) as c:
        c.execute("""INSERT INTO public.nodes(tenant_id,node_id,hostname,os_type,os_version,agent_version,status)
                  VALUES(%s,%s,'legacy','linux','old','old','active')""", (env.tenant, n.node_id))
    observe(env, n)
    review = json.loads(subprocess.run(
        [sys.executable, "tools/link_business_node.py", "--tenant", str(env.tenant), "--node", n.node_id],
        cwd=ROOT, env=dict(os.environ, INV_NODE_OPERATOR_DSN=env.owner), capture_output=True, check=True).stdout)
    assert review["reason"] == "ready" and not review["linked"], review["reason"]
    with terminal(env.owner, INV_NODE_OPERATOR_DSN=env.owner) as t:
        def paste(label, code, *words, confirm=review["confirmation"]):
            return expect("node link " + label, t.paste(block("link-node", {
                "조직UUID": env.tenant, "노드ID": n.node_id, "confirmation해시": confirm})), code, *words, asked=0)
        paste("with another confirmation", 1, "Inventory review refused", confirm="0" * 64)
        assert not current(env, n)["linked"]
        out = paste("", 0, '"linked": true')
        assert out.splitlines()[-1] == "[]" and current(env, n)["linked"]


def test_upload_limits(env):
    command = [sys.executable, "tools/provision_upload_limits.py", "--tenant", str(env.tenant),
               "--max-bytes", "1073741824", "--max-active", "2", "--check"]
    plan = json.loads(subprocess.run(command, cwd=ROOT, env=dict(os.environ, INV_PROVISION_DSN=env.owner),
                                     capture_output=True, check=True).stdout)
    assert not plan["blocked"]

    def limits():
        with psycopg.connect(env.owner) as c:
            return c.execute("SELECT max_bytes,max_active FROM inv.user_upload_limits WHERE tenant_id=%s",
                             (env.tenant,)).fetchone()
    with terminal(env.owner, INV_PROVISION_DSN=env.owner) as t:
        def paste(label, code, *words, confirm=plan["confirm"]):
            return expect("upload limits " + label, t.paste(block("upload-limits", {
                "조직UUID": env.tenant, "확인값": confirm, "사유": "field block check"})), code, *words, asked=0)
        before = limits()
        paste("with another confirmation", 2, "CHECK_AGAIN", confirm="0" * 24)
        assert limits() == before
        paste("", 0, '"applied": true')
        assert limits() == (1073741824, 2)
        paste("again", 0, '"applied": false')


def test_inspection_connection_file():
    target = Path("/etc/saintvision/upload/inspection.dsn")
    assert target.parent.is_dir() and not target.exists()
    value = "postgresql+psycopg://field:" + "s" * 20 + "@127.0.0.1:1/field"

    def paste(label, code, *words, dsn=value):
        with Terminal(ROOT, {"INV_MIGRATION_DSN": dsn} if dsn else {}, ("s" * 20,)) as t:
            return expect("inspection file " + label, t.paste(block("inspection-dsn")), code, *words, asked=0)
    try:
        paste("without the connection", 1, "DB 이전용 접속 미설정", dsn=None)
        paste("with another scheme", 2, "접속 형식 불일치", dsn="host=x password=" + "s" * 20)
        other = target.with_name("other")
        target.symlink_to(other)
        paste("over a link", 1)
        assert not other.exists()
        target.unlink()
        paste("", 0, "검사 접속 파일 준비 완료")
        assert target.read_text() == value.replace("+psycopg", "") + "\n" and target.stat().st_mode & 0o777 == 0o600
        paste("over an existing file", 1, dsn=value.replace("field@", "x@"))
        assert target.read_text() == value.replace("+psycopg", "") + "\n"
    finally:
        target.unlink(missing_ok=True)


@pytest.fixture(scope="module")
def servers(tmp_path_factory):
    """Two own PostgreSQL 16 servers, the first with a working archive and a short natural switch."""
    names, rows = [], []
    private = tmp_path_factory.mktemp("services")
    private.chmod(0o700)
    try:
        for index in range(2):
            name, password = "field-pg-" + uuid4().hex[:10], secrets.token_hex(12)
            names.append(name)
            subprocess.run(["docker", "run", "-d", "--name", name, "-e", "POSTGRES_PASSWORD", "-p",
                            "127.0.0.1::5432", IMAGE, "-c", "archive_mode=on", "-c", "archive_timeout=6",
                            "-c", "archive_command=test ! -e /tmp/stop-archive && cp %p /tmp/%f"],
                           env=dict(os.environ, POSTGRES_PASSWORD=password), check=True, capture_output=True)
            port = subprocess.check_output(["docker", "port", name, "5432/tcp"], text=True).strip().rsplit(":", 1)[1]
            dsn = make_conninfo(host="127.0.0.1", port=port, user="postgres", password=password, dbname="postgres")
            for _ in range(80):
                try:
                    psycopg.connect(dsn, connect_timeout=2).close()
                    break
                except psycopg.OperationalError:
                    time.sleep(0.5)
            rows.append((name, dsn, password))
        with psycopg.connect(rows[0][1], autocommit=True) as c:
            c.execute("CREATE DATABASE review")
        text = ""
        for service, (_, dsn, password), db in (("source", rows[0], "postgres"), ("review", rows[0], "review"),
                                                ("elsewhere", rows[1], "postgres")):
            text += (f"[{service}]\nhost=127.0.0.1\nport={conninfo_to_dict(dsn)['port']}\nuser=postgres\n"
                     f"password={password}\ndbname={db}\n")
        file = private / "services"
        file.write_text(text)
        file.chmod(0o600)
        yield rows, file
    finally:
        for name in names:
            subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


def test_check_before_the_window(servers):
    rows, file = servers

    def paste(label, code, *words, source="source", review="review"):
        t = Terminal(ROOT, {"PGSERVICEFILE": str(file), "SOURCE_SERVICE": source, "REVIEW_SERVICE": review},
                     (rows[0][2], rows[1][2]))
        with t:
            out = expect("window check " + label, t.paste(block("window-check")), code, *words, asked=0)
            # The operator's shell stays open, and keeps its own error handling.
            assert not t.closed
            assert t.paste("false")[0] == 1 and not t.closed and t.paste('echo "${NOT_SET}"')[0] == 0
            assert ("확인 끝" in out) is (code == 0)
            return out.splitlines()
    assert paste("extension absent", 0)[-2:] == ["ABSENT", "확인 끝"]
    paste("same database twice", 1, "같은 DB입니다", review="source")
    paste("another server", 1, "같은 PG16 주 서버가 아닙니다", review="elsewhere")
    paste("unknown service", None, review="nowhere")
    paste("no service name", None, "관리 DB의 서비스 이름 미지정", review="")
    with psycopg.connect(rows[0][1], dbname="review", autocommit=True) as c:
        c.execute("CREATE EXTENSION pg_walinspect")
        version, = c.execute("SELECT extversion FROM pg_extension WHERE extname='pg_walinspect'").fetchone()
    assert paste("extension installed", 0)[-2:] == [version, "확인 끝"]


def test_wal_position_and_archive(servers):
    (name, dsn, password), file = servers[0][0], servers[1]
    with Terminal(ROOT, {"PGSERVICEFILE": str(file)}, (password,)) as t, psycopg.connect(dsn, autocommit=True) as c:
        def paste(label):
            code, out, _ = t._run(block("wal-position"), 20)
            lines = [line for line in out.splitlines() if "|" in line or len(line) == 24]
            assert code is None and len(lines) == 2, out
            done, failed, last = lines[1].split("|")
            return lines[0], int(done), int(failed), last

        def until(want, label):
            seen = []
            for _ in range(60):
                row = paste(label)
                if row not in seen:
                    seen.append(row)
                if want(row):
                    note("ok   wal-position", label, seen)
                    return row
                time.sleep(1)
            note("FAIL wal-position", label, seen)
            note(c.execute("""SELECT now(),pg_postmaster_start_time(),pg_current_wal_insert_lsn(),
                current_setting('archive_timeout'),current_setting('archive_mode'),
                (SELECT to_jsonb(a) FROM pg_stat_archiver a),
                (SELECT jsonb_agg(jsonb_build_object('t',backend_type,'w',wait_event)) FROM pg_stat_activity)""")
                 .fetchone())
            note(subprocess.run(["docker", "logs", "--tail", "25", name], capture_output=True, text=True).stderr)
            raise AssertionError(label)
        t._run("psql -X -At service=source", 20)
        c.execute("CREATE TABLE field_wal AS SELECT generate_series(1,1000) AS n")
        # The written order: a CHECKPOINT first, then these two queries until the natural switch.
        c.execute("CHECKPOINT")
        first = paste("first")
        assert len(first[0]) == 24
        row = until(lambda r: r[0] > first[0] and r[3] >= first[0], "after the natural switch")
        assert row[1] > first[1] and row[2] == first[2]
        subprocess.run(["docker", "exec", name, "touch", "/tmp/stop-archive"], check=True)
        c.execute("INSERT INTO field_wal SELECT generate_series(1,1000)")
        stopped = until(lambda r: r[2] > row[2], "archive refused")
        assert stopped[0] > stopped[3]
