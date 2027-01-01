"""First issuance by public request/acknowledgement files, never a shared filesystem."""
from base64 import b64decode, b64encode
from datetime import datetime, timedelta, timezone
import secrets
import sys

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from node_bootstrap_issuance import LIMITS, check_cert, installation, locked, pin, read
from node_issuance_authority import append, parse, sign, stamp, verify
from node_overlap_authorization import utc, uuid_text
from node_overlap_recovery import canonical
from node_transition_approval import HEX, digest, require

ACK = b"saintvision/bootstrap-witness/v1\0"
SEAL = b"saintvision/bootstrap-issuer-close/v1\0"
BASE = {"installation.json", "installation.sha256", "installation.sig", "bootstrap.spki-sha256"}
CLOSE = "close"


def clock():
    return datetime.now(timezone.utc)


def request(plan, history, slot, operation, nonce, expires):
    previous = digest(canonical(history))
    target = plan["targets"]["issuer" if slot == CLOSE else slot]
    return dict(purpose="saintvision/bootstrap-reservation/v1", tenant=plan["tenant"], epoch=plan["epoch"],
                planId=plan["planId"], planSha256=digest(canonical(plan)), operation=operation,
                slot=slot, number=1 + sum(r["request"]["slot"] == slot for r in history),
                previous=previous, spki=target["spki"], nonce=nonce, expires=expires)


def validate(plan, history, req, certs):
    slot = req["slot"]
    require(slot in (*LIMITS, CLOSE) and HEX.fullmatch(req["nonce"])
            and uuid_text(req["operation"]).version == 4, "invalid bootstrap request")
    expected = request(plan, history, slot, req["operation"], req["nonce"], req["expires"])
    require(canonical(req) == canonical(expected), "wrong request scope or previous state")
    if slot != "CP":
        require(req["operation"] == plan["planId"], "unexpected installation operation")
    else:
        require(req["operation"] != plan["planId"] and all(
            row["request"]["operation"] != req["operation"] for row in history), "reused CP operation")
    if slot == CLOSE:
        require(set(certs) == set(LIMITS), "actual bootstrap certificates required")
    else:
        require(req["number"] <= plan["targets"][slot]["count"]
                and utc(req["expires"]) <= utc(plan["expires"]), "exhausted or overlong authorization")
        require(slot == "root" or (slot == "issuer" and "root" in certs)
                or (slot == "CP" and "issuer" in certs), "missing predecessor")
    utc(req["expires"])


def replay(trust, plan, history):
    require(isinstance(history, list) and len(history) <= 5, "invalid bootstrap history")
    certs, leaves = {}, []
    for index, row in enumerate(history):
        require(set(row) == {"request", "ack", "result"}, "invalid history row")
        req = row["request"]
        validate(plan, history[:index], req, certs)
        verify(trust, "bootstrap", row["ack"], ACK + canonical(req))
        slot = req["slot"]
        require(slot != CLOSE, "already closed")
        result = row["result"]
        if result == "spent":
            continue
        der = b64decode(result, validate=True)
        cert = x509.load_der_x509_certificate(der)
        require(cert.public_bytes(serialization.Encoding.DER) == der, "unexpected certificate encoding")
        check_cert(plan, slot, cert, certs)
        certs[slot] = cert
        if slot == "CP":
            require(digest(der) not in leaves, "duplicate bootstrap certificate")
            leaves.append(digest(der))
    return certs, leaves


def local_state(home, *, pending=None):
    """Only a pending close can continue in another process."""
    names = {p.name for p in home.iterdir()} - BASE
    if pending is not None:
        index, request_raw, answer = pending
        for suffix, expected in (("request", request_raw), ("ack", answer)):
            name = f"{index}.{suffix}"
            require(name in names and read(home / name) == expected, "lost or changed pending record")
            names.remove(name)
    history = []
    while names:
        n = str(len(history))
        require(n + ".request" in names, "lost reservation")
        req = parse(read(home / (n + ".request")))
        names.remove(n + ".request")
        require("slot" in req, "missing reservation slot")
        if req["slot"] == CLOSE:
            require(names <= {n + ".ack", "closure.json"}, "invalid close state")
            return history, req
        required = {n + ".ack", n + ".used", n + ".result"}
        require(required <= names, "unresolved or lost issuance record")
        names -= required
        ack = read(home / (n + ".ack")).decode()
        require(read(home / (n + ".used")) == canonical(dict(request=req, ack=ack)), "changed use record")
        result = parse(read(home / (n + ".result")))
        require(set(result) == {"result"}, "wrong result")
        history.append(dict(request=req, ack=ack, result=result["result"]))
    return history, None


def acknowledge(trust, tenant, packet, key):
    """PC5. Keep the exact prior requests and replies, including the closing history."""
    with locked(trust, tenant) as (home, plan, owner):
        require(pin(key.public_key()) == owner and set(packet) == {"history", "request"}, "wrong witness")
        history, req = packet["history"], packet["request"]
        certs, _ = replay(trust, plan, history)
        validate(plan, history, req, certs)
        expected = {}
        for i, row in enumerate(history):
            expected[f"{i}.packet"] = canonical(dict(history=history[:i], request=row["request"]))
            expected[f"{i}.ack"] = row["ack"].encode()
        n = str(len(history))
        name = n + ".packet"
        answer = n + ".ack"
        files = {p.name: read(p) for p in home.iterdir() if p.name not in BASE}
        require({k: v for k, v in files.items() if k not in (name, answer)} == expected,
                "witness history is missing or differs")
        raw = canonical(packet)
        if name in files:
            require(files[name] == raw, "different pending request")
            require(answer in files, "lost or unfinished witness response")
            signature = files[answer].decode()
            verify(trust, "bootstrap", signature, ACK + canonical(req))
            return signature
        else:
            require(answer not in files and clock() < utc(req["expires"]), "expired or missing request")
            append(home / name, raw)
        require(clock() < utc(req["expires"]), "expired witness request")
        signature = sign(ACK, req, key)
        append(home / answer, signature.encode())
        return signature


def exchange(home, packet):
    """Hold the same process and lock while the operator carries the two public files."""
    base = home.parent.parent / "exchange"
    stem = packet["request"]["nonce"]
    out = base / (stem + ".json")
    if not out.exists():
        append(out, canonical(packet))
    require(read(out) == canonical(packet) and sys.stdin.isatty(), "interactive file exchange required")
    print("Public request:", out.name, "SHA256", digest(canonical(packet)), flush=True)
    reply = base / (stem + ".ack")
    while True:
        input("Return the matching .ack to exchange, then press Enter: ")
        if reply.exists():
            return read(reply).decode()


def consent(trust, home, history, req):
    path = home / f"{len(history)}.ack"
    ack = read(path).decode() if path.exists() else exchange(home, dict(history=history, request=req))
    verify(trust, "bootstrap", ack, ACK + canonical(req))
    if not path.exists():
        append(path, ack.encode())
    require(read(path) == ack.encode(), "conflicting witness response")
    return ack


def issue_reserved(trust, home, plan, role, public, now, make, chain, founding):
    history, closing = local_state(home)
    require(closing is None, "closed for issuance")
    certs, leaves = replay(trust, plan, history)
    require(pin(public) == plan["targets"][role]["spki"] and now < utc(plan["expires"]),
            "wrong or expired bootstrap key")
    operation, end = plan["planId"], utc(plan["expires"])
    if role == "issuer":
        require(certs.get("root") == chain, "wrong root")
    if role == "CP":
        require(chain == [certs.get("issuer"), certs.get("root")] and founding["epoch"] == plan["epoch"]
                and founding["use01b"]["leaves"] == leaves, "temporary control history differs")
        operation, end = founding["operation"], min(utc(founding["expires"]), end)
    req = request(plan, history, role, operation, secrets.token_hex(32), stamp(end))
    validate(plan, history, req, certs)
    n = len(history)
    append(home / f"{n}.request", canonical(req))
    ack = consent(trust, home, history, req)
    _, current, _ = installation(trust, plan["tenant"])
    prior, closing = local_state(home, pending=(n, canonical(req), ack.encode()))
    require(closing is None and canonical(prior) == canonical(history)
            and canonical(current) == canonical(plan) and clock() < end, "expired or changed reservation")
    append(home / f"{n}.used", canonical(dict(request=req, ack=ack)))
    try:
        cert = make()
        check_cert(plan, role, cert, certs)
        der = cert.public_bytes(serialization.Encoding.DER)
        require(digest(der) not in leaves, "reused temporary control leaf")
    except BaseException:
        append(home / f"{n}.result", canonical(dict(result="spent")))
        raise
    append(home / f"{n}.result", canonical(dict(result=b64encode(der).decode())))
    return cert


def seal(trust, tenant, key):
    with locked(trust, tenant) as (home, plan, _):
        history, req = local_state(home)
        certs, _ = replay(trust, plan, history)
        require(pin(key.public_key()) == plan["targets"]["issuer"]["spki"], "wrong closure key")
        if req is None:
            req = request(plan, history, CLOSE, plan["planId"], secrets.token_hex(32),
                          stamp(clock() + timedelta(hours=24)))
            validate(plan, history, req, certs)
            append(home / f"{len(history)}.request", canonical(req))
        validate(plan, history, req, certs)
        ack = consent(trust, home, history, req)
        require(local_state(home) == (history, req)
                and canonical(installation(trust, tenant)[1]) == canonical(plan), "closure inputs changed")
        body = dict(history=history, request=req, ack=ack)
        path = home / "closure.json"
        if not path.exists():
            require(clock() < utc(req["expires"]), "expired closure")
            append(path, canonical(dict(body=body, signature=sign(SEAL, body, key))))
        require(parse(read(path))["body"] == body, "closure differs")
        return read(path)


def verify_closure(trust, tenant):
    home, plan, _ = installation(trust, tenant)
    raw = read(home / "closure.json")
    obj = parse(raw)
    body = obj["body"]
    require(set(obj) == {"body", "signature"} and set(body) == {"history", "request", "ack"},
            "wrong closure package")
    certs, _ = replay(trust, plan, body["history"])
    req = body["request"]
    require(req["slot"] == CLOSE, "closure required")
    validate(plan, body["history"], req, certs)
    verify(trust, "bootstrap", body["ack"], ACK + canonical(req))
    certs["issuer"].public_key().verify(b64decode(obj["signature"], validate=True), SEAL + canonical(body))
    return plan, digest(raw)
