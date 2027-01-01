"""Read-only PG16 backup preflight. Product ba5b798e66c251ae914a6a46e2d4bd048a06425e. Run with python -I -B."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from types import ModuleType

PINS = {
    "check_definer_functions": "85c3acddc322416b3167f6900002fca302e1cd563f85bb035b5c97021bcc497c",
    "check_transition_definer_profile": "4fc2955e44513990987cae09a5f53c5fa7b9b1a6d0e685abe4b18a50cb81ca72",
    "install_transition_guards": "499737571b570007f4fea129b8978be6d1ab3e0291d9f6cd8e0ba22ace967d5f",
    "node_transition_approval": "c4f1f169b4402acebd5d222205abd0ff05fdcaf216fadc25af1fc48e3d425c59",
    "install_renewal_departures": "e241e9ad38c5303cb1645bec70bfdee5dcc7e0268868d152f60ad1ec17287dce",
    "node_transition_ledger": "14987ada9d99df600290b6d60de2683b4a76689a917904d01543be514fa60773",
    "node_restore_guard": "b3093232a25075d104861ffef4fd37f44aa80c2990fc450299a09e443c7a8d08",
    "node_first_record": "3673d6df363a85cc229f5c42fd68fee06d9e6c3ec38d57be55d8a2b792338326",
    "node_first_record_install": "4e22e7e123f80cf2a725c790200922fab9b2e0c8105c5c4f598a58be7ae35d72",
    "node_restore_rebind": "61c6871d2be20385b338af23b897c3377ee4ea175b9549d00a3b384fd785f4f7",
    "migration_graph": "40f813aa2522d3d635fd31346a5c1298b7b2e76a0193ebbca97d2203ae5b3113",
    "restore_roles": "08ceb271ad568ff8dc8b61fa31144925f46a3510deb87d58d8b4e425f5f5cbea",
    "pc3_restore": "98df4263beb460bf2597e2d503ef084a8e61539eab163d2e590a60a78ba7b115"
}
CHAIN = "a9adb1de76d2d24d2f48c5f385ae596b818feae9f09f62ad7319b20ca2c65919"


PROFILES = {
    "definer-policy.json": "026465250ec689ec6ce758848a7a09633a7fcfaf7f12f49e5de799627623ac9a",
    "definer-policy-transition.json": "c8e9c6e7724e40b34a1c3b45536b21562354f94a3938b48aa5807257e774d3c8"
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


def inspect(tool, db, mode, operator, system, approved_oid):
    revision = tool.REVISIONS[0 if mode == "0074" else 2]
    ledger = mode in ("extended", "migration-only")
    expected = {"0074": None, "0090": "no-ledger", "extended": "extended",
                "migration-only": "migration-only"}[mode]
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
        if owner != "postgres" or heads != [(revision,)] or transition != ledger:
            return 1, "profile", []
        if ledger and (not operator or db.execute(
                "SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton"
                ).fetchall() != [(operator,)]):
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
            roles = tool.role_plan(revision, oid, operator if ledger else None, names, expected=expected)
        except tool.UnknownRoles as exc:
            return 1, "objects", exc.names
        if expected:
            try:
                tool.check_renewal(db, operator, expected)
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


def check():
    if not sys.flags.isolated or not sys.dont_write_bytecode or len(sys.argv) != 2:
        raise RuntimeError
    if any(k.startswith("PG") for k in os.environ):
        raise RuntimeError
    tool = installed(Path(os.environ["RESTORE_TOOLS_DIR"]))
    system, approved_oid = identity(tool)
    settings = json.loads(protected(tool, Path(os.environ["CHECK_SETTINGS"])))
    if set(settings) != {"service", "expected", "operator", "services", "passwords"} or not all(
            isinstance(x, str) and x == x.strip() and chr(10) not in x and chr(13) not in x
            for x in settings.values()):
        raise RuntimeError
    if not settings["service"] or settings["service"] != settings["expected"]:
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
                                          system, approved_oid)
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
