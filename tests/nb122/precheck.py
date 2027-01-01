"""Read-only PG16 backup preflight. Product 46fb938f82652f138d554d4a84eec7aef15c4864. Run with python -I -B."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import UUID
import sys
from types import ModuleType

PINS = {
    "check_definer_functions": "469d55f039e40ce00631e41529befd22e0b16fb2383e70e2468cf8214ce2051a",
    "check_transition_definer_profile": "920226cf4cdd9e0649109f94ee46c22137e931511ddab2b850b4068f74599fe3",
    "install_transition_guards": "b72e75e49f98a10981ad4cb167bc093818a69d4bee88568bd80e868ea1e87c2d",
    "node_transition_approval": "c4f1f169b4402acebd5d222205abd0ff05fdcaf216fadc25af1fc48e3d425c59",
    "install_renewal_departures": "de40e91fc3e8b8d3e163834635dd4a9ae0f9af76a391f1f24645829fcf5b360a",
    "node_transition_ledger": "14987ada9d99df600290b6d60de2683b4a76689a917904d01543be514fa60773",
    "node_restore_guard": "b3093232a25075d104861ffef4fd37f44aa80c2990fc450299a09e443c7a8d08",
    "node_first_record": "3673d6df363a85cc229f5c42fd68fee06d9e6c3ec38d57be55d8a2b792338326",
    "node_first_record_install": "4e22e7e123f80cf2a725c790200922fab9b2e0c8105c5c4f598a58be7ae35d72",
    "node_restore_rebind": "3d55a07a995415ce15d37ed34bc380eeea086cd64cc015bab3d56b78fb39aac8",
    "migration_graph": "40f813aa2522d3d635fd31346a5c1298b7b2e76a0193ebbca97d2203ae5b3113",
    "restore_roles": "89bbd3fa649ba3f20a9a8bef0882074cc90dfe9293900354b2a6f9f155edcc78",
    "pc3_restore": "383ddb34c3bc658fe4808fc6d30b189e2c97652dae8bfc1cffc24c5d7538b92c"
}
CHAIN = "a259164de3756312bd8c29d2566b12c34e34c1b6f05bda7a25a154dab458d044"
PROFILES = {
    "definer-policy.json": "dd9f274d5dc2e24755a9610fec3984432c6637fd1f0892383659db9942cd2ba7",
    "definer-policy-transition.json": "c960cb6164842aa6303c4d8e4876e3c1d6be306fef2a96df7e9949cfdc0ff307",
    "transition-reader-baseline.json": "e9dc5cd4c89e43a32e43f23a77b6b4c5543831ed0ed74b9237fc08059cf6ad2f"
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError
    return path.read_bytes()


def installed(root):
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise RuntimeError
    tools = root / "tools"
    versions = root / "migrations" / "versions"
    if tools.resolve(strict=True) != tools or versions.resolve(strict=True) != versions:
        raise RuntimeError
    if any(sha(read(tools / name)) != pin for name, pin in PROFILES.items()):
        raise RuntimeError
    files = {name: tools / (name + ".py") for name in PINS}
    sources = {name: read(path) for name, path in files.items()}
    if {name: sha(data) for name, data in sources.items()} != PINS:
        raise RuntimeError
    chain = sorted((p.name, sha(read(p))) for p in versions.glob("*.py"))
    if sha(json.dumps(chain).encode()) != CHAIN:
        raise RuntimeError
    # Execute exactly the verified bytes in dependency order, never cached pyc.
    for name, source in sources.items():
        if name in sys.modules:
            raise RuntimeError
        module = ModuleType(name)
        module.__file__ = str(files[name])
        sys.modules[name] = module
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    return sys.modules["pc3_restore"]


def identity(tool):
    path = Path(os.environ["APPROVED_SOURCE_FILE"])
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise RuntimeError
    try:
        tool.private(path.parent)
        with tool.opened(path) as stream:
            data = stream.read(65)
    except tool.Refused:
        raise RuntimeError from None
    match = re.fullmatch(rb"([1-9][0-9]{0,19})\n([1-9][0-9]{0,9})\n?", data)
    if not match:
        raise RuntimeError
    return match[1].decode("ascii"), int(match[2])


def protected(tool, path):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise RuntimeError
    tool.private(path.parent)
    with tool.opened(path) as stream:
        return stream.read()


def inspect(tool, db, mode, operator, system, approved_oid, tenant, approval, version):
    revision = "0091_single_operator_approval"
    if mode != "extended" or not operator or str(UUID(tenant)) != tenant:
        raise RuntimeError
    if approval not in ("single-operator", "independent-two") or not re.fullmatch("0|[1-9][0-9]{0,18}", version):
        raise RuntimeError
    version = int(version)
    if not int(approval == "single-operator") <= version < 2**63:
        raise RuntimeError
    with db.transaction(force_rollback=True):
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL search_path=pg_catalog")
        db.execute("SET LOCAL statement_timeout='5s'")
        db.execute("SET LOCAL lock_timeout='1s'")
        if db.execute("SHOW transaction_read_only").fetchone() != ("on",):
            raise RuntimeError
        row = db.execute("""SELECT oid, pg_get_userbyid(datdba), to_regnamespace('sv_transition') IS NOT NULL
            FROM pg_database WHERE datname=current_database() AND current_user=session_user
            AND (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
            AND NOT pg_is_in_recovery()""").fetchone()
        if row is None or db.info.server_version // 10000 != 16:
            raise RuntimeError
        oid, owner, transition = row
        if oid != approved_oid or db.execute(
                "SELECT system_identifier::text FROM pg_control_system()").fetchone() != (system,):
            raise RuntimeError
        heads = db.execute("SELECT version_num FROM public.alembic_version").fetchall()
        if owner != "postgres" or heads != [(revision,)] or not transition:
            return 1, "profile", []
        if (db.execute(
                "SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton"
                ).fetchall() != [(operator,)]):
            return 1, "profile", []
        # A read-only snapshot cannot call the locking mode function. The real
        # departure and withdrawal tools lock and recheck the mode at use.
        controls = db.execute("""
            SELECT t.approval_mode,t.approval_mode_version,
                   (SELECT count(*) FROM inv.approval_mode_changes h WHERE h.tenant_id=t.tenant_id),
                   (SELECT h.mode FROM inv.approval_mode_changes h WHERE h.tenant_id=t.tenant_id
                     AND h.version=t.approval_mode_version)
            FROM inv.tenant_controls t WHERE t.tenant_id=%s""", (tenant,)).fetchall()
        if controls != [(approval, version, version, approval if version else None)]:
            return 1, "profile", []
        tool.database_properties(db)
        if tool.operational_settings(db)["systemIdentifier"] != system:
            raise RuntimeError
        if db.execute("""SELECT EXISTS (SELECT FROM pg_largeobject_metadata)
            OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
              WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
              AND c.relkind='f')""").fetchone()[0]:
            return 1, "objects", []
        names = [r[0] for r in db.execute("""SELECT DISTINCT r.rolname FROM pg_shdepend d
            JOIN pg_roles r ON r.oid=d.refobjid WHERE d.refclassid='pg_authid'::regclass
            AND d.dbid=%s AND r.rolname NOT IN ('postgres','pg_database_owner')""", (oid,))]
        try:
            roles = tool.role_plan(revision, oid, operator, names, expected="extended")
        except tool.UnknownRoles as exc:
            return 1, "objects", exc.names
        try:
            tool.check_renewal(db, operator, "extended", revision)
        except ValueError:
            return 1, "profile", []
        acl = tool.db_acl(db)
        tool.add_db_operator(roles, operator, acl)
        try:
            tool.acl_plan(acl, roles, operator)
        except tool.UnknownRoles:
            # The product stops at its first unknown entry. Ask the same
            # function about individual entries for the private inventory.
            unknown = set()
            for entry in acl:
                try:
                    tool.acl_plan([entry], roles, operator)
                except tool.UnknownRoles as exc:
                    unknown.update(exc.names)
            return 1, "database", sorted(unknown)
        return 0, "checked", []


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise RuntimeError
    return dict(pairs)


def check():
    if not sys.flags.isolated or not sys.dont_write_bytecode or len(sys.argv) != 2:
        raise RuntimeError
    if any(k.startswith("PG") for k in os.environ):
        raise RuntimeError
    tool = installed(Path(os.environ["RESTORE_TOOLS_DIR"]))
    system, approved_oid = identity(tool)
    settings = json.loads(protected(tool, Path(os.environ["CHECK_SETTINGS"])), object_pairs_hook=unique)
    if set(settings) != {"service", "expected", "operator", "services", "passwords", "tenant", "approvalMode", "approvalModeVersion"} or not all(
            isinstance(x, str) and x == x.strip() and chr(10) not in x and chr(13) not in x
            for x in settings.values()):
        raise RuntimeError
    if sys.argv[1] != "extended" or not settings["service"] or settings["service"] != settings["expected"]:
        raise RuntimeError
    for name in ("services", "passwords"):
        protected(tool, Path(settings[name]))
    os.environ.update(PGSERVICEFILE=settings["services"], PGPASSFILE=settings["passwords"],
                      PGSERVICE=settings["service"])
    folder = tool.private(Path(os.environ["CHECK_OUTPUT"]))
    if any(folder.iterdir()):
        raise RuntimeError
    with tool.psycopg.connect("", connect_timeout=5, options="-c default_transaction_read_only=on") as db:
        try:
            result, kind, names = inspect(tool, db, sys.argv[1], settings["operator"] or None,
                                          system, approved_oid, settings["tenant"], settings["approvalMode"],
                                          settings["approvalModeVersion"])
        except tool.Refused:
            result, kind, names = 1, "profile", []
    if names:
        with (folder / "details.json").open("x", encoding="utf8") as out:
            json.dump({"kind": kind, "names": names}, out, ensure_ascii=True)
            out.flush()
            os.fsync(out.fileno())
    return result, kind, len(names)


def main():
    os.umask(0o077)
    code, kind, count = 2, "unconfirmed", 0
    with open(os.devnull, "w") as sink, redirect_stderr(sink), redirect_stdout(sink):
        os.dup2(sink.fileno(), 2)
        try:
            code, kind, count = check()
        except BaseException:
            pass
    print(("MATCH", "MISMATCH", "UNKNOWN")[code], kind, count)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
