"""Read a stopped PC3 after NB-136. No stop, start, password or key export."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
from uuid import UUID

import node_writer_window as window
from node_transition_approval import TRUST, digest, require, secure, unique

API = "saintvision-control-plane"
WORKER = "saintvision-worker"
OBSERVER = "saintvision-observer"
LIMITED = "control-plane-approval-only"
DOCKER = ("/usr/bin/docker", "--host=unix:///var/run/docker.sock")
LIFETIME = timedelta(hours=1)
OPERATOR = "writer-operator"


def run(*args, absent=False):
    result = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=10,
                            env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LC_ALL": "C"})
    if absent:
        require(result.returncode == 1 and not result.stderr, "legacy observer active or unreadable")
        return
    require(result.returncode == 0 and len(result.stdout) <= 65536, "host inventory unavailable")
    return result.stdout.decode("utf-8").strip()


def auxiliary():
    run("/usr/bin/pgrep", "-f", r"lan_pilot([.]py)? (.* )?observe( |$)", absent=True)
    for unit in ("sv-alarm-check", "sv-upload-maintain", "sv-upload-writer"):
        for kind in ("timer", "service"):
            raw = run("/usr/bin/systemctl", "show", "-p", "LoadState,ActiveState,UnitFileState",
                      unit + "." + kind)
            values = dict(line.split("=", 1) for line in raw.splitlines())
            allowed = {"disabled", "masked"} | ({"static"} if kind == "service" else set())
            require(values.get("ActiveState") in ("inactive", "failed")
                    and (values.get("LoadState") == "not-found" or
                         (values.get("LoadState") in ("loaded", "masked")
                          and values.get("UnitFileState") in allowed)), "writer unit not fenced")


def inventory(epoch):
    auxiliary()
    rows = run(*DOCKER, "container", "ls", "--all", "--format", "{{.Names}}|{{.State}}").splitlines()
    states = dict(row.split("|") for row in rows)
    require(len(states) == len(rows) and all(states.get(n) == "running" for n in
            ("saintvision-postgres", "saintvision-minio")), "database or storage unavailable")
    # The four-service rollback manifest does not establish a never-installed observer.
    required = {API, WORKER, OBSERVER}
    directory = TRUST / "approval-only"
    try:
        directory.lstat()
    except FileNotFoundError:
        require(LIMITED not in states, "untracked approval server")
    else:
        secure(directory)
        required.add(LIMITED)
    require(all(states.get(n) == "exited" for n in required), "writer missing or not stopped")
    writers = {name: window.inspect_stopped(name) for name in sorted(required)}
    if LIMITED in required:
        record = json.loads(secure(directory / "latest.json").read_bytes(), object_pairs_hook=unique)
        row = writers[LIMITED]
        require(record["stopped"] == row and record["started"][0] == row[0]
                and record["started"][5] == row[5] and record["started"][1] == "running"
                and record["started"][3] is True,
                "approval server stop history differs")
    return writers


def logins(conn):
    rows = conn.execute("""
        SELECT rolname::text FROM pg_catalog.pg_roles WHERE rolcanlogin AND NOT rolsuper AND
        (pg_has_role(oid,'inv_kernel','MEMBER') OR pg_has_role(oid,'inv_app','MEMBER')
         OR pg_has_role(oid,'inv_renewal_worker','MEMBER')) ORDER BY rolname
    """).fetchall()
    require(rows, "runtime login inventory unavailable")
    return [row[0] for row in rows]


def evidence(conn, tenant):
    # approved_kill takes a shared row lock. Always release it by rollback, never commit.
    with conn.transaction(force_rollback=True):
        return _observe(conn, tenant)


def _observe(conn, tenant):
    conn.execute("SET LOCAL statement_timeout='5s'")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    epoch, = conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton").fetchone()
    require(len(conn.execute("SELECT gate_version FROM sv_transition.approved_kill(%s,%s)",
                             (tenant, epoch)).fetchall()) == 1, "approved kill required")
    from node_work_preflight import check_pending_work
    nodes = [r[0] for r in conn.execute("SELECT node_id FROM inv.nodes WHERE tenant_id=%s", (tenant,)).fetchall()]
    check_pending_work(conn, tenant, nodes)
    spec = dict(writers=inventory(epoch), logins=logins(conn))
    window.check_window(conn, spec)
    require(spec["writers"] == inventory(epoch) and spec["logins"] == logins(conn), "writer inventory changed")
    window.check_window(conn, spec)
    return dict(purpose=window.PURPOSE, tenant=tenant, epoch=epoch,
                expires=(datetime.now(timezone.utc)+LIFETIME).isoformat(), **spec)


def canonical(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def checked(raw):
    doc = json.loads(raw, object_pairs_hook=unique)
    require(len(raw) <= 32768 and canonical(doc) == raw and doc["purpose"] == window.PURPOSE
            and set(doc) == {"purpose", "tenant", "epoch", "expires", "writers", "logins"}
            and all(str(UUID(doc[k])) == doc[k] for k in ("tenant", "epoch")), "invalid stop record")
    now = datetime.now(timezone.utc)
    end = datetime.fromisoformat(doc["expires"])
    require(end.tzinfo == timezone.utc and now < end <= now+LIFETIME, "invalid stop lifetime")
    require({API, WORKER, OBSERVER} <= set(doc["writers"]) <= {API, WORKER, LIMITED, OBSERVER}, "unknown writer set")
    window.validate_window({k: doc[k] for k in ("writers", "logins")})
    return doc


def exclusive(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def capture(state, out, tenant):
    import psycopg
    secure(TRUST)
    dsn = secure(state/"admin.dsn")
    require(dsn.is_file() and not dsn.stat().st_mode & 0o077, "private state connection required")
    require(secure(out).is_dir(), "private output folder required")
    with psycopg.connect(dsn.read_text("utf-8").strip()) as conn:
        raw = canonical(evidence(conn, tenant))
    checked(raw)
    exclusive(out/"stopped.json", raw)
    return digest(raw)


def password():
    import getpass
    import sys
    import warnings
    require(sys.stdin.isatty() and sys.stderr.isatty(), "interactive terminal required")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        value = getpass.getpass("Operator key password: ").encode("utf-8")
    require(value and value.strip(), "password required")
    return value


def operator_key():
    """Unlock the PC5 operator key and match it against its own installed pin."""
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from node_bootstrap_windows import TRUST as pc5_root, secure as protected
    home = pc5_root / OPERATOR
    require(protected(home, owner_only=True).is_dir(), "private operator directory required")
    data = protected(home/"operator.pk8", owner_only=True).read_bytes()
    require(data.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----"), "encrypted operator key required")
    key = ser.load_pem_private_key(data, password=password())
    require(isinstance(key, Ed25519PrivateKey), "wrong signing key")
    public = key.public_key()
    pin = digest(public.public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo))
    require(protected(home/"operator.spki-sha256").read_text("ascii").strip() == pin
            and protected(home/"operator.pub").read_bytes() == public.public_bytes(
                ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo), "operator pin differs")
    return key


def pc5(action, folder, expected=None):
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from node_bootstrap_windows import TRUST as pc5_root, secure as protected
    home = pc5_root / OPERATOR
    require(protected(home, owner_only=True).is_dir(), "private operator directory required")
    secret = home/"operator.pk8"
    if action == "keygen":
        require(not any(home.iterdir()), "operator directory must be empty")
        phrase = password()
        require(len(phrase) >= 12 and phrase == password(), "check password length and confirmation")
        key = Ed25519PrivateKey.generate()
        data = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(phrase))
        exclusive(secret, data)
        protected(secret, owner_only=True)
        pub = key.public_key()
        pin = digest(pub.public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo))
        exclusive(home/"operator.pub", pub.public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
        exclusive(home/"operator.spki-sha256", (pin+"\n").encode("ascii"))
        protected(home/"operator.pub")
        protected(home/"operator.spki-sha256")
        return pin
    require(protected(folder).is_dir() and not folder.is_relative_to(home), "separate transfer directory required")
    raw = protected(folder/"stopped.json").read_bytes()
    doc = checked(raw)
    require(digest(raw) == expected, "independent PC3 record digest differs")
    print(json.dumps(doc, sort_keys=True, ensure_ascii=True, indent=2))
    print("Absent:", sorted({LIMITED, OBSERVER} - set(doc["writers"])))
    require(input("Confirm the displayed inventory with SIGN: ") == "SIGN", "not confirmed")
    key = operator_key()
    checked(raw)
    require(protected(folder/"stopped.json").read_bytes() == raw, "record changed")
    signature = key.sign(window.PURPOSE.encode("ascii")+b"\0"+raw)
    exclusive(folder/"stopped.sig", signature)
    protected(folder/"stopped.sig")
    return digest(raw)


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("capture")
    create.add_argument("--state", type=Path, required=True)
    create.add_argument("--tenant", type=UUID, required=True)
    create.add_argument("--out", type=Path, required=True)
    actions.add_parser("keygen")
    sign = actions.add_parser("sign")
    sign.add_argument("--folder", type=Path, required=True)
    sign.add_argument("--pc3-sha256", required=True)
    args = parser.parse_args()
    if args.action == "capture":
        value = capture(args.state, args.out, str(args.tenant))
    elif args.action == "keygen":
        value = pc5("keygen", None)
    else:
        value = pc5("sign", args.folder, args.pc3_sha256)
    print(args.action, "OK", value)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Writer window refused. Check stop evidence, scope, time and permissions.") from None
