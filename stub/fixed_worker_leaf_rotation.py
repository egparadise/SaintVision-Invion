"""Stand-in for the check of a finished finalize. The node's own signature and proposal are still required."""
import hashlib, json
from cryptography import x509


def verify_finalized_attestation(value, proposal, files):
    body = {k: v for k, v in value.items() if k != "nodeSignature"}
    if len(bytes.fromhex(body["observedNonce"])) != 16 or body != dict(observedNonce=body["observedNonce"], nodeId=json.loads(proposal)["nodeId"], proposal=hashlib.sha256(proposal).hexdigest(), finalized=True):
        raise ValueError("attestation differs")
    x509.load_pem_x509_certificate(files["node-cert.pem"]).public_key().verify(bytes.fromhex(value["nodeSignature"]), json.dumps(body, sort_keys=True, separators=(",", ":")).encode())
