"""Fixed founding backup endpoint. Only age ciphertext crosses the source boundary."""
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"deploy/lan"))

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from node_finalization_release import age_authenticator, canonical
from node_fixed_backup import (CONFIRM, PURPOSE, check_cutover, retained_backups,
                               verify_private_backup)
from node_transition_approval import HEX, NODE, TRUST, digest, require, secure, unique

SLOTS = tuple("node"+str(i) for i in range(1, 6))
ROLES = ("config", "state")
DB = "control-db.dump"
AGE = "/usr/bin/age"
KEYGEN = "/usr/bin/age-keygen"
ENV = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}


def parse(data):
    return json.loads(data, object_pairs_hook=unique)


def scope(doc):
    require(doc["purpose"] in ("saintvision/node-fleet-founding/v1",
                               "saintvision/node-fleet-founding/v1/succeed")
            and all(str(UUID(doc[k])) == doc[k] for k in ("operation", "tenant", "epoch"))
            and HEX.fullmatch(doc["planDigest"]) and set(doc["members"]) == set(SLOTS),
            "final founding approval required")
    nodes = sorted(row["id"] for row in doc["members"].values())
    require(len(set(nodes)) == 5 and all(NODE.fullmatch(n) for n in nodes)
            and all(HEX.fullmatch(row[k]) for row in doc["members"].values()
                    for k in ("leaf", "policy")), "invalid founding members")
    return dict(operation=doc["operation"], tenant=doc["tenant"], epoch=doc["epoch"],
                previous_batch=doc["planDigest"], nodes=nodes)


def names(doc):
    return {DB} | {n+"-"+r+".tar" for n in scope(doc)["nodes"] for r in ROLES}


def private(folder):
    require(secure(folder).is_dir() and stat.S_IMODE(folder.stat().st_mode) == 0o700,
            "private folder required")
    return folder


def recipient(identity, create=False):
    private(identity.parent)
    if create:
        with identity.open("xb") as stream:
            subprocess.run([KEYGEN], stdout=stream, stderr=subprocess.DEVNULL, check=True, env=ENV)
            os.fsync(stream.fileno())
    age_authenticator(identity)
    value = subprocess.check_output([KEYGEN, "-y", str(identity)], env=ENV,
                                    stderr=subprocess.DEVNULL).decode().strip()
    require(re.fullmatch("age1[a-z0-9]{58}", value), "single age recipient required")
    return value


EVIDENCE = ".sv-host-evidence"
MARKER = ".sv-founding-id"
BINDING = (EVIDENCE+"/fixed-host.json", EVIDENCE+"/fixed-host.sig")
LAYOUT = ("transition-layout/layout.json", "transition-layout/layout.sig")


def archive(source, role, output, root, host):
    # Descriptor-relative traversal: never follow a link added by a live worker.
    def walk(fd, prefix):
        before = os.fstat(fd)
        for name in sorted(os.listdir(fd)):
            if not prefix and role == "config" and name == "state":
                continue
            require(prefix or name != EVIDENCE, "reserved backup name")
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            directory = stat.S_ISDIR(st.st_mode)
            require(directory or (stat.S_ISREG(st.st_mode) and st.st_nlink == 1),
                    "unsupported backup member")
            child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                require(os.path.samestat(os.fstat(child), st), "source replaced")
                entry = tarfile.TarInfo(prefix+name)
                entry.uid, entry.gid = st.st_uid, st.st_gid
                entry.mode, entry.mtime = stat.S_IMODE(st.st_mode), int(st.st_mtime)
                if directory:
                    entry.type = tarfile.DIRTYPE
                    tar.addfile(entry)
                    walk(child, entry.name+"/")
                else:
                    entry.size = st.st_size
                    with os.fdopen(child, "rb", closefd=False) as stream:
                        tar.addfile(entry, stream)
                require(os.fstat(child).st_ctime_ns == st.st_ctime_ns, "source changed")
            finally:
                os.close(child)
        require(os.fstat(fd).st_ctime_ns == before.st_ctime_ns, "directory changed")

    fd = os.open(source, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        with tarfile.open(fileobj=output, mode="w|") as tar:
            if role == "config":
                for path in BINDING:
                    data = secure(root/Path(path).name).read_bytes()
                    require(0 < len(data) <= 32768, "invalid host evidence")
                    if path == BINDING[0]:
                        require(canonical(parse(data)) == canonical(host), "host changed before backup")
                    item = tarfile.TarInfo(path)
                    item.mode, item.size = 0o400, len(data)
                    tar.addfile(item, io.BytesIO(data))
            walk(fd, "")
    finally:
        os.close(fd)


def database(service, doc, raw, stream):
    import psycopg
    require(re.fullmatch("[a-zA-Z0-9_-]+", service), "local PG service required")
    with psycopg.connect(service=service) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (doc["tenant"],))
        row = conn.execute("""
            SELECT pg_export_snapshot() FROM sv_transition.operations o
            JOIN sv_transition.fleet_foundings f USING(operation,scope)
            JOIN sv_transition.transition_closures c ON c.operation=o.operation
            WHERE o.operation=%s AND o.scope=%s AND o.phase='complete' AND o.digest=%s
            AND f.approval=%s AND c.archive IS NOT NULL
            AND NOT EXISTS (SELECT FROM sv_transition.operations WHERE predecessor=o.operation)
            AND (SELECT epoch::text FROM inv.control_epoch WHERE singleton)=%s""",
            (doc["operation"], doc["tenant"]+"/"+doc["epoch"], digest(raw), raw, doc["epoch"])).fetchone()
        require(row, "closed founding approval required")
        channels = conn.execute("""SELECT node_id,certificate_sha256 FROM inv.node_channels
            WHERE tenant_id=%s AND recovery_epoch=%s AND enabled AND certificate_not_after>clock_timestamp()""",
            (doc["tenant"], doc["epoch"])).fetchall()
        require(dict(channels) == {m["id"]:m["leaf"] for m in doc["members"].values()},
                "already rotated or missing channel")
        subprocess.run(["/usr/bin/pg_dump", "--no-password", "-Fc", "--snapshot="+row[0],
                        "--dbname=service="+service], stdout=stream, check=True, timeout=1800,
                       stderr=subprocess.DEVNULL)


def produce(cfg, doc, raw, slot, role, out):
    from node_fixed_host import inspect_target
    require(slot == cfg["slot"] and slot in SLOTS and re.fullmatch("age1[a-z0-9]{58}", cfg["recipient"]),
            "wrong source or recipient")
    with subprocess.Popen([AGE, "-r", cfg["recipient"]], stdin=subprocess.PIPE, stdout=out,
                          stderr=subprocess.DEVNULL, env=ENV) as age:
        with age.stdin:
            if role == "db" and slot == "node3":
                database(cfg["service"], doc, raw, age.stdin)
            else:
                require(role in ROLES, "unexpected source")
                root = Path(cfg["workerRoot"])
                host, _ = inspect_target(root)
                require(host["node"] == doc["members"][slot]["id"]
                        and all(host[k] == doc[k] for k in ("tenant", "epoch")), "wrong fixed host")
                require("journalObject" in host, "founding markers required")
                archive(Path(host[role+"Source"]), role, age.stdin, root, host)
                require(inspect_target(root)[0] == host, "host changed")
        require(age.wait(timeout=1800) == 0, "encryption failed")


def inspect_tar(stream, member, role):
    evidence = {}
    seen = set()
    cert_key = node_key = None
    with tarfile.open(fileobj=stream, mode="r|") as tar:
        for item in tar:
            path = PurePosixPath(item.name)
            require(not path.is_absolute() and ".." not in path.parts and path.parts
                    and str(path) == item.name and item.name not in seen and (item.isfile() or item.isdir())
                    and not (role == "config" and path.parts[0] == "state"), "unsafe tar member")
            seen.add(item.name)
            if path.name == MARKER:
                require(item.name in ({MARKER} if role == "config" else {MARKER, "journal/"+MARKER})
                        and item.isfile() and item.uid == item.gid == 0 and item.mode == 0o400
                        and item.size == 32, "invalid founding marker")
                evidence[item.name] = digest(tar.extractfile(item).read())
                continue
            if path.parts[0] == EVIDENCE or item.name in LAYOUT:
                require(role == "config" and item.name in BINDING + LAYOUT and item.isfile()
                        and 0 < item.size <= 32768, "unexpected layout evidence")
                evidence[item.name] = tar.extractfile(item).read()
                continue
            if item.isdir():
                require(item.name not in ("node-cert.pem","node-key.pem","peer-policy.json"), "file required")
                continue
            body = tar.extractfile(item)
            if item.name == "node-cert.pem":
                require(role == "config" and item.size <= 65536, "invalid certificate")
                leaf = x509.load_pem_x509_certificate(body.read())
                require(leaf.fingerprint(hashes.SHA256()).hex() == member["leaf"], "wrong node certificate")
                cert_key = leaf.public_key().public_bytes_raw()
            elif item.name == "peer-policy.json":
                require(item.size <= 65536 and digest(body.read()) == member["policy"], "wrong peer policy")
            else:
                if item.name == "node-key.pem":
                    require(role == "config" and 0 < item.size <= 65536 and item.uid == 1000
                            and item.mode in (0o400, 0o600), "invalid credential")
                    node_key = serialization.load_pem_private_key(body.read(), None).public_key().public_bytes_raw()
                while body.read(65536):
                    pass
    needed = {"node-cert.pem", "node-key.pem"} if role == "config" else set()
    if (member["layout"].get("policyDirectory") == "/state") == (role == "state"):
        needed.add("peer-policy.json")
    if role == "config":
        require(cert_key and cert_key == node_key, "wrong node key")
    needed.update((*BINDING, *LAYOUT, MARKER) if role == "config" else (MARKER, "journal/"+MARKER))
    require(needed <= seen, "missing backup member")
    return evidence


def verify_objects(doc, evidence, trust):
    """Compare archival bytes only. Never admit a restored filesystem as a live host."""
    import node_fixed_host as host
    import node_signed_layout as layout
    from node_fixed_backup import signed_document
    for member in doc["members"].values():
        node = member["id"]
        cfg, state = (evidence[node+"-"+role+".tar"] for role in ROLES)
        bound = signed_document(*(cfg[k] for k in BINDING), host.PURPOSE, trust)
        host.check_binding(bound)
        mounted = signed_document(*(cfg[k] for k in LAYOUT), layout.PURPOSE, trust)
        require(bound["node"] == node and bound["executable"] == member["executable"]
                and all(bound[k] == doc[k] for k in ("tenant","epoch"))
                and digest(cfg[LAYOUT[0]]) == bound["layout"]
                and all(bound[k] == mounted[k] for k in
                        ("node","tenant","epoch","generation","configSource","stateSource")),
                "wrong signed founding layout")
        require("journalObject" in bound and
                [bound[k+"Object"]["markerSha256"] for k in ("config","state","journal")] ==
                [cfg[MARKER],state[MARKER],state["journal/"+MARKER]], "founding marker differs")


def check_stream(identity, doc, name, stream):
    with subprocess.Popen([AGE, "-d", "-i", str(identity)], stdin=stream, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=ENV) as age:
        with age.stdout:
            if name == DB:
                subprocess.run(["/usr/bin/pg_restore", "--file=/dev/null"], stdin=age.stdout,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=ENV,
                               check=True, timeout=1800)
            else:
                node, role = name[:-4].split("-")
                member, = [m for m in doc["members"].values() if m["id"] == node]
                return_value = inspect_tar(age.stdout, member, role)
            while age.stdout.read(65536):
                pass
        require(age.wait(timeout=1800) == 0, "incomplete decryption")
        if name != DB:
            return return_value


def store(path, data):
    """Publish once and whole: however the program ends, the path holds every byte or is absent."""
    import contextlib
    import errno
    secure(path.parent)
    folder = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_CLOEXEC)
    try:
        if not path.exists():
            try:
                fd = os.open(".", os.O_TMPFILE | os.O_WRONLY | os.O_CLOEXEC, 0o600, dir_fd=folder)
            except OSError as exc:
                if exc.errno in (errno.EOPNOTSUPP, errno.EISDIR, errno.EINVAL):
                    raise NotImplementedError("backup storage lacks unnamed files") from exc
                raise
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
                with contextlib.suppress(FileExistsError):
                    os.link(f"/proc/self/fd/{fd}", path.name, dst_dir_fd=folder)
        require(secure(path).read_bytes() == data, "refuse replacement")
        os.fsync(folder)
    finally:
        os.close(folder)


def draft(folder, identity, doc, hashes_by_name, expires, trust=TRUST):
    require(names(doc) == set(hashes_by_name), "missing ciphertext")
    evidence = {}
    auth = age_authenticator(identity)
    def inspect(name, stream):
        auth(name, stream)
        stream.seek(0)
        evidence[name] = check_stream(identity, doc, name, stream)
    with retained_backups(folder, hashes_by_name) as check:
        for name, expected in hashes_by_name.items():
            verify_private_backup(folder, name, expected, authenticate=inspect)
        verify_objects(doc, evidence, trust)
        check(contents=True)
        raw = canonical(dict(purpose=PURPOSE, operation=doc["operation"], tenant=doc["tenant"],
                             epoch=doc["epoch"], nodes=scope(doc)["nodes"], previousBatch=doc["planDigest"],
                             expires=expires, beforeTransition=True, backups=hashes_by_name))
        validate(raw, doc, hashes_by_name, expires)
        store(folder/"backup.json", raw)
        return raw


def validate(raw, doc, expected, expires):
    end = datetime.fromisoformat(expires.replace("Z", "+00:00"))
    require(end.tzinfo == timezone.utc and datetime.now(timezone.utc) < end
            and end <= min(datetime.fromisoformat(t.replace("Z", "+00:00")) for t in
                           [doc["renewal"]["controlExpiry"], *doc["renewal"]["nodeExpiries"].values()])
            and set(expected) == names(doc) and all(HEX.fullmatch(h) for h in expected.values())
            and raw == canonical(dict(purpose=PURPOSE, operation=doc["operation"], tenant=doc["tenant"],
                                      epoch=doc["epoch"], nodes=scope(doc)["nodes"],
                                      previousBatch=doc["planDigest"], expires=expires,
                                      beforeTransition=True, backups=expected)), "inventory differs or expired")


def finish(folder, identity, doc, signature, trust=TRUST):
    raw = secure(folder/"backup.json").read_bytes()
    inv = parse(raw)
    validate(raw, doc, inv["backups"], inv["expires"])
    pin = trust/"first-release-inventories"/(doc["operation"]+".sha256")
    with retained_backups(folder, inv["backups"]) as check:
        verified = check_cutover(confirmation=CONFIRM, raw=raw, signature=signature, directory=folder,
                                 trust=trust, authenticate=age_authenticator(identity), **scope(doc))
        check(contents=True)
        store(folder/"backup.sig", signature)
        check()
        store(pin, verified.encode())
    return verified


def receive(folder, name, stream):
    with (folder/name).open("xb") as output:
        header = stream.read(22)
        require(header == b"age-encryption.org/v1\n", "age ciphertext required")
        output.write(header)
        shutil.copyfileobj(stream, output)
        output.flush()
        os.fsync(output.fileno())
    with (folder/name).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def endpoint(args):
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    cfg = parse(secure(TRUST/"founding-backup.json").read_bytes())
    if args in (["recipient"], ["create-identity"]):
        require(cfg["slot"] == "node4", "custodian only")
        print(recipient(Path(cfg["identity"]), args == ["create-identity"]))
        return
    action, pin, slot, role = args
    raw = secure(Path(cfg["approval"])).read_bytes()
    require(digest(raw) == pin == cfg["approvalSHA256"], "wrong founding file")
    doc = parse(raw)
    scope(doc)
    if action == "send":
        produce(cfg, doc, raw, slot, role, sys.stdout.buffer)
        return
    require(cfg["slot"] == "node4", "custodian only")
    folder = private(Path(cfg["folder"]))
    identity = Path(cfg["identity"])
    require(recipient(identity) == cfg["recipient"], "wrong identity")
    if action == "receive":
        require(slot in SLOTS and (role in ROLES or (role == "db" and slot == "node3")), "wrong transfer")
        name = DB if role == "db" else doc["members"][slot]["id"]+"-"+role+".tar"
        print(receive(folder, name, sys.stdin.buffer))
    elif action == "draft":
        data = parse(sys.stdin.buffer.read(8193))
        sys.stdout.buffer.write(draft(folder, identity, doc, data, cfg["expires"], TRUST))
    elif action == "finish":
        print(finish(folder, identity, doc, sys.stdin.buffer.read(65), TRUST))
    else:
        raise ValueError("unknown command")


if __name__ == "__main__":
    try:
        endpoint(sys.argv[1:])
    except Exception as exc:
        sys.exit("Backup stopped: "+type(exc).__name__)
