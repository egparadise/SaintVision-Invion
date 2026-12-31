"""Bounded one-node protocol. No credentials, command strings or client-selected paths."""
import json

from node_renewal_stop import Challenge, TTL, DOMAIN as RENEWAL, binding
from node_transition_approval import HEX, digest, require, unique
from node_contribution_approval import canonical, verify

DOMAIN = b"saintvision/contribution/host/v1\0"
LIMIT = 512 * 1024
FIELDS = ("tenant", "node", "epoch", "previousRoot", "workerRoot", "contribution", "owner")
ACTIONS = {"prepare", "install", "resume", "status", "check", "rollback", "cancel"}


def scope(site):
    return {k: site[k] for k in FIELDS}


def encode(kind, value):
    return DOMAIN + kind.encode("ascii") + b"\0" + canonical(value)


def signed(key, kind, body):
    return dict(body=body, signature=key.sign(encode(kind, body)).hex())


def checked(public, kind, doc):
    require(set(doc) == {"body", "signature"}, "invalid signed envelope")
    public.verify(bytes.fromhex(doc["signature"]), encode(kind, doc["body"]))
    return doc["body"]


def send(stream, doc):
    data = canonical(doc) + b"\n"
    require(len(data) <= LIMIT, "oversized frame")
    stream.write(data)
    stream.flush()


def receive(stream):
    data = stream.readline(LIMIT + 1)
    require(0 < len(data) <= LIMIT and data.endswith(b"\n"), "missing or oversized frame")
    doc = json.loads(data, object_pairs_hook=unique)
    require(type(doc) is dict and data == canonical(doc) + b"\n", "noncanonical frame")
    return doc


def votes(bundle):
    require(set(bundle) == {"proposal", "issuer", "votes"}, "unknown bundle field")
    plan = bundle["proposal"]
    verify(plan, bundle["issuer"], bundle["votes"])
    return plan


def check_plan(plan, stage):
    old, host = plan["previousHost"], plan["host"]
    scope_ = stage["scope"]
    require(plan["operation"] == stage["operation"] and plan["stage"] == digest(canonical(stage))
            and plan["registration"] == stage["registration"] and plan["channel"] == stage["channel"]
            and all(old[k] == scope_[k] for k in ("node", "epoch", "tenant"))
            and old["workerRoot"] == plan["previousRoot"] == scope_["previousRoot"]
            and host["workerRoot"] == scope_["workerRoot"]
            and old["container"] == stage["closure"]["previous"] == plan["start"]["previous"]
            and host == dict(old, layout=host["layout"], container=host["container"],
                             workerRoot=scope_["workerRoot"])
            and host["container"] == plan["start"]["container"] != old["container"]
            and all(plan["history"][k] == stage["closure"][k] for k in ("journal","retirement","attestation")),
            "different approved replacement")


def challenge_scope(stage, operation, target, proposal, session):
    site = stage["scope"]
    return binding(stage["operation"], site["tenant"], site["node"], site["epoch"],
                   stage["closure"]["retirement"], operation, target, proposal) | {"session": session}


class Control:
    """Use renewal's single-use clock checks, with a disjoint signature domain."""
    def __init__(self, public):
        self.public = public

    def verify(self, signature, message):
        require(message.startswith(RENEWAL), "unexpected challenge")
        self.public.verify(signature, DOMAIN + b"permit\0" + message[len(RENEWAL):])


def challenge(scope_):
    return Challenge(scope_, lambda nonce: nonce)


def issue(request, expected, key, now):
    nonce, started = request["nonce"], request["requestedAt"]
    body = dict(expected, nonce=nonce, requestedAt=started)
    require(HEX.fullmatch(nonce) and type(started) is int and -2 <= now - started < TTL - 2
            and canonical(request) == canonical(dict(body, floor=digest(canonical(body)))),
            "different or expired request")
    return signed(key, "permit", dict(request, issuedAt=now, expiresAt=now + TTL))


def receipt(plan):
    return dict(operation=plan["operation"], proposal=digest(canonical(plan)),
                container=plan["host"]["container"], channel=plan["channel"],
                attestation=plan["history"]["attestation"])
