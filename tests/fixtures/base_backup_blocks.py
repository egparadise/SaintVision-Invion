"""Test branch only: the pasted base backup blocks against PostgreSQL, ssh and age, in an interactive shell."""
import json, os, re, select, shutil, subprocess, sys, time
from pathlib import Path
import shell_blocks as paste


def run(a, made, container, query):
    root = made.root / "blocks"
    work, keep, far, seen, away = (root / n for n in ("work", "keep", "far", "seen", "opened"))
    for d in (root, work, keep, far, seen): d.mkdir(mode=0o700)
    domains = root / "map.json"
    domains.write_text(json.dumps({"schemaVersion": "inv-off-site-failure-domains:2", "domains": [
        {"id": "control-server", "mounts": [{"locationPrefix": "control-server/base/", "readRoot": str(keep)}]},
        {"id": "restore-host", "mounts": [{"locationPrefix": "restore-host/base/", "readRoot": str(seen)}]}]}))
    image = subprocess.run(["docker", "inspect", "-f", "{{.Image}}", container], check=True, capture_output=True, text=True).stdout.strip()
    host = f"{os.environ['USER']}@localhost"
    sh = paste.Shell(); sh.paste(paste.B["T0"]); sh.paste(f"cd '{Path.cwd()}'")
    sh.paste(f"export REPO='{Path.cwd()}' PYTHON_BIN='{sys.executable}' PRIVATE='{root}' APPROVED_SHA={'a' * 40}; ready REPO PYTHON_BIN APPROVED_SHA PRIVATE")
    bad = []
    rows = lambda: query("SELECT backup_id,kind,off_site,verified,location_ref FROM public.backup_records WHERE tenant_id=%s ORDER BY 1", (a.e.tenant,))
    name, dsn = "blocks-1.tar.age", a.e.owner

    def filled(key, values):
        text = paste.fill(key)
        for k, v in values.items():
            text, n = re.subn(rf"(?<![A-Z_]){k}='[^']*'", lambda m: f"{k}='{v}'", text, count=1); assert n == 1, k
        return text

    def pump(shell, until, what, seconds=60):
        """Read the terminal until something is true of what it showed."""
        got, end = "", time.time() + seconds
        while not until(got):
            assert time.time() < end, (what, got[-1500:])
            if select.select([shell.fd], [], [], .1)[0]: got += os.read(shell.fd, 65536).decode("utf-8", "replace")
        return got

    def cut(what, text, reached, answers=False, close=False):
        """Paste a block, wait until it is in the middle, then press Ctrl-C twice (the second one while it cleans up) or close the window."""
        shell = paste.Shell() if close else sh
        if close:
            shell.paste(paste.B["T0"]); shell.paste(setting); shell.paste(slow)
        os.write(shell.fd, ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~\r").encode())
        if answers:
            pump(shell, lambda got: re.search(r"TYPE $", got), what); os.write(shell.fd, (dsn + "\r").encode())
        pump(shell, lambda got: reached(), what)
        if close:
            os.close(shell.fd); print("cut", what, "window closed", flush=True); return
        os.write(shell.fd, b"\x03"); time.sleep(.7); os.write(shell.fd, b"\x03")
        got = pump(shell, lambda got: re.search(r"EXIT \d+\r", got), what)
        code = re.search(r"EXIT (\d+)\r", got)[1]; print("cut", what, "EXIT", code, flush=True)
        if code == "0" or dsn in got: bad.append((what, code))
        time.sleep(.3)

    setting = f"cd '{Path.cwd()}'; export REPO='{Path.cwd()}' PYTHON_BIN='{sys.executable}' PRIVATE='{root}' APPROVED_SHA={'a' * 40}"
    # age has written the plaintext and does not end; removing it takes two seconds.
    slow = "/usr/bin/age() { command /usr/bin/age \"$@\"; sleep 60; }; rm() { sleep 2; command rm \"$@\"; }"
    mounted = lambda: subprocess.run(["findmnt", "-M", str(seen)], capture_output=True).returncode == 0

    def block(key, wanted, code_wanted, base, asks=True, connected=False, **changes):
        text = filled(key, base | changes)
        code, out = sh.paste(text, dsn if asks else None, limit=100)
        assert dsn not in out, "the connection value was shown"
        said = paste.result(out)
        print("block", key, code, [x[:170] for x in said if x.startswith(("BASE_", "NAME=", "OFFSITE", "OPEN_OK", "EXIT", "STOP", "NOTICE")) or '"reason"' in x], flush=True)
        if code != code_wanted or not any(wanted in x for x in said):
            bad.append((key, code_wanted, wanted)); print("UNEXPECTED", key, code_wanted, wanted, "\n" + "\n".join(said[-15:]), flush=True)
            if code_wanted == 0: raise AssertionError(bad)
        assert connected or not mounted()
        assert not list(work.glob("plain-*"))
        return "\n".join(said)

    take = dict(TENANT=a.e.tenant, ACTOR=a.users["requester"], CONTAINER=container, RECIPIENT=made.recipient, WORK=work, KEEP=keep, NAME=name)
    before = rows()
    block("82a", "--actor is not an active user", 2, take, ACTOR="nobody")
    block("82a", "reading the database container failed", 2, take, CONTAINER="none")
    block("82a", "STOP", 1, take, asks=False, KEEP=root / "missing")
    assert rows() == before and not (keep / name).exists()
    line = lambda out: re.search(r"NAME='([^']+)' BACKUP='([^']+)' SHA256='([^']+)' PLAIN_SHA256='([^']+)'", out).groups()
    values = line(block("82a", "BASE_BACKUP_OK recorded", 0, take))
    kept = rows(); assert len(kept) == len(before) + 1
    assert line(block("82a", "BASE_BACKUP_OK replayed", 0, take)) == values and rows() == kept
    _, backup, sha, plain = values

    move = dict(NAME=name, BACKUP=backup, SHA256=sha, TENANT=a.e.tenant, ACTOR=a.users["requester"], KEEP=keep, MAP=domains, FAR_HOST=host, FAR=far, SEEN=seen)
    block("82b", "STOP", 2, move, asks=False, SHA256=sha[:-1])
    block("82b", "FAILED", 1, move, asks=False, SHA256="0" * 64)
    block("82b", "STOP", 2, move, asks=False, NAME="none.tar.age")
    (seen / "x").touch(); block("82b", "STOP", 2, move, asks=False); (seen / "x").unlink()
    (far / name).write_bytes(b"other"); block("82b", "FAILED", 1, move, asks=False); assert (far / name).read_bytes() == b"other"; (far / name).unlink()
    (far / f"{name}.partial").write_bytes(b"half")  # what a broken transfer leaves
    block("82b", "source backup is unavailable", 2, move, BACKUP="bkp_" + "0" * 26)
    assert rows() == kept and (far / name).read_bytes() == (keep / name).read_bytes() and not list(far.glob("*.partial"))
    copied = lambda out: re.search(r"OFFSITE_OK \S+ (\S+) .*?(bkp_\S+)$", out, re.M).groups()
    source, copy = copied(block("82b", "OFFSITE_OK", 0, move)); assert source == backup != copy
    after = rows(); assert len(after) == len(kept) + 1 and (copy, "base", True, True, "restore-host/base/" + name) in [tuple(r) for r in after]
    assert copied(block("82b", "OFFSITE_OK", 0, move)) == (source, copy) and rows() == after

    opened = dict(NAME=name, SHA256=sha, PLAIN_SHA256=plain, FAR=far, KEY=made.key, OPEN=away, IMAGE=image, AFTER="delete")
    other = root / "other-key"; subprocess.run(["age-keygen", "-o", str(other)], check=True, capture_output=True)
    for wanted, code, changes in (("STOP", 2, dict(PLAIN_SHA256="0" * 64)), ("STOP", 2, dict(AFTER="yes")), ("EXIT 1", 1, dict(KEY=other)), ("FAILED", 1, dict(SHA256="0" * 64)), ("STOP", 2, dict(OPEN=root))):
        block("82c", wanted, code, opened, asks=False, **changes); assert not away.exists() and root.exists()
    block("82c", f"OPEN_OK {name} delete", 0, opened, asks=False); assert not away.exists()
    block("82c", f"OPEN_OK {name} keep", 0, opened, asks=False, AFTER="keep")
    assert (away / "data/backup_label").is_file() and not (away / "base.tar").exists() and (away.stat().st_mode & 0o777) == 0o700
    shutil.rmtree(away)
    text = lambda after: filled("82c", opened | dict(AFTER=after))
    half = lambda: (away / "base.tar").exists() and (away / "base.tar").stat().st_size > 10_000_000
    sh.paste(slow)
    for after in ("delete", "keep"):
        cut(f"82c {after}", text(after), half); assert not away.exists()
    cut("82c keep", text("keep"), half, close=True)
    end = time.time() + 20
    while away.exists(): assert time.time() < end, "plaintext is left after the window was closed"; time.sleep(.2)
    sh.paste("unset -f /usr/bin/age; rm() { [ \"$1\" != -rf ] || return 1; command rm \"$@\"; }")
    block("82c", str(away), 3, opened, asks=False); assert (away / "data").is_dir(); shutil.rmtree(away)
    block("82c", str(away), 1, opened, asks=False, KEY=other); assert away.exists(); shutil.rmtree(away)
    sh.paste("unset -f rm"); block("82c", f"OPEN_OK {name} delete", 0, opened, asks=False); assert not away.exists()

    # The off-site record hangs while the folder is connected.
    hang, mark = root / "python-hang", root / "connected"
    hang.write_text(f'#!/bin/bash\n[[ " $* " != *" record "* ]] || {{ head -c 1 "{seen}/{name}" >/dev/null; touch "{mark}"; exec sleep 60; }}\nexec {sys.executable} "$@"\n'); hang.chmod(0o755)
    now = rows()
    sh.paste(f"PYTHON_BIN='{hang}'; fusermount3() {{ sleep 2; command fusermount3 \"$@\"; }}")
    cut("82b", filled("82b", move), lambda: mark.exists() and mounted(), answers=True); assert not mounted() and rows() == now
    # The connection itself dies: the folder is still connected, but can no longer be looked at.
    hang.write_text(f'#!/bin/bash\n[[ " $* " != *" record "* ]] || {{ pkill -9 -x sshfs; exit 9; }}\nexec {sys.executable} "$@"\n')
    sh.paste("unset -f fusermount3"); block("82b", "EXIT 2", 2, move); assert not mounted()
    sh.paste(f"PYTHON_BIN='{sys.executable}'; fusermount3() {{ return 1; }}")
    block("82b", "NOTICE", 3, move, connected=True); assert mounted()
    sh.paste("unset -f fusermount3"); block("82b", "STOP", 2, move, asks=False, connected=True); assert mounted()
    subprocess.run(["fusermount3", "-u", str(seen)], check=True)
    assert copied(block("82b", "OFFSITE_OK", 0, move)) == (source, copy) and rows() == now
    assert not bad, bad
    print("blocks: all as expected", flush=True)
