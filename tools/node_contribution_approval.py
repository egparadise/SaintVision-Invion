"""Offline authorization of one measured contribution and its first channel.

Offline signers cannot read the current approval mode. PC3 checks it under the
tenant lock before new enrollment or activation. Existing signatures remain
verifiable for inspection, cancellation and rollback in either mode.
"""
import argparse
import json
from pathlib import Path
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.append(str(Path(__file__).resolve().parents[1] / "deploy/lan"))
from node_overlap_authorization import public_key, uuid_text, verify_votes
from node_signed_layout import canonical
from node_transition_approval import TRUST, digest, require, secure, unique

PURPOSE = "saintvision/contribution-enrollment/v1"
STAGE = PURPOSE + "/stage"
VOTE = PURPOSE + "/approve"
DOCUMENTS = ("layout", "host", "start")


class ContributionModeRefused(ValueError):
    """Only fixed, non-sensitive diagnostics are exposed by the enrollment CLI."""


def require_independent(cur, tenant):
    """PC3 only. Hold this transaction until the protected change ends."""
    try:
        cur.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        row = cur.execute("SELECT mode,version FROM inv.lock_approval_mode(%s)", (tenant,)).fetchone()
        mode, version = row["mode"], row["version"]
    except Exception as error:
        raise ContributionModeRefused("approval mode unavailable") from error
    if mode == "single-operator":
        raise ContributionModeRefused("single-operator does not allow new contribution enrollment or activation")
    if mode != "independent-two" or type(version) is not int or version < 0:
        raise ContributionModeRefused("approval mode unavailable")


def load(path):
    data = secure(path).read_bytes()
    value = json.loads(data, object_pairs_hook=unique)
    require(canonical(value) == data, "noncanonical record")
    return value


def proposal(path):
    plan = load(path)
    if plan["purpose"] == STAGE:
        require(uuid_text(plan["operation"]).version == 4 and set(plan) == {
            "purpose", "operation", "scope", "registration", "channel", "closure"}, "invalid stage")
        return plan
    require(plan["purpose"] == PURPOSE and uuid_text(plan["operation"]).version == 4,
            "wrong authorization")
    for name, expected in zip(DOCUMENTS, ("saintvision/node-nonroot-bind-layout/v1",
                                         "saintvision/node-fixed-host-target/v4",
                                         "saintvision/fixed-created-start/v2")):
        require(plan[name]["purpose"] == expected, "unexpected document")
    require(plan["host"]["layout"] == digest(canonical(plan["layout"]))
            and plan["start"]["host"] == digest(canonical(plan["host"]))
            and plan["operation"] == plan["start"]["operation"], "inconsistent document chain")
    return plan


def message(domain, value):
    return domain.encode("ascii") + b"\0" + canonical(value)


def documents(plan):
    require(plan["purpose"] in (STAGE, PURPOSE), "invalid permission")
    keys = () if plan["purpose"] == STAGE else DOCUMENTS
    return [("proposal", plan), *((k, plan[k]) for k in keys)]


def sign(plan, key, person=None):
    require(isinstance(key, Ed25519PrivateKey), "wrong key type")
    if person is not None:
        uuid_text(person)
        return {person: key.sign(message(VOTE, plan)).hex()}
    return {k: key.sign(message(doc["purpose"], doc)).hex()
            for k, doc in documents(plan)}


def verify(plan, issuer, approvals, trust=TRUST):
    key, pin = public_key(trust, "operator.pub", "operator.spki-sha256")
    person = secure(trust / "operator.person-id").read_text("ascii").strip()
    uuid_text(person)
    require(set(issuer) == {k for k, _ in documents(plan)}, "unexpected issuer fields")
    for name, doc in documents(plan):
        key.verify(bytes.fromhex(issuer[name]), message(doc["purpose"], doc))
    require(len(approvals) == 2 and all(len(v) == 1 for v in approvals), "two votes required")
    votes = {**approvals[0], **approvals[1]}
    pins = verify_votes({"requester": person}, canonical(plan), votes, trust, domain=VOTE)
    require(pin not in pins, "issuer cannot vote")


def verify_installed(root, grant):
    import os
    plan = proposal(root / "proposal.json")
    require(plan["host"]["workerRoot"] == str(root) and plan["start"] == grant
            and load(root / "decision.json") == dict(action="install", proposal=digest(canonical(plan)))
            and not os.path.lexists(root / "rollback.json"), "installation not admitted")
    verify(plan, load(root / "issuer.json"), [load(root / f"vote{i}.json") for i in (1, 2)])
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("issue", "approve"))
    for name in ("proposal", "key", "password", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--confirm", required=True)
    parser.add_argument("--person")
    args = parser.parse_args()
    try:
        plan = proposal(args.proposal)
        require(digest(canonical(plan)) == args.confirm and
                (args.action == "approve") == (args.person is not None), "wrong confirmation")
        key = serialization.load_pem_private_key(secure(args.key).read_bytes(),
                                                 secure(args.password).read_bytes())
        from node_created_start import record
        secure(args.output.parent)
        record(args.output, canonical(sign(plan, key, args.person)))
        return 0
    except Exception:
        print("authorization refused", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
