"""Offline first-installation ledger. No discovery, automatic initialization or DB fallback."""
from contextlib import contextmanager
from datetime import timedelta
import os
import re

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.x509.oid import ExtendedKeyUsageOID

from node_issuance_authority import parse, verify
from node_overlap_authorization import utc, uuid_text
from node_overlap_recovery import canonical
from node_transition_approval import digest, HEX, require
if os.name == "nt":
    from node_bootstrap_windows import secure
else:
    from node_transition_approval import secure

DOMAIN = b"saintvision/first-installation/v1\0"
CP_DOMAIN = b"saintvision/first-control/v1\0"
FIELDS = set("purpose planId tenant epoch systemIdentifier database inventorySha256 backupSha256 targets expires".split())
LIMITS = {"root": 1, "issuer": 1, "CP": 3}


def pin(key):
    require(isinstance(key, Ed25519PublicKey), "Ed25519 key required")
    return digest(key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))


def location(trust, tenant):
    uuid_text(tenant)
    return secure(trust / "issuance" / "bootstrap" / tenant)


def read(path):
    require(secure(path).is_file() and path.stat().st_size <= 65536, "bounded regular evidence required")
    return path.read_bytes()


def installation(trust, tenant):
    home = location(trust, tenant)
    raw = read(home / "installation.json")
    plan = parse(raw)
    require(set(plan) == FIELDS and plan["purpose"] == DOMAIN[:-1].decode()
            and plan["tenant"] == tenant and uuid_text(plan["planId"]).version == 4
            and re.fullmatch("[1-9][0-9]{0,19}", plan["systemIdentifier"])
            and isinstance(plan["database"], str) and plan["database"]
            and HEX.fullmatch(plan["inventorySha256"]) and HEX.fullmatch(plan["backupSha256"]),
            "invalid installation scope")
    uuid_text(plan["epoch"])
    utc(plan["expires"])
    require(read(home / "installation.sha256").decode().strip() == digest(raw), "installation pin differs")
    signature = read(home / "installation.sig")
    owner = verify(trust, "bootstrap", signature.decode(), DOMAIN + raw)
    require(read(home / "bootstrap.spki-sha256").decode().strip() == owner,
            "independent owner pin differs")
    targets = plan["targets"]
    require(set(targets) == set(LIMITS), "unexpected bootstrap target")
    for role, maximum in LIMITS.items():
        target = targets[role]
        require(set(target) == {"spki", "count"} and HEX.fullmatch(target["spki"])
                and type(target["count"]) is int and 1 <= target["count"] <= maximum,
                "invalid target or quantity")
    require(len({owner, *(t["spki"] for t in targets.values())}) == 4, "bootstrap role collision")
    return home, plan, owner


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


@contextmanager
def locked(trust, tenant):
    home = location(trust, tenant)
    with secure(home / "installation.json").open("rb") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(65537)  # Lock beyond the bounded document, leaving its bytes readable.
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield installation(trust, tenant)


def issue_once(trust, tenant, role, public, now, make, *, chain=None, founding=None):
    from node_bootstrap_exchange import issue_reserved
    require(role in LIMITS, "unsupported bootstrap target")
    with locked(trust, tenant) as (home, plan, owner):
        return issue_reserved(trust, home, plan, role, public, now, make, chain, founding)
