"""Private, detached operator authorization for a bounded node trust transition."""
import hashlib
import os
import stat
import json
import re
from urllib.parse import urlsplit
from ipaddress import IPv4Address
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

TRUST = Path("/etc/saintvision/node-transition-approval")
PURPOSE = "saintvision/node-trust-transition/v1"
DOMAIN = PURPOSE.encode() + b"\x00"
HEX = re.compile(r"[0-9a-f]{64}\Z")
NODE = re.compile(r"nod_[0-9A-HJKMNP-TV-Z]{26}\Z")
KEYS = {"purpose", "operation", "tenant", "epoch", "expires", "oldChain", "newChain",
        "oldControl", "newControl", "batch", "nodes", "enrollments", "executables", "policySigner","deviceFiles"}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def secure(path):
    require(os.name == "posix" and path.is_absolute(), "installed Linux operator files required")
    for parent in (path,*path.parents):
        info = parent.lstat()
        require(info.st_uid == 0 and not stat.S_ISLNK(info.st_mode) and not info.st_mode & 0o022,
                "operator files require a root-owned protected path")
    return path


def unique(pairs):
    obj = {}
    for k, v in pairs:
        require(k not in obj, "duplicate field")
        obj[k] = v
    return obj


def read_approval(raw, signature, *, trust=TRUST, now=None):
    """trust is supplied by the installed verifier, never parsed from network or manifest."""
    require(len(raw) <= 65536, "oversized approval")
    key = serialization.load_pem_public_key((trust/"operator.pub").read_bytes())
    require(isinstance(key, Ed25519PublicKey), "unexpected operator key")
    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    pin = (trust/"operator.spki-sha256").read_text("ascii").strip()
    require(HEX.fullmatch(pin) and digest(spki) == pin, "installed key differs from verified pin")
    key.verify(signature, DOMAIN + raw)
    doc = json.loads(raw, object_pairs_hook=unique)
    require(set(doc) in (KEYS, KEYS | {"succession"}) and doc["purpose"] == PURPOSE, "unexpected authorization purpose")
    for name in ("operation","epoch","tenant"):
        require(str(UUID(doc[name])) == doc[name], "invalid identifier")
    require(UUID(doc["operation"]).version == 4, "operation must be a fresh UUID")
    expires = datetime.fromisoformat(doc["expires"].replace("Z","+00:00"))
    require(expires.tzinfo == timezone.utc and (now or datetime.now(timezone.utc)) < expires, "expired approval")
    for name in ("oldChain","newChain","oldControl","newControl","batch","policySigner"):
        require(HEX.fullmatch(doc[name]), "invalid digest")
    require(doc["oldChain"] != doc["newChain"] and doc["oldControl"] != doc["newControl"], "unchanged authority")
    roles = {"cp","node2","node3","node4","node1","node5"}
    require(set(doc["executables"]) == roles and all(HEX.fullmatch(x) for x in doc["executables"].values()), "executable pins")
    require(set(doc["nodes"]) == {"node2","node3","node4"}, "rotation scope")
    ids, pins = set(), set()
    for row in doc["nodes"].values():
        require(set(row) == {"id","before","after","version","nextVersion","floor","nextPolicy","policy"}, "rotation fields")
        require(NODE.fullmatch(row["id"]) and row["id"] not in ids, "duplicate node")
        ids.add(row["id"])
        require(HEX.fullmatch(row["policy"]), "invalid policy digest")
        for name in ("before","after"):
            require(HEX.fullmatch(row[name]) and row[name] not in pins, "duplicate leaf")
            pins.add(row[name])
        require(all(type(row[k]) is int and row[k]>0 for k in ("version","nextVersion","floor","nextPolicy")), "invalid versions")
        require(row["nextVersion"]==row["version"]+1 and row["nextPolicy"]>row["floor"], "regressive version")
    require(set(doc["enrollments"]) == {"node1","node5"}, "enrollment scope")
    require(set(doc["deviceFiles"])==roles-{"cp"},"device path roles")
    for layout in doc["deviceFiles"].values():
        fields = {"directory", "ca", "leaf", "policy"}
        if "policyDirectory" in layout:
            require(layout == {"directory": "/config", "ca": "client-ca.pem", "leaf": "node-cert.pem",
                               "policyDirectory": "/state", "policy": "peer-policy.json"},
                    "unsupported split policy layout")
            fields.add("policyDirectory")
        require(set(layout)==fields and isinstance(layout["directory"],str)
                and re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+",layout["directory"]),
                "invalid installed configuration directory")
        names=[layout[k] for k in ("ca","leaf","policy")]
        require(len(set(names))==3 and all(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*",n) for n in names),
                "invalid installed configuration paths")
    reservations = set()
    for row in doc["enrollments"].values():
        require(set(row)=={"id","csr","leaf","endpoint","before","version","nextVersion"} and NODE.fullmatch(row["id"]) and row["id"] not in ids, "reservation")
        deferred = row["csr"] is None and row["leaf"] is None
        if not deferred:
            require(isinstance(row["csr"], str) and HEX.fullmatch(row["csr"])
                    and isinstance(row["leaf"], str) and HEX.fullmatch(row["leaf"])
                    and row["leaf"] not in pins, "initial identity")
        ids.add(row["id"])
        if not deferred:
            pins.add(row["leaf"])
        require(row["before"] is None and type(row["version"]) is int and row["version"]==0
                and type(row["nextVersion"]) is int and row["nextVersion"]==1, "initial channel versions")
        endpoint = urlsplit(row["endpoint"])
        host = str(IPv4Address(endpoint.hostname))
        require(endpoint.port and row["endpoint"] == f"https://{host}:{endpoint.port}", "invalid enrollment origin")
        require(host not in reservations and (deferred or row["csr"] not in reservations), "reservation collision")
        reservations.update((host,row["csr"]))
    require(doc["policySigner"] != pin, "operator key reused as policy signer")
    if "succession" in doc:
        previous = doc["succession"]
        require(set(previous) == {"operation", "approval", "checkpoint"}
                and str(UUID(previous["operation"])) == previous["operation"]
                and previous["operation"] != doc["operation"] and HEX.fullmatch(previous["approval"])
                and isinstance(previous["checkpoint"], dict), "invalid succession binding")
    return doc
