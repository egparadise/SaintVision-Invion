"""Throwaway Linux check of block NB-122: the block as written, run by its own account, against a disposable PG16."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("", "tests", "tools", "src", "services/control-plane/src")]
from install_transition_guards import install  # noqa: E402
from node_first_record_install import sync_reader_access  # noqa: E402
from pg_full_schema import upgrade  # noqa: E402
from single_operator_db import change_mode, enable_single  # noqa: E402

USER, HOME = "nb122", Path("/home/nb122")
DSN = os.environ["NB122_DSN"]
CHECK, TOOLS, PRIVATE = HOME / "check/precheck.py", HOME / "tools-checkout", HOME / "private"
SETTINGS, APPROVED = PRIVATE / "settings.json", PRIVATE / "approved"
SERVICES, PASSWORDS = PRIVATE / "services", PRIVATE / "passwords"
here = Path(__file__).parent
done = []


def user(*cmd, stdin="", ok=True):
    """As the administrator's own account, with nothing inherited."""
    found = subprocess.run(["sudo", "-u", USER, "env", "-i", f"HOME={HOME}", "PATH=/usr/bin:/bin", "LANG=C.UTF-8", *map(str, cmd)],
                           input=stdin, text=True, encoding="utf-8", capture_output=True, cwd="/", timeout=120)
    if ok and found.returncode:
        raise SystemExit(f"setup failed: {cmd[0]} {found.stderr[-400:]}")
    return found


def put(path, text, mode="0600"):
    user("sh", "-c", f"umask 077; cat >{shlex.quote(str(path))} && chmod {mode} {shlex.quote(str(path))}", stdin=text)


def block(name, expected, code, *, before="", export="", python=HOME / "venv/bin/python", settings=SETTINGS, mode="0700", keep=""):
    output = HOME / "private" / ("out-" + uuid4().hex)
    user("mkdir", "-m", mode, output)
    if keep:
        put(output / keep, "x")
    text = (here / "block.sh").read_text("utf-8")
    for key, value in {"CHECK": CHECK, "RESTORE_PYTHON": python, "PYTHON_TARGET": "/usr/bin/python3.12", "RESTORE_TOOLS_DIR": TOOLS,
                       "CHECK_SETTINGS": settings, "APPROVED_SOURCE_FILE": APPROVED, "CHECK_OUTPUT": output}.items():
        text, count = re.subn(rf"(?m)^{key}='<[^'\n]+>'$", f"{key}='{value}'", text)
        assert count == 1, key
    if before:
        user("sh", "-c", before)
    found = user("bash", "--noprofile", "--norc", stdin=(here / "terminal.sh").read_text("utf-8") + export + "\n" + text, ok=False)
    lines = found.stdout.splitlines()
    if expected != "GATE" and lines[:1] == ["UNKNOWN unconfirmed 0"]:
        # The gate hides its reason on purpose. Show once which of its steps said no; the paths are this runner's own.
        traced = text.replace("if ! (\n", "set -x\nif ! (\n").replace(") >/dev/null 2>&1; then", ") >/dev/null; then")
        seen = user("bash", "--noprofile", "--norc", stdin=(here / "terminal.sh").read_text("utf-8") + traced, ok=False)
        print("gate trace", name, "umask", user("sh", "-c", "umask").stdout.strip(), "\n".join(["", *seen.stderr.splitlines()[-25:]]), flush=True)
    want = ([] if expected == "GATE" else ["NB-122 extended"]) + ["UNKNOWN unconfirmed 0" if expected == "GATE" else expected, f"종료 코드 {code}"]
    good = lines == want and found.returncode == code
    done.append(good)
    print("PASS" if good else "FAIL", "|", name, "|", " / ".join(lines) if good else (lines, found.returncode, found.stderr[-300:]), flush=True)


def settings(operator, tenant, mode, version, path=SETTINGS):
    import json
    put(path, json.dumps({"service": "fixture", "expected": "fixture", "operator": operator, "services": str(SERVICES),
                          "passwords": str(PASSWORDS), "tenant": tenant, "approvalMode": mode, "approvalModeVersion": version}))


def main():
    subprocess.run(["sudo", "useradd", "-m", "-K", "HOME_MODE=0700", "-s", "/bin/bash", USER], check=True)
    user("mkdir", "-m", "0700", HOME / "check", PRIVATE, TOOLS)
    put(CHECK, (here / "precheck.py").read_text("utf-8"))
    archive = subprocess.Popen(["git", "-C", str(ROOT), "archive", "HEAD"], stdout=subprocess.PIPE)
    subprocess.run(["sudo", "-u", USER, "tar", "-x", "-C", str(TOOLS)], stdin=archive.stdout, check=True)
    assert archive.wait() == 0
    user("sh", "-c", f"umask 022; /usr/bin/python3.12 -m venv {HOME}/venv")
    print("venv mode after creation", user("stat", "-c", "%a", HOME / "venv", HOME / "venv/bin").stdout.split(), flush=True)
    wheels = subprocess.run(["sudo", "-u", USER, "-H", str(HOME / "venv/bin/pip"), "install", "-q", str(TOOLS), str(TOOLS / "services/control-plane")],
                            cwd="/", capture_output=True, text=True)
    assert not wheels.returncode, wheels.stderr[-800:]
    print("venv mode after packages", user("stat", "-c", "%a", HOME / "venv", HOME / "venv/bin").stdout.split(), flush=True)
    user("chmod", "-R", "go-w", HOME / "venv")
    # The package build leaves files behind; take the checkout again so that it is the clean one the guide asks for.
    user("rm", "-rf", TOOLS)
    user("mkdir", "-m", "0700", TOOLS)
    archive = subprocess.Popen(["git", "-C", str(ROOT), "archive", "HEAD"], stdout=subprocess.PIPE)
    subprocess.run(["sudo", "-u", USER, "tar", "-x", "-C", str(TOOLS)], stdin=archive.stdout, check=True)
    assert archive.wait() == 0

    admin, tenant = "op_" + uuid4().hex[:12], str(uuid4())
    with psycopg.connect(DSN, autocommit=True) as db:
        detail = db.info
        put(SERVICES, f"[fixture]\nhost={detail.host}\nport={detail.port}\nuser={detail.user}\ndbname={detail.dbname}\n")
        put(PASSWORDS, f"{detail.host}:{detail.port}:{detail.dbname}:{detail.user}:{detail.password}\n")
        system, oid = db.execute("""SELECT system_identifier::text,oid FROM pg_control_system(),pg_database
            WHERE datname=current_database()""").fetchone()
        put(APPROVED, f"{system}\n{oid}\n")
        settings(admin, tenant, "independent-two", "0")
        refused = ("MISMATCH profile 0", 1)
        upgrade(DSN, "0090_renewal_survivors")
        block("0090 database", *refused)
        upgrade(DSN, "0091_single_operator_approval")
        block("0091 before its installers", *refused)
        db.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(admin)))
        db.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(sql.Identifier(detail.dbname), sql.Identifier(admin)))
        install(db, admin)
        sync_reader_access(db, admin)
        db.execute("INSERT INTO inv.tenants VALUES (%s,'synthetic')", (tenant,))
        match = ("MATCH checked 0", 0)
        unknown = ("UNKNOWN unconfirmed 0", 2)
        block("0091 installed, two people", *match)

        # What Linux itself has to refuse. Each is put right again and the last run must match.
        quote = shlex.quote
        for name, path in (("settings", SETTINGS), ("approved file", APPROVED), ("password file", PASSWORDS), ("service file", SERVICES)):
            block(f"{name} readable by others", *unknown, before=f"chmod 0644 {quote(str(path))}")
            user("chmod", "0600", path)
        link = PRIVATE / "linked.json"
        user("ln", "-s", SETTINGS, link)
        block("settings through a link", "GATE", 2, settings=link)
        block("output folder open to others", *unknown, mode="0755")
        block("output folder in use", *unknown, keep="left")
        block("inherited PG variable", *unknown, export="export PGHOST=elsewhere")
        block("another program as Python", "GATE", 2, python="/usr/bin/env")
        block("Python environment its group can write", "GATE", 2, before=f"chmod g+w {HOME}/venv/bin")
        user("chmod", "g-w", HOME / "venv/bin")
        block("tool in a folder others can write", "GATE", 2, before=f"chmod 0777 {quote(str(CHECK.parent))}")
        user("chmod", "0700", CHECK.parent)
        block("changed tool", "GATE", 2, before=f"cp -p {quote(str(CHECK))} {quote(str(PRIVATE / 'kept'))}; echo >>{quote(str(CHECK))}")
        user("mv", PRIVATE / "kept", CHECK)
        for name in ("tools/definer-policy.json", "tools/node_restore_rebind.py", "migrations/versions/0091_single_operator_approval.py"):
            path = quote(str(TOOLS / name))
            block(f"changed {name}", *unknown, before=f"cp -p {path} {quote(str(PRIVATE / 'kept'))}; echo >>{path}")
            user("mv", PRIVATE / "kept", TOOLS / name)
        settings("wrong_operator", tenant, "independent-two", "0")
        block("another operator", *refused)
        put(APPROVED, f"{system}\n{oid + 1}\n")
        settings(admin, tenant, "independent-two", "0")
        block("another database", *unknown)
        put(APPROVED, f"{system}\n{oid}\n")

        with db.transaction():
            assert enable_single(db, tenant, str(uuid4()), str(uuid4())) == 1
        block("one person, old settings", *refused)
        settings(admin, tenant, "single-operator", "1")
        block("0091 installed, one person", *match)
        with db.transaction():
            assert change_mode(db, tenant, "independent-two", 1) == 2
        settings(admin, tenant, "independent-two", "2")
        block("0091 installed, back to two people", *match)
    print(f"NB122 {sum(done)}/{len(done)}")
    return 0 if all(done) and len(done) == 23 else 1


if __name__ == "__main__":
    raise SystemExit(main())
