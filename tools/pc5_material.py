"""Offline, fixed-file local import into the PC5 Linux volume. No Docker client or socket."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from node_transition_approval import HEX, NODE, digest, require, unique
from node_renewal_stop import canonical

FILES = {"founding.json", "node-key.pem", "node-cert.pem", "ca.pem", "peer-policy.json", "signer.pub"}
SOURCE = "/input-node5"
TRUST_NAME = "node-transition-approval"


def inputs(path, limits, protect):
    names = FILES | ({"limits.json"} if limits != "-" else set())
    return collect(path, names, protect)


def collect(path, names, protect):
    require({p.name for p in protect(path).iterdir()} == names, "unexpected input files")
    files = {}
    for name in names:
        item = protect(path / name)
        info = item.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 65536,
                "invalid input")
        with item.open("rb") as stream:
            raw = stream.read(65537)
            require(os.path.samestat(os.fstat(stream.fileno()), info) and len(raw) == info.st_size,
                    "input changed")
            files[name] = raw
    require({p.name for p in path.iterdir()} == names, "input list changed")
    return files


def spki(key):
    return digest(key.public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo))


def check(files, node, approved, image, cpu_image, profile, executable, limits):
    require(HEX.fullmatch(approved) and digest(files["founding.json"]) == approved and NODE.fullmatch(node),
            "unapproved founding input")
    require(all(b"PRIVATE KEY" not in raw for k, raw in files.items() if k != "node-key.pem"),
            "unexpected key material")
    doc = json.loads(files["founding.json"], object_pairs_hook=unique)
    member = doc["members"]["node5"]
    now = datetime.now(timezone.utc)
    require(member["id"] == node and now < datetime.fromisoformat(doc["expires"].replace("Z", "+00:00")),
            "wrong node or expired approval")
    endpoint = urlsplit(member["endpoint"])
    require(digest(files["ca.pem"]) == doc["caDigest"]
            and digest(files["peer-policy.json"]) == member["policy"]
            and spki(Ed25519PublicKey.from_public_bytes(files["signer.pub"])) == doc["signerSpki"],
            "public pins differ")
    issuer, root = x509.load_pem_x509_certificates(files["ca.pem"])
    require(b"".join(c.public_bytes(ser.Encoding.PEM) for c in (issuer, root)) == files["ca.pem"],
            "noncanonical authority")
    issuer.verify_directly_issued_by(root)
    root.verify_directly_issued_by(root)
    for depth, cert in enumerate((issuer, root)):
        require(cert.not_valid_before_utc <= now < cert.not_valid_after_utc
                and cert.extensions.get_extension_for_class(x509.BasicConstraints).value
                == x509.BasicConstraints(True, depth), "wrong issuing chain")
    chain = x509.load_pem_x509_certificates(files["node-cert.pem"])
    leaf = chain[0]
    leaf.verify_directly_issued_by(issuer)
    require(chain in ([leaf], [leaf, issuer]) and b"".join(c.public_bytes(ser.Encoding.PEM) for c in chain)
            == files["node-cert.pem"] and leaf.fingerprint(hashes.SHA256()).hex() == member["leaf"]
            and leaf.not_valid_before_utc <= now < leaf.not_valid_after_utc, "leaf differs")
    uri = f'spiffe://saintvision.ai/tenant/{doc["tenant"]}/node/{node}/epoch/{doc["epoch"]}'
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    require(san.get_values_for_type(x509.UniformResourceIdentifier) == [uri]
            and [str(a) for a in san.get_values_for_type(x509.IPAddress)] == [endpoint.hostname]
            and list(leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value)
            == [x509.oid.ExtendedKeyUsageOID.SERVER_AUTH], "leaf identity differs")
    key = ser.load_pem_private_key(files["node-key.pem"], password=None)
    require(isinstance(key, Ed25519PrivateKey) and key.private_bytes(
        ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()) == files["node-key.pem"]
        and spki(key.public_key()) == spki(leaf.public_key()) == member["spki"], "key mismatch")
    require(all(re.fullmatch("sha256:[a-f0-9]{64}", d) for d in (image, cpu_image))
            and all(re.fullmatch("[A-Za-z0-9_./:@-]{1,256}", v) for v in (profile, executable)),
            "invalid approved runtime")
    command = ["--serve", "--tenant", doc["tenant"], "--node", node, "--epoch", doc["epoch"],
               "--state", "/state/journal", "--peer-policy", "/state/peer-policy.json",
               "--tls-cert", "/config/node-cert.pem", "--tls-key", "/config/node-key.pem",
               "--client-ca", "/config/client-ca.pem", "--public-key", "/config/launch-signer.pub",
               "--profile", profile, "--image", cpu_image, "--executable", executable,
               "--socket", "/var/run/docker.sock", "--listen", "0.0.0.0:8443"]
    if limits != "-":
        require(HEX.fullmatch(limits) and digest(files["limits.json"]) == limits
                and isinstance(json.loads(files["limits.json"], object_pairs_hook=unique), dict),
                "limits differ")
        command.extend(["--limits", "/config/limits.json"])
    return canonical(dict(address=endpoint.hostname, port=endpoint.port, image=image, command=command))


def verify(path, expected, uid, mode):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == uid
            and info.st_gid == (1000 if uid else 0) and stat.S_IMODE(info.st_mode) == mode
            and info.st_size == len(expected) and digest(path.read_bytes()) == digest(expected),
            "existing material differs")


def install(home, files, plan):
    import fcntl
    from node_transition_approval import secure
    config = home / "config"
    state = config / "state"
    trust = home / "etc" / TRUST_NAME
    trust.mkdir(mode=0o700, exist_ok=True)
    secure(trust)
    with (secure(home) / "import.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal = state / "journal"
        if not os.path.lexists(journal):
            journal.mkdir(mode=0o700)
            os.chown(journal, 1000, 1000, follow_symlinks=False)
        info = journal.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 1000
                and stat.S_IMODE(info.st_mode) == 0o700 and not any(journal.iterdir()),
                "not an empty founding journal")
        items = [(config / "client-ca.pem", files["ca.pem"], 0, 0o444),
                 (config / "node-cert.pem", files["node-cert.pem"], 0, 0o444),
                 (config / "launch-signer.pub", files["signer.pub"], 0, 0o444),
                 (state / "peer-policy.json", files["peer-policy.json"], 1000, 0o600)]
        if "limits.json" in files:
            items.append((config / "limits.json", files["limits.json"], 0, 0o444))
        else:
            require(not os.path.lexists(config / "limits.json"), "unexpected limits")
        items += [(config / "node-key.pem", files["node-key.pem"], 1000, 0o400),
                  (trust / "create-founding.json", plan, 0, 0o600)]
        # The plan is the commit marker. No creation can see it before all files verify.
        publish(home, items)


def publish(home, items):
    import ctypes
    for item in items:
        if os.path.lexists(item[0]):
            verify(*item)
        else:
            require(not os.path.lexists(items[-1][0]), "incomplete committed material")
    for path, raw, uid, mode in items:
        if not os.path.lexists(path):
            with tempfile.NamedTemporaryFile(dir=home, delete=False) as out:
                temp = Path(out.name)
                out.write(raw)
                out.flush()
                os.fchmod(out.fileno(), mode)
                os.fchown(out.fileno(), uid, 1000 if uid else 0)
                os.fsync(out.fileno())
            try:
                # Same Linux volume. Publish exactly once, including across process loss.
                result = ctypes.CDLL(None, use_errno=True).renameat2(
                    -100, os.fsencode(temp), -100, os.fsencode(path), 1)
                require(result == 0, "exclusive publication failed")
            finally:
                temp.unlink(missing_ok=True)
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        verify(path, raw, uid, mode)


def receive(home, *args):
    require(os.statvfs(SOURCE).f_flag & os.ST_RDONLY, "read-only source required")
    files = inputs(Path(SOURCE), args[-1], lambda path: path)
    install(home, files, check(files, *args))


def public_files(source, protect, action, pin, node, recipient):
    require(HEX.fullmatch(pin) and NODE.fullmatch(node), "independent pin required")
    if action == "trust-operator":
        raw = collect(source, {"operator.pub"}, protect)["operator.pub"]
        key = ser.load_pem_public_key(raw)
        require(isinstance(key, Ed25519PublicKey) and spki(key) == pin and recipient == "-"
                and raw.replace(b"\r\n", b"\n") == key.public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo),
                "operator pin differs")
        return {"operator.pub": raw, "operator.spki-sha256": pin.encode()}
    require(action == "backup-setup" and re.fullmatch("age1[a-z0-9]{58}", recipient), "backup recipient")
    raw = collect(source, {"founding.json"}, protect)["founding.json"]
    doc = json.loads(raw, object_pairs_hook=unique)
    require(digest(raw) == pin and doc["purpose"] in (
            "saintvision/node-fleet-founding/v1", "saintvision/node-fleet-founding/v1/succeed")
            and doc["members"]["node5"]["id"] == node and b"PRIVATE KEY" not in raw, "founding differs")
    from pc5_manager import BASE
    return {"founding.json": raw, "founding-backup.json": canonical(dict(
        slot="node5", approvalSHA256=pin, recipient=recipient, workerRoot=BASE + "/worker",
        approval="/etc/saintvision/node-transition-approval/founding.json"))}


def receive_public(home, action, *args):
    import fcntl
    from node_transition_approval import secure
    require(os.statvfs(SOURCE).f_flag & os.ST_RDONLY, "read-only source required")
    files = public_files(Path(SOURCE), lambda path: path, action, *args)
    trust = secure(home / "etc" / TRUST_NAME)
    with (secure(home) / "import.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        publish(home, [(trust / name, raw, 0, 0o600) for name, raw in files.items()])


def provision(cfg, home, action, args):
    import argparse
    import subprocess
    from pc5_manager import manager, PREFIX
    from renewal_relay import protected
    parser = argparse.ArgumentParser()
    operator = action == "trust-operator"
    parser.add_argument("--pin" if operator else "--sha256", dest="pin", required=True)
    if not operator:
        parser.add_argument("--recipient", required=True)
    opts = parser.parse_args(args)
    source = home / ("operator-node5" if operator else "backup-node5")
    values = [opts.pin, cfg["nodes"]["node5"], "-" if operator else opts.recipient]
    public_files(source, protected, action, *values)
    subprocess.run([*manager(cfg, setup=True, source=source), PREFIX + action, *values],
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=True)
    print("PC5", action, "verified")
