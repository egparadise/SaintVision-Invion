"""Regular renewal only. PC3 owns the request, PC5 confirms it and PC2 issues leaves.

The trust directory is installed independently. Never provision current.sha256
from the packet received for signature. A spent but unfinished operation is
terminal: obtain a fresh request and fresh approvals.
"""
import argparse
from base64 import b64decode
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
import os
from pathlib import Path
import sys
import time

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/lan"))
from lan_pki import csr_public_key, fingerprint, pem
from node_bootstrap_issuance import pin, read, secure
from node_fleet_preflight import budget
from node_issuance_authority import append, parse, sign, stamp, unlock, verify
from node_overlap_authorization import utc, uuid_text, verify_votes
from node_overlap_recovery import canonical
from node_requester_identity import verify_request
from node_transition_approval import HEX, NODE, TRUST, digest, require

if os.name == "nt":
    from node_bootstrap_windows import TRUST

PURPOSE = "saintvision/regular-leaf-renewal/v1"
SOURCE = (PURPOSE + "/source\0").encode()
CONFIRM = (PURPOSE + "/confirm\0").encode()
ONE, TWO = "single-operator", "independent-two"
PEM = serialization.Encoding.PEM


def now():
    return datetime.now(timezone.utc)


def serials(body):
    # The source signature is detached. Only the serial map is excluded from the body.
    raw = canonical({k: v for k, v in body.items() if k != "serials"})
    values = {slot: digest(canonical([PURPOSE+"/serial", digest(raw), slot]))[:39]
              for slot in ["CP", *body["nodes"]]}
    require(len(set(values.values())) == len(values) and all(int(v, 16) for v in values.values()),
            "invalid serials")
    return values


def chain(raw, at):
    issuer, root = x509.load_pem_x509_certificates(raw)
    require(raw == pem(issuer)+pem(root) and issuer.issuer == root.subject and root.issuer == root.subject,
            "wrong chain order or encoding")
    for cert, depth in ((issuer, 0), (root, 1)):
        pin(cert.public_key())
        root.public_key().verify(cert.signature, cert.tbs_certificate_bytes)
        usage = cert.extensions.get_extension_for_class(x509.KeyUsage)
        require(usage.critical and usage.value.key_cert_sign and not usage.value.digital_signature,
                "certificate issuer usage required")
        require(cert.extensions.get_extension_for_class(x509.BasicConstraints).value ==
                x509.BasicConstraints(ca=True, path_length=depth)
                and cert.not_valid_before_utc <= at < cert.not_valid_after_utc, "invalid chain")
    return issuer


def identity(body, slot):
    tenant = body["tenant"]
    part = "control-plane" if slot == "CP" else "node/"+slot
    uri = f"spiffe://saintvision.ai/tenant/{tenant}/{part}/epoch/{body['epoch']}"
    names = [x509.UniformResourceIdentifier(uri)]
    if slot != "CP":
        names.append(x509.IPAddress(IPv4Address(body["nodes"][slot]["address"])))
    usage = ExtendedKeyUsageOID.CLIENT_AUTH if slot == "CP" else ExtendedKeyUsageOID.SERVER_AUTH
    return x509.SubjectAlternativeName(names), x509.ExtendedKeyUsage([usage])


def verify_leaf(body, slot, raw, issuer, at):
    cert = x509.load_pem_x509_certificate(raw)
    issuer.public_key().verify(cert.signature, cert.tbs_certificate_bytes)
    names, usage = identity(body, slot)
    require(pem(cert) == raw and cert.issuer == issuer.subject and cert.not_valid_before_utc <= at < cert.not_valid_after_utc
            and not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            and cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value == names
            and cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value == usage,
            "leaf scope, usage or validity differs")
    pin(cert.public_key())
    return cert


def inventory(body):
    return digest(canonical({k: body[k] for k in ("tenant", "epoch", "approvalMode", "approvalModeVersion",
                                                  "caDigest", "control", "nodes")}))


def validate(raw, ca, at):
    packet = parse(raw)
    require(set(packet) == {"request", "source"}, "unexpected request packet")
    b = packet["request"]
    require(set(b) == set("purpose tenant epoch operation approvalMode approvalModeVersion requester control "
                          "nodes caDigest created expires leafSeconds overlapSeconds safetyHours serials".split())
            and b["purpose"] == PURPOSE and uuid_text(b["operation"]).version == 4, "wrong renewal purpose")
    uuid_text(b["tenant"])
    uuid_text(b["epoch"])
    require(b["approvalMode"] in (ONE, TWO) and type(b["approvalModeVersion"]) is int
            and b["approvalModeVersion"] >= int(b["approvalMode"] == ONE), "wrong approval mode")
    if b["approvalMode"] == TWO:
        uuid_text(b["requester"])
    else:
        require(b["requester"] is None, "unexpected requester")
    require(digest(ca) == b["caDigest"] and 2 <= len(b["nodes"]) <= 5 and
            all(NODE.fullmatch(k) for k in b["nodes"]) and b["serials"] == serials(b), "chain or roster differs")
    issuer = chain(ca, at)
    created, expires = utc(b["created"]), utc(b["expires"])
    require(created.microsecond == 0 and created <= at < expires <= created+timedelta(hours=4)
            and all(type(b[k]) is int for k in ("leafSeconds", "overlapSeconds", "safetyHours"))
            and 1 <= b["safetyHours"] <= 168
            and budget(len(b["nodes"]), len(b["nodes"]), initial=True) < b["overlapSeconds"] <= 21600
            and b["overlapSeconds"] < b["leafSeconds"] <= 518400, "invalid renewal window")
    current = {"CP": verify_leaf(b, "CP", b["control"].encode("ascii"), issuer, at)}
    current["CP"].public_key().verify(b64decode(packet["source"], validate=True), SOURCE+canonical(b))
    for slot, row in b["nodes"].items():
        require(set(row) == {"address", "csr", "current", "channel", "policy", "policyVersion"}
                and HEX.fullmatch(row["policy"]) and type(row["policyVersion"]) is int and row["policyVersion"] > 0
                and type(row["channel"]) is int and row["channel"] > 0, "invalid renewal target")
        cert = verify_leaf(b, slot, row["current"].encode("ascii"), issuer, at)
        csr = b64decode(row["csr"], validate=True)
        require(pin(csr_public_key(csr, slot)) == pin(cert.public_key())
                and x509.load_pem_x509_csr(csr).public_bytes(PEM) == csr, "CSR differs from current key")
        require(min(cert.not_valid_after_utc, current["CP"].not_valid_after_utc)
                <= created+timedelta(hours=b["safetyHours"]), "not in safety window")
        current[slot] = cert
    old = {c.serial_number for c in current.values()}
    require(len(old) == len(current) and old.isdisjoint(int(s, 16) for s in b["serials"].values())
            and len({pin(c.public_key()) for c in current.values()} | {pin(issuer.public_key())}) == len(current)+1
            and min(c.not_valid_after_utc for c in current.values()) > at+timedelta(seconds=b["overlapSeconds"]),
            "serial collision, duplicate key or inadequate overlap")
    return b, issuer, current


def timing(b, issuer, issued):
    start = issued - timedelta(minutes=5)
    end = min(issued + timedelta(seconds=b["leafSeconds"]), start + timedelta(days=6), issuer.not_valid_after_utc)
    require(end > issued + timedelta(seconds=b["overlapSeconds"]), "issuer expires during overlap")
    return start, end


def profile(b, slot, key, issuer):
    names, usage = identity(b, slot)
    return [(x509.BasicConstraints(ca=False, path_length=None), True),
            (x509.KeyUsage(True, False, False, False, False, False, False, None, None), True),
            (usage, False), (x509.SubjectKeyIdentifier.from_public_key(key), False),
            (x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer.public_key()), False), (names, False)]


SUBJECT = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SaintVision LAN peer")])


def issue(b, slot, key, issuer, private, issued):
    start, end = timing(b, issuer, issued)
    builder = (x509.CertificateBuilder().subject_name(SUBJECT).issuer_name(issuer.subject).public_key(key)
               .serial_number(int(b["serials"][slot], 16)).not_valid_before(start).not_valid_after(end))
    for extension, critical in profile(b, slot, key, issuer):
        builder = builder.add_extension(extension, critical)
    return pem(builder.sign(private, None)).decode("ascii")


def check_result(raw, response, ca, at):
    b, issuer, current = validate(raw, ca, at)
    result = parse(response)
    require(set(result) == {"requestHash", "leaves"} and result["requestHash"] == digest(raw)
            and set(result["leaves"]) == set(current), "wrong response or cohort")
    issued = None
    leaves = {}
    for slot, old in current.items():
        cert = verify_leaf(b, slot, result["leaves"][slot].encode("ascii"), issuer, at)
        issued = issued or cert.not_valid_before_utc + timedelta(minutes=5)
        require(utc(b["created"]) <= issued <= at and issued < utc(b["expires"])
                and cert.not_valid_after_utc > at + timedelta(seconds=b["overlapSeconds"])
                and timing(b, issuer, issued) == (cert.not_valid_before_utc, cert.not_valid_after_utc)
                and cert.subject == SUBJECT and cert.serial_number == int(b["serials"][slot], 16)
                and pin(cert.public_key()) == pin(old.public_key())
                and [(x.oid, x.value.public_bytes(), x.critical) for x in cert.extensions] ==
                [(v.oid, v.public_bytes(), critical) for v, critical in profile(b, slot, old.public_key(), issuer)],
                "returned leaf differs from approved request")
        leaves[slot] = cert
    return issuer, leaves


def read_local(trust, raw):
    tenant = parse(raw)["request"]["tenant"]
    uuid_text(tenant)
    home = secure(trust / "issuance" / "regular" / tenant)
    ca = read(home / "ca.pem")
    b, issuer, current = validate(raw, ca, now())
    require(read(home / "current.sha256").decode("ascii").strip() == inventory(b),
            "independent current roster pin differs")
    return home, ca, b, issuer, current


def confirmation(b, raw, confirmed):
    return dict(purpose=PURPOSE+"/confirm", approvalMode=b["approvalMode"],
                confirmedAt=stamp(confirmed),
                approvalModeVersion=b["approvalModeVersion"], requestHash=digest(raw),
                operation=b["operation"], serials=b["serials"])


def verify_approval(trust, b, raw, proof, current, issuer):
    evidence = parse(proof)
    if b["approvalMode"] == ONE:
        confirmed = utc(evidence["confirmation"]["confirmedAt"])
        require(set(evidence) == {"confirmation", "signature"}
                and utc(b["created"])+timedelta(seconds=60) <= confirmed <= now()
                and confirmed < utc(b["expires"])
                and canonical(evidence["confirmation"]) == canonical(confirmation(b, raw, confirmed)),
                "wrong confirmation")
        people = {verify(trust, "bootstrap", evidence["signature"], CONFIRM + canonical(evidence["confirmation"]))}
    else:
        require(set(evidence) == {"requester", "approvals"}, "two independent approvals required")
        person = verify_request(trust, PURPOSE, raw, b["requester"], evidence["requester"])
        people = verify_votes(b, raw, evidence["approvals"], trust, domain=PURPOSE+"/approve") | {person}
        require(len(people) == 3, "requester and approvals must be independent")
    require(people.isdisjoint({pin(c.public_key()) for c in current.values()} | {pin(issuer.public_key())}),
            "approval key reused for a device or CA")


def confirm(trust, raw, key_path):
    home, ca, b, issuer, current = read_local(trust, raw)
    require(b["approvalMode"] == ONE and sys.stdin.isatty(), "single operator terminal required")
    spent = home / ("confirm-"+b["operation"])
    require(not spent.exists(), "already confirmed or interrupted")
    # Display only parsed, bounded fields. Never print file contents or private material.
    print("Single operator renewal", b["tenant"], b["epoch"], b["operation"], b["approvalModeVersion"])
    print("Request SHA256", digest(raw), "CA SHA256", b["caDigest"])
    print("Leaf seconds", b["leafSeconds"], "Overlap seconds", b["overlapSeconds"], "Expires", b["expires"])
    for slot, leaf in current.items():
        print(slot, "current", fingerprint(leaf), "SPKI", pin(leaf.public_key()), "serial", b["serials"][slot])
        if slot != "CP":
            node = b["nodes"][slot]
            print("IP", node["address"], "channel", node["channel"], "policy", node["policyVersion"])
    print("Wait 60 seconds before confirming.", flush=True)
    start = time.monotonic()
    time.sleep(60)
    while time.monotonic()-start < 60:
        time.sleep(0.05)
    require(input("Retype request SHA256: ") == digest(raw), "not confirmed")
    owner = unlock(key_path)
    read_local(trust, raw)
    answer = confirmation(b, raw, now())
    append(spent, canonical(answer))
    proof = canonical(dict(confirmation=answer, signature=sign(CONFIRM, answer, owner)))
    verify_approval(trust, b, raw, proof, current, issuer)
    append(home / (spent.name+".ack"), proof)
    return proof


def authorize(trust, raw, proof, key_path):
    home, ca, b, issuer, current = read_local(trust, raw)
    verify_approval(trust, b, raw, proof, current, issuer)
    spent = home / ("issue-"+b["operation"])
    record = canonical(dict(requestHash=digest(raw), approvalHash=digest(proof), approvalMode=b["approvalMode"],
                            approvalModeVersion=b["approvalModeVersion"], serials=b["serials"]))
    result = home / (spent.name+".result")
    done = home / (spent.name+".done")
    if spent.exists():
        require(read(spent) == record and done.exists(), "spent or incomplete issuance; fresh approval required")
        response = read(result)
        require(read(done) == canonical(dict(record=digest(record), response=digest(response))),
                "incomplete issuance result")
        check_result(raw, response, ca, now())
        return response
    append(spent, record)
    for number in sorted(b["serials"].values()):
        append(home / ("serial-"+pin(issuer.public_key())+"-"+number), record)
    key = unlock(key_path)
    require(pin(key.public_key()) == pin(issuer.public_key()), "wrong issuing key")
    read_local(trust, raw)
    issued = now().replace(microsecond=0)
    validate(raw, ca, issued)
    leaves = {s: issue(b, s, c.public_key(), issuer, key, issued) for s, c in current.items()}
    response = canonical(dict(requestHash=digest(raw), leaves=leaves))
    check_result(raw, response, ca, now())
    append(result, response)
    append(done, canonical(dict(record=digest(record), response=digest(response))))
    return response


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("confirm", "sign"):
        command = commands.add_parser(name)
        command.add_argument("--request", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        if name == "sign":
            command.add_argument("--approval", type=Path, required=True)
            command.add_argument("--ca-key", type=Path, required=True)
        else:
            command.add_argument("--owner-key", type=Path, required=True)
    args = parser.parse_args()
    try:
        raw = read(args.request)
        require(not args.output.exists(), "output already exists")
        secure(args.output.parent)
        if args.action == "confirm":
            out = confirm(TRUST, raw, args.owner_key)
        else:
            out = authorize(TRUST, raw, read(args.approval), args.ca_key)
        append(args.output, out)
        print("Renewal", args.action, "complete. SHA256", digest(out))
    except Exception as error:
        raise SystemExit("Renewal stopped (" + type(error).__name__ + "). Check the local spent record.") from None


if __name__ == "__main__":
    main()
