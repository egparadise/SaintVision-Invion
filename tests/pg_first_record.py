"""PostgreSQL-only assertions on the inspection login's three privilege states."""
import os
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from db_integrity import suspended_triggers
import psycopg
from psycopg import sql

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from node_first_record import roles
from node_first_record_install import install
from pg_restore_guard import database


def grants(conn, role):
    return conn.execute("""
        SELECT n.nspname,c.relname,has_table_privilege(%s,c.oid,'SELECT'),
               has_any_column_privilege(%s,c.oid,'INSERT'),
               has_any_column_privilege(%s,c.oid,'UPDATE'),has_table_privilege(%s,c.oid,'DELETE')
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind='r' ORDER BY c.oid
    """,(role,)*4).fetchall()


def test_target_install_preserves_existing_roles_and_limits_first_writer():
    with database() as cluster:
        reader=cluster.role
        application="fixture_app_"+uuid4().hex
        names=()
        try:
            with cluster.writer() as setup:
                setup.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(application)))
                setup.execute("CREATE SCHEMA sv_transition")
                setup.execute(sql.SQL("GRANT SELECT ON public.work TO {}").format(sql.Identifier(application)))
                original=[grants(setup,role) for role in (reader,application)]
                names=roles(setup)
                with setup.transaction():
                    install(setup,"postgres")
                assert [grants(setup,role) for role in (reader,application)]==original
                login,read,first=names
                assert setup.execute("SELECT rolcanlogin,rolsuper,rolinherit,rolbypassrls,rolcreaterole,"
                                     "rolcreatedb,rolreplication,rolconnlimit FROM pg_roles WHERE rolname=%s",
                                     (login,)).fetchone()==(False,False,False,False,False,False,False,1)
                assert not any(any(row[2:]) for row in grants(setup,login))
                assert setup.execute("SELECT count(*) FROM pg_auth_members WHERE member=%s::regrole "
                                     "AND set_option AND NOT inherit_option AND NOT admin_option",
                                     (login,)).fetchone()==(2,)
                setup.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(first)))
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with suspended_triggers(setup, "public.approval", "ALL"):
                        pass
                for cmd in ("SELECT * FROM public.approval","DELETE FROM public.approval",
                            "UPDATE public.approval SET payload=NULL","DELETE FROM sv_transition.first_records",
                            "CREATE FUNCTION sv_transition.extra() RETURNS int LANGUAGE SQL AS 'SELECT 1'"):
                    try:
                        setup.execute(cmd)
                    except psycopg.errors.InsufficientPrivilege:
                        pass
                    else:
                        raise AssertionError("first-record role received additional privileges")
                setup.execute("RESET ROLE")
        finally:
            # Drop only roles created for this disposable database, after releasing their grants.
            with cluster.writer() as cleanup:
                for name in (*names,application):
                    if cleanup.execute("SELECT FROM pg_roles WHERE rolname=%s",(name,)).fetchone() is not None:
                        cleanup.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
                        cleanup.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))



def test_wal_diagnostics_public_classes_only(tmp_path, monkeypatch):
    from first_record_wal_diagnostics import WAL_LINE, monitor, summarize

    path = tmp_path / "public"
    monkeypatch.setenv("TRANSITION_ADMISSION_LOG", str(path))
    with database() as cluster, cluster.writer() as writer:
        with monitor(cluster.dsn) as activity:
            start = writer.execute("SELECT pg_current_wal_insert_lsn()").fetchone()[0]
            writer.execute("CREATE TABLE public.private_wal_fixture (id int PRIMARY KEY)")
            writer.execute("INSERT INTO public.private_wal_fixture VALUES (1)")
            writer.execute("CHECKPOINT")
            end = writer.execute("SELECT pg_current_wal_insert_lsn()").fetchone()[0]
        summarize(cluster.dsn, "baseline", f"wal-window {start} {end}".encode(), activity)
        lines = path.read_text().splitlines()
        assert lines and all(WAL_LINE.fullmatch(line) for line in lines)
        assert all("checkpoint=seen" in line and "evidence=records" in line for line in lines)
        assert any(" Heap INSERT " in line and "relation=business " in line for line in lines)
        assert any("relation=system " in line for line in lines)
        assert any("relation=index " in line for line in lines)
        assert any(" CHECKPOINT_ONLINE " in line for line in lines)
        assert not WAL_LINE.fullmatch(lines[0] + " " + cluster.db)
        assert not WAL_LINE.fullmatch(lines[0].replace("relation=", "relation=private_wal_fixture"))
        summarize(cluster.dsn, "seal", b"not a window")
        assert path.read_text().splitlines()[-1].endswith("evidence=no-window")


def test_first_record_reconcile_cli(tmp_path, monkeypatch, capsys):
    import hashlib
    import json
    import node_first_record_command as command
    from psycopg.conninfo import conninfo_to_dict

    operation = str(uuid4())
    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({"operation": operation}), encoding="ascii")
    digest = hashlib.sha256(approval.read_bytes()).hexdigest()
    report = tmp_path / "verified.json"
    pins = tmp_path / "restore-verifications"
    pins.mkdir()
    monkeypatch.setattr(command, "TRUST", tmp_path)
    # The disposable test tree is not the root-owned Linux operator directory.
    monkeypatch.setattr(command, "private", lambda path: path)
    monkeypatch.setattr(sys, "argv", ["first", "reconcile", "--approval", str(approval),
                                      "--restore-report", str(report)])

    def check(status, result="INDETERMINATE"):
        assert command.main() == status
        out = capsys.readouterr()
        assert (out.out, out.err) == (result + "\n", "")

    with database() as cluster:
        names = ()
        settings = conninfo_to_dict(cluster.dsn)
        for key in ("host", "port", "dbname"):
            if key in settings:
                monkeypatch.setenv("PG" + key.upper().replace("DBNAME", "DATABASE"), settings[key])
        monkeypatch.setenv("PGUSER", cluster.role)
        # Use the fixture's provisioned reader without exposing its connection settings.
        cluster.reader.close()
        cluster.gate(True)
        try:
            with psycopg.connect(cluster.dsn, autocommit=True) as admin:
                admin.execute("CREATE SCHEMA sv_transition")
                names = roles(admin)
                with admin.transaction():
                    install(admin, cluster.role)
                password = uuid4().hex
                admin.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(cluster.role), sql.Literal(password)))
                monkeypatch.setenv("PGPASSWORD", password)
                oid, system = admin.execute("SELECT oid,(pg_control_system()).system_identifier::text "
                                            "FROM pg_database WHERE datname=current_database()").fetchone()

            def pin(db_oid):
                report.write_text(json.dumps(dict(purpose="pc3-independent-restore/v1", operation=operation,
                    approvalSHA256=digest, backupSHA256="a"*64, restoreResult="verified",
                    databaseOid=db_oid, systemIdentifier=system)), encoding="ascii")
                (pins / (operation + ".sha256")).write_text(hashlib.sha256(report.read_bytes()).hexdigest())

            pin(oid + 1)
            check(2)
            pin(oid)
            with psycopg.connect(cluster.dsn, autocommit=True) as admin:
                admin.execute(sql.SQL("ALTER ROLE {} LOGIN").format(sql.Identifier(names[0])))
            check(2)
            with psycopg.connect(cluster.dsn, autocommit=True) as admin:
                admin.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(names[0])))
            check(10, "ABSENT_REQUIRES_NEW_ATTEMPT")
            statement = """INSERT INTO sv_transition.first_records
                (operation,scope,authority,batch,generation,archive,inventory,expires,contract)
                VALUES (%s,'fixture',%s,repeat('a',64),1,repeat('b',64),repeat('c',64),now(),repeat('d',64))"""
            with psycopg.connect(cluster.dsn, autocommit=True) as writer:
                check(2)
                writer.execute("BEGIN")
                writer.execute(statement, (operation, digest))
                check(2)
                assert cluster.admin.execute("SELECT pg_terminate_backend(%s,5000)",
                                             (writer.info.backend_pid,)).fetchone() == (True,)
                with pytest.raises(psycopg.OperationalError):
                    writer.execute("COMMIT")
            check(10, "ABSENT_REQUIRES_NEW_ATTEMPT")
            reader = sql.Identifier(cluster.role)
            with psycopg.connect(cluster.dsn, autocommit=True) as admin:
                admin.execute(sql.SQL("REVOKE SELECT ON sv_transition.first_records FROM {}").format(reader))
            check(2)
            with psycopg.connect(cluster.dsn, autocommit=True) as admin:
                admin.execute(sql.SQL("GRANT SELECT ON sv_transition.first_records TO {}").format(reader))
                admin.execute(statement, (operation, digest))
            check(0, "RECORDED_FULL_RESTORE_CLOSED")
            approval.write_text(json.dumps({"operation": operation, "revision": 2}), encoding="ascii")
            check(2)
            approval.write_text(json.dumps({"operation": operation}), encoding="ascii")
            with psycopg.connect(cluster.dsn, autocommit=True) as admin:
                admin.execute("ALTER TABLE sv_transition.first_records ENABLE ROW LEVEL SECURITY")
            check(2)
        finally:
            with cluster.writer() as cleanup:
                for name in names:
                    cleanup.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
                    cleanup.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


@pytest.mark.parametrize("phase", ["baseline", "insert"])
def test_scan_restart_requires_one_exact_standby_record(tmp_path, monkeypatch, phase):
    import hashlib
    import node_first_record_command as command
    import node_restore_guard as guard

    with database() as cluster, psycopg.connect(cluster.dsn, dbname="template1") as inspector:
        inspector.execute("CREATE EXTENSION IF NOT EXISTS pg_walinspect")
        db = list(cluster.admin.execute("""
            SELECT oid, (pg_control_system()).system_identifier::text,
                   (pg_control_checkpoint()).timeline_id, extract(epoch FROM pg_postmaster_start_time())::text
            FROM pg_database WHERE datname=%s
        """, (cluster.db,)).fetchone())
        # Use the insert fence immediately, without a prior flush or checkpoint.
        # A competing record must still be refused, never trimmed to fit.
        start = cluster.admin.execute("SELECT pg_current_wal_insert_lsn()").fetchone()[0]
        cluster.admin.execute("SELECT pg_log_standby_snapshot()")
        inserted = cluster.admin.execute("SELECT pg_current_wal_insert_lsn()").fetchone()[0]
        reviewed = command.single_standby_record(inspector, (db, start, inserted))
        cluster.admin.execute("CHECKPOINT")
        end = cluster.admin.execute("SELECT pg_current_wal_flush_lsn()").fetchone()[0]
        inspector.execute("SET LOCAL search_path = pg_catalog, public")
        records = inspector.execute("""
            SELECT start_lsn,end_lsn,resource_manager,record_type FROM pg_get_wal_records_info(%s,%s)
        """, (start, inserted)).fetchall()
        assert records and reviewed == (records == [(start, inserted, "Standby", "RUNNING_XACTS")])
        row = inspector.execute("""
            SELECT start_lsn,end_lsn FROM pg_get_wal_records_info(%s,%s)
            WHERE resource_manager='Standby' AND record_type='RUNNING_XACTS' LIMIT 1
        """, (start, end)).fetchone()
        assert row
        first, last = row
        window = (db, first, last)
        assert command.single_standby_record(inspector, window)
        assert not command.single_standby_record(inspector, (db, first, end))
        assert not command.single_standby_record(inspector, (db, last, end))
        assert not command.single_standby_record(inspector, (db, last, last))
        assert not command.single_standby_record(inspector, (db[:3]+["other"], first, last))
        # Test private artifacts without assuming the invoking OS user is root.
        monkeypatch.setattr(command, "secure", lambda path: path)
        monkeypatch.setattr(command, "private", lambda path: path)
        if os.name != "posix":
            from types import SimpleNamespace
            monkeypatch.setattr(command, "stat", SimpleNamespace(S_IMODE=lambda _: 0o700))
            monkeypatch.setattr(command.os, "O_NOFOLLOW", 0, raising=False)
        directory = tmp_path / "capture-1"
        directory.mkdir(mode=0o700)
        attempts = tmp_path / "attempts"
        attempts.mkdir(mode=0o700)
        approval = b"checked"
        from types import SimpleNamespace
        keyfile = tmp_path / "key"
        keyfile.write_bytes(cluster.key)
        args = SimpleNamespace(action=phase, guard_key=keyfile, capture_dir=directory, attempts=attempts)
        monkeypatch.setattr(command, "verify_prerequisite", lambda _: {
            "approvalSHA256": hashlib.sha256(approval).hexdigest()})

        # Replay just the two measured LSN boundaries around a real table scan.
        def sample(_args, proof, key):
            fences = iter([(db, first, True), (db, last, True)])
            with cluster.reader.transaction():
                guard._sample_tables(cluster.reader, cluster.inventory, 1, key,
                                     lambda _: next(fences), first_record=True)
        def handoff(_args, proof, key):
            from contextlib import contextmanager
            import node_first_record as record

            with cluster.reader.transaction():
                state = guard._sample_tables(cluster.reader, cluster.inventory, 1, key,
                                             lambda _: (db, first, True), first_record=True)
                @contextmanager
                def measured(*args, **kwargs):
                    yield state, ("login",)
                monkeypatch.setattr(record, "measured", measured)
                monkeypatch.setattr(record, "read_approval", lambda *a, **kw: {})
                monkeypatch.setattr(record, "in_window", lambda *a: (target[0], last, True))
                with keyfile.open("rb") as archive:
                    sealed = guard.envelope(key, b"first-record-sealed",
                                            dict(state=state, backup=guard.backup_hash(archive)))
                    record.insert(cluster.reader, cluster.inventory, 1, key, sealed, archive,
                                  approval, b"", confirmation=record.CONFIRM, trust=None,
                                  verify_backups=lambda *a: "a"*64, attempts=attempts)

        if phase == "insert":
            target = [db[:3] + ["other"]]
            monkeypatch.setattr(command, "_run", handoff)
            with pytest.raises(guard.Refused, match="HANDOFF_CHANGED"):
                command.run(args)
            assert not any(directory.iterdir())
            target[0] = db
            original = guard.recheck_sequences
            with monkeypatch.context() as patch:
                checks = []
                def check(conn, state, key):
                    original(conn, state, key)
                    if checks:
                        raise guard.Refused("SEQUENCE_CHANGED")
                    checks.append(True)

                patch.setattr(guard, "recheck_sequences", check)
                with pytest.raises(guard.Refused, match="SEQUENCE_CHANGED"):
                    command.run(args)
            assert not any(directory.iterdir()) and not any(attempts.iterdir())
        else:
            monkeypatch.setattr(command, "_run", sample)
        code = "HANDOFF_CHANGED" if phase == "insert" else "DURING_SCAN_CHANGE"
        with pytest.raises(guard.Refused, match=code):
            command.run(args)
        assert not any(attempts.iterdir())
        assert cluster.reader.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        with pytest.raises(guard.Refused):
            command.review_scan(inspector, directory, cluster.key, b"changed")
        with pytest.raises(guard.Refused):
            command.review_scan(inspector, directory, b"x"*32, approval)
        marker = attempts / "attempt"
        marker.touch()
        with pytest.raises(guard.Refused):
            command.review_scan(inspector, directory, cluster.key, approval)
        marker.unlink()
        command.review_scan(inspector, directory, cluster.key, approval)
        with pytest.raises(FileExistsError):
            command.review_scan(inspector, directory, cluster.key, approval)
        with pytest.raises(guard.Refused):
            command.capture_slot(tmp_path / "capture-3")
        inspector.rollback()
