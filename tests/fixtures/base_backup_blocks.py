"""Test branch only: the pasted base backup blocks against PostgreSQL, ssh and age, in an interactive shell."""
import json, os, re, shutil, subprocess, sys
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

    def block(key, wanted, code_wanted, base, asks=True, **changes):
        text = paste.fill(key)
        for k, v in (base | changes).items():
            text, n = re.subn(rf"(?<![A-Z_]){k}='[^']*'", lambda m: f"{k}='{v}'", text, count=1); assert n == 1, k
        code, out = sh.paste(text, dsn if asks else None, limit=100)
        assert dsn not in out, "the connection value was shown"
        said = paste.result(out)
        print("block", key, code, [x[:170] for x in said if x.startswith(("BASE_", "NAME=", "OFFSITE", "OPEN_OK", "EXIT", "STOP")) or '"reason"' in x], flush=True)
        if code != code_wanted or not any(wanted in x for x in said):
            bad.append((key, code_wanted, wanted)); print("UNEXPECTED", key, code_wanted, wanted, "\n" + "\n".join(said[-15:]), flush=True)
            if code_wanted == 0: raise AssertionError(bad)
        assert not os.path.ismount(seen) and not list(work.glob("plain-*"))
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
    assert not bad, bad
    print("blocks: all as expected", flush=True)
