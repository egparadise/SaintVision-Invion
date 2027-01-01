"""Offline first-installation ledger. No discovery, automatic initialization or DB fallback."""
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
import re

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.x509.oid import ExtendedKeyUsageOID

from node_issuance_authority import append, parse, verify
from node_overlap_authorization import utc, uuid_text
from node_overlap_recovery import canonical
from node_transition_approval import digest, HEX, require, secure

DOMAIN = b"saintvision/first-installation/v1\0"
CP_DOMAIN = b"saintvision/first-control/v1\0"
MIRROR = Path("/mnt/saintvision-bootstrap-mirror")
FIELDS = set("purpose planId tenant epoch systemIdentifier database inventorySha256 backupSha256 targets expires".split())
LIMITS = {"root": 1, "issuer": 1, "CP": 3}


def pin(key):
    require(isinstance(key, Ed25519PublicKey), "Ed25519 key required")
    return digest(key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))


def locations(trust, tenant):
    uuid_text(tenant)
    local = secure(trust / "issuance" / "bootstrap" / tenant)
    remote = secure(MIRROR / tenant)
    require(MIRROR.is_mount() and local.stat().st_dev != remote.stat().st_dev,
            "independent installation mirror required")
    return local, remote


def read(path):
    require(secure(path).is_file() and path.stat().st_size <= 65536, "bounded regular evidence required")
    return path.read_bytes()


def installation(trust, tenant):
    homes = locations(trust, tenant)
    raw = read(homes[0] / "installation.json")
    plan = parse(raw)
    require(set(plan) == FIELDS and plan["purpose"] == DOMAIN[:-1].decode()
            and plan["tenant"] == tenant and uuid_text(plan["planId"]).version == 4
            and re.fullmatch("[1-9][0-9]{0,19}", plan["systemIdentifier"])
            and isinstance(plan["database"], str) and plan["database"]
            and HEX.fullmatch(plan["inventorySha256"]) and HEX.fullmatch(plan["backupSha256"]),
            "invalid installation scope")
    uuid_text(plan["epoch"])
    utc(plan["expires"])
    for home in homes:
        require(read(home / "installation.json") == raw
                and read(home / "installation.sha256").decode().strip() == digest(raw),
                "installation pin differs")
    signature = read(homes[0] / "installation.sig")
    require(read(homes[1] / "installation.sig") == signature, "installation signatures differ")
    owner = verify(trust, "bootstrap", signature.decode(), DOMAIN + raw)
    require(read(homes[1] / "bootstrap.spki-sha256").decode().strip() == owner,
            "independent owner pin differs")
    targets = plan["targets"]
    require(set(targets) == set(LIMITS), "unexpected bootstrap target")
    for role, maximum in LIMITS.items():
        target = targets[role]
        require(set(target) == {"spki", "count"} and HEX.fullmatch(target["spki"])
                and type(target["count"]) is int and 1 <= target["count"] <= maximum,
                "invalid target or quantity")
    require(len({owner, *(t["spki"] for t in targets.values())}) == 4, "bootstrap role collision")
    return homes, plan, owner


def verify_control(plan, raw, signature, trust):
    _, grant, owner = installation(trust, plan["tenant"])
    require(type(plan["approvalModeVersion"]) is int and plan["approvalModeVersion"] == 0
            and grant["epoch"] == plan["epoch"] and grant["targets"]["CP"]["spki"] == plan["control"]["spki"]
            and utc(plan["expires"]) <= utc(grant["expires"]), "wrong bootstrap control scope")
    message = CP_DOMAIN + digest(canonical(grant)).encode() + b"\0" + raw
    require(verify(trust, "bootstrap", signature, message) == owner, "bootstrap owner changed")
    return owner


def check_cert(plan, role, cert, certs):
    require(pin(cert.public_key()) == plan["targets"][role]["spki"], "bootstrap certificate key differs")
    parent = cert if role == "root" else certs["root" if role == "issuer" else "issuer"]
    cert.verify_directly_issued_by(parent)
    bc = cert.extensions.get_extension_for_class(x509.BasicConstraints)
    require(bc.critical and bc.value == x509.BasicConstraints(role != "CP", {"root": 1, "issuer": 0,
                                                                             "CP": None}[role]),
            "bootstrap certificate profile differs")
    require(parent.not_valid_before_utc <= cert.not_valid_before_utc + timedelta(minutes=5 if role == "CP" else 0)
            and cert.not_valid_before_utc < cert.not_valid_after_utc
            <= parent.not_valid_after_utc, "invalid bootstrap validity")
    if role == "CP":
        uri = f'spiffe://saintvision.ai/tenant/{plan["tenant"]}/control-plane/epoch/{plan["epoch"]}'
        require(cert.not_valid_after_utc - cert.not_valid_before_utc <= timedelta(hours=72)
                and list(cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value)
                == [x509.UniformResourceIdentifier(uri)]
                and list(cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value)
                == [ExtendedKeyUsageOID.CLIENT_AUTH], "wrong temporary control certificate")
    else:
        usage = cert.extensions.get_extension_for_class(x509.KeyUsage)
        require(usage.critical and usage.value.key_cert_sign and usage.value.crl_sign
                and cert.not_valid_after_utc - cert.not_valid_before_utc <= timedelta(days=365),
                "wrong first CA profile")


def entry(plan, role, number):
    return canonical(dict(planId=plan["planId"], planSha256=digest(canonical(plan)), target=role, number=number))


def ledger(homes, plan):
    records = [{p.name: read(p) for p in home.iterdir()} for home in homes]
    require(records[0] == records[1], "bootstrap copies differ")
    files = records[0]
    for name in ("installation.json", "installation.sha256", "installation.sig", "bootstrap.spki-sha256"):
        del files[name]
    closed = files.pop("closed", None)
    certs, counts, leaves = {}, {}, []
    for role in LIMITS:
        counts[role] = 0
        for i in range(1, plan["targets"][role]["count"] + 1):
            name = f"{role}-{i}"
            if name not in files:
                break
            require(files.pop(name) == entry(plan, role, i), "reservation differs")
            counts[role] = i
            der = files.pop(name + ".der", None)
            if der is not None:
                cert = x509.load_der_x509_certificate(der)
                check_cert(plan, role, cert, certs)
                certs[role] = cert
                if role == "CP":
                    require(digest(der) not in leaves, "repeated temporary control leaf")
                    leaves.append(digest(der))
    require(not files, "unknown or out-of-order bootstrap evidence")
    return counts, certs, leaves, closed


def write_both(homes, name, raw):
    for home in homes:
        append(home / name, raw)


@contextmanager
def locked(trust, tenant):
    import fcntl
    local, _ = locations(trust, tenant)
    with secure(local / "installation.json").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        homes, plan, owner = installation(trust, tenant)
        yield homes, plan, ledger(homes, plan)


def issue_once(trust, tenant, role, public, now, make, *, chain=None, founding=None):
    require(role in LIMITS, "unsupported bootstrap target")
    with locked(trust, tenant) as (homes, plan, state):
        counts, certs, leaves, closed = state
        number = counts[role] + 1
        target = plan["targets"][role]
        require(closed is None and now < utc(plan["expires"]) and number <= target["count"]
                and pin(public) == target["spki"], "closed, expired or exhausted installation")
        if role == "issuer":
            require("root" in certs and certs["root"] == chain, "wrong first root")
        if role == "CP":
            require("issuer" in certs and chain == [certs["issuer"], certs["root"]]
                    and founding["epoch"] == plan["epoch"] and founding["use01b"]["leaves"] == leaves,
                    "temporary control history differs")
        name = f"{role}-{number}"
        write_both(homes, name, entry(plan, role, number))
        cert = make()
        check_cert(plan, role, cert, certs)
        der = cert.public_bytes(serialization.Encoding.DER)
        require(digest(der) not in leaves, "reused temporary control leaf")
        write_both(homes, name + ".der", der)
        return cert
