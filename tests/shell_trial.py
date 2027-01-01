import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import termios
import time

ROOT = Path(__file__).resolve().parents[1]
data = Path(__file__).with_name("shell_cases.json").read_bytes()
assert hashlib.sha256(data).hexdigest() == "039084612a00caa8e05d7947ff8a1f978211b89f067790b35cf5602cdeb618ea"
rows = json.loads(data)
bindings = {}
seen = set()
PRECHECKS = {"precheck_first": "NB-121", "precheck": "NB-122"}


def event(key, status, code=0):
    row = rows[key]
    with (ROOT / "trace.txt").open("a", encoding="ascii") as out:
        print("case", row["step"], row["block"], row["line"], key, status, code, file=out)


def bind(**values):
    bindings.update({k: str(v) for k, v in values.items()})


def render(key, vals):
    t = rows[key]["text"]
    for field in rows[key]["fields"]:
        if field == "EMPTY":
            arg = ""
        elif field == "ACTION":
            arg = shlex.join(vals[field])
        else:
            value = str(vals[field])
            if not value or any(c in value for c in "\r\n<>"):
                raise ValueError("bad input")
            arg = shlex.quote(value)
        t = t.replace("'<" + field + ">'", arg)
    return t


def terminal(command, env, reply, prompt):
    master, slave = os.openpty()
    def session():
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
    try:
        with tempfile.TemporaryFile() as output:
            p = subprocess.Popen(["bash", "--noprofile", "--norc", "-c", command],
                                 env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=slave,
                                 pass_fds=(slave,), preexec_fn=session)
            try:
                end = time.monotonic() + 900
                buf = b""
                while p.poll() is None:
                    if time.monotonic() > end:
                        raise TimeoutError
                    if select.select([master], [], [], .05)[0]:
                        buf = (buf + os.read(master, 4096))[-4096:]
                        match = re.search("번호 ([1-9][0-9]{3}): ".encode(), buf)
                        if reply and ((prompt == "번호 " and match) or
                                      (prompt != "번호 " and prompt.encode() in buf)):
                            if prompt == "번호 ":
                                reply += " " + match.group(1).decode()
                            assert "\n" not in reply and "\r" not in reply
                            os.write(master, reply.encode() + b"\n")
                            reply = None
                output.seek(0)
                while select.select([master], [], [], 0)[0]:
                    buf = (buf + os.read(master, 4096))[-8192:]
                return p.returncode, output.read(), buf
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
    finally:
        os.close(master)
        os.close(slave)


def execute(key, *, environment=None, **values):
    if not (os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.geteuid() == 0 and not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")):
        raise RuntimeError("private hosted fixture only")
    env = dict(os.environ if environment is None else environment)
    vals = {**bindings, **values}
    reply = None
    prompt = "번호 "
    if key in ("revoke", "record"):
        reply = vals["NODE"]
    if key.startswith("scope_"):
        reply = env.pop("INV_PROVISION_DSN")
        prompt = "DSN(화면에 나오지 않음): "
        vals["ACTION"] = ["--check"] if key == "scope_check" else [
            "--apply", "--confirm", values["confirm"], "--reason", values["reason"], "--receipt", str(values["receipt"])]
        key = "scope"
    if key == "retire":
        vals["two"], vals["three"], vals["four"] = values["second"].split(":")
    if key == "restore":
        vals["image"] = "sha256:" + values["image"]
        vals["TMP"] = Path(values["copy"]).parent
        env = {k:v for k,v in env.items() if not k.startswith(("PG","PYTHONPATH"))}
    if key in PRECHECKS:
        # A new terminal with NB-T0 only.
        env = {k:v for k,v in env.items() if not k.startswith(("PG","PYTHONPATH"))}
    event(key, "start")
    code = 125
    try:
        prefix = render("helpers", vals)
        if key not in ("restore", "initial_restore", *PRECHECKS):
            prefix += render("repo", vals)
            if key != "initial_backup":
                prefix += render("normal", vals)
            if "inputs" in seen and key != "settle":
                prefix += render("inputs", vals)
        command = prefix + "printf 'BEGIN_OUTPUT\\n'\n" + render(key, vals)
        code, out, diagnostic = terminal(command, env, reply, prompt)
        if code:
            if key == "initial_backup" and code == 2 and "probe_role" in values:
                expected = "Unlisted roles: " + json.dumps([values["probe_role"]])
                if expected.encode() in diagnostic.splitlines():
                    event(key, "fixture-refused", code)
                    return None
            match = re.search(rb"^(MISMATCH|UNKNOWN) ([a-z]{1,20}) ([0-9]{1,4})$", out, re.M)
            if key in PRECHECKS and match:
                event(key, (match[1] + b"-" + match[2]).decode().lower(), int(match[3]))
            import ast
            for item in ast.walk(ast.parse((ROOT / "tools/pc3_restore.py").read_bytes())):
                if isinstance(item, ast.Constant) and isinstance(item.value, str) and len(item.value) > 4:
                    if ("Stopped: " + item.value).encode() in diagnostic.splitlines():
                        event(key, "tool-refusal", item.lineno)
            match = re.search(rb"Stopped: [a-zA-Z]+ [a-zA-Z_]+:([0-9]+) ", diagnostic)
            if match:
                event(key, "tool-error", int(match[1]))
            if b"Unlisted roles:" in diagnostic:
                event(key, "role-refusal")
            event(key, "boundary", int(b"pc3_restore.py: OK" in out))
            raise RuntimeError
        code = 126
        body = out.decode().split("BEGIN_OUTPUT\n", 1)[1]
        if key != "inputs":
            assert body.endswith("종료 코드 0\n")
            body = body.removesuffix("종료 코드 0\n")
        result = None
        if key == "guard":
            assert "GUARD_P_OK" in body
            for k in ("helpers", "repo", "normal"):
                seen.add(k)
                event(k, "pass")
        elif key == "inputs":
            assert "REG=" in body and "DIR=" in body
        elif key in PRECHECKS:
            assert body == PRECHECKS[key] + " extended\nMATCH checked 0\n"
        elif key == "inspect":
            result = json.loads((Path(vals["DIR"]) / "approval.json").read_bytes())
        elif key in ("restore", "fleet", "permit", "initial_restore"):
            saved, = [Path(line.removeprefix("저장: ")) for line in body.splitlines() if line.startswith("저장: ")]
            result = json.loads(saved.read_bytes())
            if key == "initial_restore":
                assert "RESTORE_OK " in body
            if key == "fleet":
                bind(CHECKED=saved)
            if key == "permit":
                bind(PERMIT=saved)
            if key == "restore":
                shutil.copyfile(saved, vals["RESULT"])
        elif key != "author":
            result = json.loads(body[body.index("{"):])
        seen.add(key)
        event(key, "pass")
        return result
    except Exception:
        event(key, "fail", code)
        raise RuntimeError("shell trial stopped") from None


def source_files(dsn, folder):
    """The service and password files of the backup account, as the field keeps them."""
    from psycopg.conninfo import conninfo_to_dict
    source = conninfo_to_dict(dsn)
    assert all("\n" not in value and "\r" not in value for value in source.values())
    services, passwords = folder / ".pg_service.conf", folder / ".pgpass"
    secret = source.pop("password").replace("\\", "\\\\").replace(":", "\\:")
    for path, text in ((services, "[journey]\n" + "".join(f"{k}={v}\n" for k, v in source.items())),
                       (passwords, "*:*:*:*:" + secret + "\n")):
        path.touch(mode=0o600, exist_ok=False)
        path.write_text(text)
    return services, passwords


def restore_precheck(key, dsn, home, system, oid):
    """NB-121 immediately before the first backup, NB-122 immediately before the planned revocation."""
    import psycopg
    with psycopg.connect(dsn) as db:
        db.execute("SET TRANSACTION READ ONLY")
        (operator,) = db.execute("SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton").fetchone()
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        folder, output = Path(tmp), Path(tmp) / "result"
        output.mkdir(mode=0o700)
        services, passwords = source_files(dsn, folder)
        settings, source = folder / "settings.json", folder / "approved"
        for path, text in ((source, f"{system}\n{oid}\n"),
                           (settings, json.dumps(dict(service="journey", expected="journey", operator=operator,
                                                      services=str(services), passwords=str(passwords))))):
            path.touch(mode=0o600)
            path.write_text(text)
        tool = folder / "precheck.py"
        shutil.copyfile(ROOT / "tests/field_restore_precheck/precheck.py", tool)
        execute(key, PRECHECK=tool, FIELD_PY="/field-venv/bin/python", FIELD_PY_TARGET="/usr/bin/python3.12",
                CHECK_SETTINGS=settings, APPROVED_SOURCE=source, CHECK_OUTPUT=output)
        assert not list(output.iterdir())


def setup(cycle):
    private = cycle.output / "private-inputs"
    private.mkdir(mode=0o700, exist_ok=True)
    bind(REPO=ROOT, NORMAL=cycle.pilot.parents[1], STATE=cycle.state, BUNDLE=cycle.bundle, PRIVATE=private,
         SHA="ba5b798e66c251ae914a6a46e2d4bd048a06425e", CHECKOUT=ROOT.parent / "verified", SERVICE="journey", PY=sys.executable,
         AUTHOR=ROOT / "tests/field_restore_records", REASON="cessation-of-operation")
    execute("guard")


def begin(cycle, target, registry, person):
    bind(NODE=target.identity, DIR=cycle.output / "commits", REG=registry,
         REQUESTER=person, PREV_BUNDLE=cycle.previous_bundle)
    setup(cycle)


def complete():
    skipped = {"settle", "retry"}
    if "handoff" not in seen:
        skipped.update(("handoff", "fleet", "permit", "stage", "commit"))
    if set(rows) - seen - {"initial_backup", "initial_restore", "precheck_first"} != skipped:
        raise RuntimeError("unexpected coverage")
    for key in sorted(skipped):
        event(key, "not-applicable")
