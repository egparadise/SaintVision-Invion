"""Child-only instrumentation for disposable CLI commit boundary tests."""

import os
import sys
import time
from pathlib import Path
from datetime import datetime, timedelta


def install():
    import psycopg
    import pytest
    import node_transition_approval as paths
    import node_founding_approval as approval
    import node_writer_window as window
    from pg_fleet_founding import windows_lock_fixture
    from node_authority import verify_document_use

    base = Path(os.environ["INV_CRASH_FIXTURE"]).resolve(strict=True)
    assert (base / "state/admin.dsn").is_file()
    assert "INV_TEST_ADMIN_DSN" not in os.environ

    def local(path):
        assert path.resolve(strict=True).is_relative_to(base) and not path.is_symlink()
        return path

    containers = os.environ.get("INV_FOUNDING_CONTAINERS") == "1"
    if containers:
        assert os.environ.get("GITHUB_ACTIONS") == "true" and os.geteuid() == 0
    else:
        paths.TRUST = base / "trust"
        approval.secure = paths.secure = local
    # No live writer hosts. The kill gate and all PostgreSQL checks still run.
    if containers:
        pass
    elif os.environ.get("INV_RESTRICTED_TEST"):
        import json
        import node_issuance_authority as issuer

        issuer.public_key = issuer.linux_public_key
        import node_fixed_backup, node_overlap_authorization, node_requester_identity

        for module in (node_fixed_backup, node_overlap_authorization, node_requester_identity):
            module.secure = local
        window.inspect_stopped = lambda name: json.loads((base / "inspection.json").read_bytes())
        if (Path(__file__).resolve().parents[1] / "tools/node_writer_evidence.py").exists():
            import node_writer_evidence

            node_writer_evidence.inventory = lambda epoch: {"fixture": window.inspect_stopped("fixture")}
    else:
        window.load_window = lambda *args: {}
        window.check_window = lambda *args: None
    windows_lock_fixture(pytest.MonkeyPatch())
    if os.name == "nt":
        stat = Path.stat

        def mode(path, *args, **kw):
            info = stat(path, *args, **kw)
            if path.is_relative_to(base):
                return os.stat_result((info.st_mode & ~0o077, *info[1:]))
            return info

        Path.stat = mode
        Path.lstat = lambda path: mode(path, follow_symlinks=False)

    # Isolate the changing offline issuer receipt format. Keep the actual use ledger.
    def issued(doc, trust, at, people, conn):
        path = trust / "founding" / doc["operation"] / "plan.json"
        raw = (paths.secure(path) if containers else local(path)).read_bytes()
        plan = approval.parse(raw)
        assert doc["planDigest"] == approval.digest(raw)
        assert all(plan[k] == doc[k] for k in ("tenant", "epoch", "operation", "renewal"))
        if conn is not None:
            verify_document_use(conn, plan, raw, "leaf-issuance")

    if os.environ.get("INV_RESTRICTED_TEST"):
        check = approval.check_material

        def material(doc, trust, at, people, conn):
            if doc["predecessor"]:
                return check(doc, trust, at, people, conn)
            if doc["approvalMode"] == "single-operator":
                return issued(doc, trust, at, people, conn)

        approval.check_material = material
    else:
        approval.check_material = issued
    if os.environ.get("INV_EXPIRED"):

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return super().now(tz) + timedelta(minutes=60)

        approval.datetime = Later

    commit = psycopg.Connection.commit

    def block(conn, when):
        if os.environ.get("INV_STOP") == when:
            assert conn.info.host == "127.0.0.1" and conn.info.dbname.startswith("inv_test_")
            (base / "boundary").write_text(f"{when}:{os.getpid()}")
            time.sleep(60)
            os._exit(90)

    def observed(conn):
        block(conn, "before")
        result = commit(conn)
        block(conn, "after")
        return result

    psycopg.Connection.commit = observed
    def trace(frame, event, arg):
        if event == "exception" and frame.f_code.co_filename.endswith("node_fleet_founding.py"):
            tb = arg[2]
            while tb:
                print(Path(tb.tb_frame.f_code.co_filename).name, tb.tb_lineno, file=sys.stderr)
                tb = tb.tb_next
        return trace
    sys.settrace(trace)
    (base / "ready").touch()
