"""Carry one first-finalization permit to the operator key on another PC and back.

The backup custodian keeps its CP measurement, backups and issuance lock while it waits.
The signature returns encrypted to a key that exists only in that waiting process. A
signature whose final checks never ran is therefore unreadable, even to its holder, and a
custodian that stopped halfway just asks again with a new request.
"""
import argparse
from base64 import b64decode, b64encode
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import node_finalization_release as release
from node_transition_approval import HEX, digest, require, unique

REQUEST = "saintvision/first-release-sign-request/v1"
RESPONSE = "saintvision/first-release-sign-response/v1"
LIMIT = 65536


class SignatureTimeout(ValueError):
    """Nobody signed before the permit's own deadline."""


def seal(request):
    return padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(),
                        label=digest(request).encode("ascii"))


def parse(raw, purpose, fields):
    require(len(raw) <= LIMIT, "oversized signing exchange")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(doc, dict) and release.canonical(doc) == raw and set(doc) == fields | {"purpose"}
            and doc["purpose"] == purpose, "unexpected signing exchange")
    return doc


def check_response(raw, request_digest):
    """The public shape of an answer, for the relay as well as for the waiting issue."""
    doc = parse(raw, RESPONSE, {"requestSHA256", "sealedSignature"})
    require(doc["requestSHA256"] == request_digest, "answer belongs to another request")
    sealed = b64decode(doc["sealedSignature"], validate=True)
    require(len(sealed) == 384, "unexpected sealed signature")
    return sealed


class RemoteSigner:
    """Stands in for the operator key. The caller still repeats every check after sign() returns."""

    def __init__(self, exchange, *, directory, publish, check):
        self.exchange, self.directory, self.publish, self.check = exchange, directory, publish, check

    def sign(self, payload):
        purpose, _, grant_raw = payload.partition(b"\0")
        grant = json.loads(grant_raw)
        require(purpose.decode("ascii") == grant["purpose"], "unexpected permit payload")
        reply = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        request = release.canonical(dict(purpose=REQUEST, grant=grant_raw.decode("ascii"),
            replyKey=reply.public_key().public_bytes(serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")))
        folder = self.directory(self.directory(self.exchange) / grant["nonce"])
        self.publish(folder / "request.json", request)
        # stdout stays reserved for the finished permit.
        print(json.dumps(dict(request=str(folder / "request.json"), requestSHA256=digest(request),
                              expires=grant["expires"])), file=sys.stderr, flush=True)
        answer = folder / "response.json"
        while datetime.now(timezone.utc) < datetime.fromisoformat(grant["expires"]):
            if answer.exists():
                raw = self.check(answer).read_bytes()
                # A copy still being written has no closing brace yet.
                if raw.endswith(b"}"):
                    return reply.decrypt(check_response(raw, digest(request)), seal(request))
            time.sleep(0.5)
        raise SignatureTimeout("no signature before the permit deadline")


def review(raw, expected):
    """Everything the signing PC can judge by itself. The operator compares the rest by eye."""
    require(HEX.fullmatch(expected) and digest(raw) == expected, "request digest from the backup PC differs")
    doc = parse(raw, REQUEST, {"grant", "replyKey"})
    grant_raw = doc["grant"].encode("ascii")
    grant = json.loads(grant_raw, object_pairs_hook=unique)
    require(isinstance(grant, dict) and release.canonical(grant) == grant_raw, "noncanonical permit")
    scope = {k: grant[k] for k in release.SCOPE}
    release.validate_scope(scope)
    release.check_terms(grant, scope)
    reply = serialization.load_pem_public_key(doc["replyKey"].encode("ascii"))
    require(isinstance(reply, rsa.RSAPublicKey) and reply.key_size == 3072, "unexpected reply key")
    return grant, grant_raw, reply


def sign(folder, expected):
    from node_bootstrap_windows import TRUST, secure as protected
    from node_writer_evidence import OPERATOR, exclusive, operator_key
    require(protected(folder).is_dir() and not folder.is_relative_to(TRUST / OPERATOR),
            "separate transfer directory required")
    source = folder / "request.json"
    raw = protected(source).read_bytes()
    grant, grant_raw, reply = review(raw, expected)
    ledger = TRUST / "first-release-signed"
    ledger.mkdir(exist_ok=True)
    spent = protected(ledger) / grant["nonce"]
    require(not spent.exists(), "this request was already signed")
    print(json.dumps(grant, sort_keys=True, ensure_ascii=True, indent=2))
    print("Request SHA256", expected)
    require(input("Confirm the displayed first finalization with SIGN: ") == "SIGN", "not confirmed")
    key = operator_key()
    require(protected(source).read_bytes() == raw, "request changed")
    review(raw, expected)
    # Spent before the key is used: an interrupted answer needs a new request, never a second signature.
    exclusive(spent, release.canonical(dict(requestSHA256=expected)))
    sealed = reply.encrypt(key.sign(grant["purpose"].encode("ascii") + b"\0" + grant_raw), seal(raw))
    exclusive(folder / "response.json", release.canonical(dict(
        purpose=RESPONSE, requestSHA256=expected, sealedSignature=b64encode(sealed).decode("ascii"))))
    protected(folder / "response.json")


def main():
    parser = argparse.ArgumentParser(description="Sign one first-finalization request on the operator's Windows PC.")
    parser.add_argument("--folder", type=Path, required=True, help="private folder holding request.json")
    parser.add_argument("--request-sha256", required=True, help="digest shown by the waiting backup PC")
    args = parser.parse_args()
    try:
        sign(args.folder, args.request_sha256)
    except Exception:
        print("First finalization signature refused; check the digest, deadline, folder and operator key. "
              "A request that expired or was already signed needs a new one from the backup PC.", file=sys.stderr)
        return 1
    print("sign OK", args.request_sha256)
    return 0


if __name__ == "__main__":
    sys.exit(main())
