"""Synthetic renewals signed with throwaway keys, in the file format of the product. No real value.
usage: fixture.py OUT SLOT   -> OUT/trust, OUT/plans/CASE/BATCH/..., OUT/cases.txt (case batch)"""
from base64 import b64encode
from datetime import timedelta
import json
from pathlib import Path
import shutil
import sys
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
import node_offline_renewal as r

SLOTS = ["node1", "node2", "node3", "node4", "node5"]
ID = dict(zip(SLOTS, ["nod_" + c * 26 for c in "12345"]))
NOW = r.now().replace(microsecond=0)
new = Ed25519PrivateKey.generate


def name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def authority(text, depth, parent=None):
    key = new()
    cert = (x509.CertificateBuilder().subject_name(name(text)).issuer_name(parent[1].subject if parent else name(text))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(NOW - timedelta(days=2)).not_valid_after(NOW + timedelta(days=30))
            .add_extension(x509.BasicConstraints(True, depth), True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), True)
            .sign(parent[0] if parent else key, None))
    return key, cert


ROOT = authority("trial root", 1)
CA_KEY, CA_CERT = authority("trial issuer", 0, ROOT)
CHAIN = r.pem(CA_CERT) + r.pem(ROOT[1])
CP, OWNER, KEYS = new(), new(), {slot: new() for slot in SLOTS}
TENANT, EPOCH = str(uuid4()), str(uuid4())


def old_leaf(b, slot, key, created):
    cert = (x509.CertificateBuilder().subject_name(r.SUBJECT).issuer_name(CA_CERT.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(created - timedelta(hours=20)).not_valid_after(created + timedelta(hours=24)))
    for ext, critical in r.profile(b, slot, key.public_key(), CA_CERT):
        cert = cert.add_extension(ext, critical)
    return r.pem(cert.sign(CA_KEY, None)).decode()


def renewal(created=None, life=3600 * 2, owner=OWNER, tenant=TENANT, epoch=EPOCH, address="10.0.0.", assembled=None, mode=r.ONE, slots=SLOTS, ids=ID, overlap=3600):
    """request -> confirmation -> leaves, all by the product's own functions."""
    created = created or NOW - timedelta(minutes=3)
    policy = {s: json.dumps({"version": 1, "node": ids[s]}).encode() for s in slots}
    b = dict(tenant=tenant, epoch=epoch, operation=str(uuid4()), purpose=r.PURPOSE, approvalMode=mode,
             approvalModeVersion=1, requester=None if mode == r.ONE else str(uuid4()), caDigest=r.digest(CHAIN), created=r.stamp(created),
             expires=r.stamp(created + timedelta(seconds=life)), leafSeconds=172800, overlapSeconds=overlap, safetyHours=48, nodes={})
    b["control"] = old_leaf(b, "CP", CP, created)
    for i, s in enumerate(slots, 1):
        csr = x509.CertificateSigningRequestBuilder().subject_name(name(ids[s])).sign(KEYS[s], None).public_bytes(ser.Encoding.PEM)
        row = b["nodes"][ids[s]] = dict(channel=1, address=address + str(i), policy=r.digest(policy[s]), policyVersion=1, csr=b64encode(csr).decode())
        row["current"] = old_leaf(b, ids[s], KEYS[s], created)
    b["serials"] = r.serials(b)
    raw = r.canonical(dict(request=b, source=r.sign(r.SOURCE, b, CP)))
    confirmed = created + timedelta(seconds=70)
    ack = r.confirmation(b, raw, confirmed)
    proof = r.canonical(dict(confirmation=ack, signature=r.sign(r.CONFIRM, ack, owner)))
    issued = confirmed + timedelta(seconds=5)
    _, _, current = r.validate(raw, CHAIN, issued)
    leaves = {s: r.issue(b, s, c.public_key(), CA_CERT, CA_KEY, issued) for s, c in current.items()}
    response = r.canonical(dict(requestHash=r.digest(raw), leaves=leaves))
    return dict(b=b, raw=raw, proof=proof, response=response, current=current, policy=policy, slots=slots, ids=ids, made=assembled or issued + timedelta(seconds=5))


def assemble(x, change=None):
    """batch.json and the five proposals exactly as prepare_leaf_rotation_batch writes them."""
    b, leaves = x["b"], r.parse(x["response"])["leaves"]
    fp = {s: r.fingerprint(x509.load_pem_x509_certificate(v.encode())) for s, v in leaves.items()}
    end = x["made"] + timedelta(seconds=b["overlapSeconds"])
    common = dict(tenantId=b["tenant"], recoveryEpoch=b["epoch"], currentControlCertificateSHA256=r.fingerprint(x["current"]["CP"]),
                  nextControlCertificateSHA256=fp["CP"], caBundleSHA256=b["caDigest"], createdAt=r.stamp(x["made"]),
                  overlapExpiresAt=r.stamp(end), certificateNotAfter=r.stamp(x["made"] + timedelta(seconds=b["leafSeconds"])))
    batch_id = r.digest(r.canonical([r.PURPOSE, r.digest(x["raw"]), r.digest(x["response"])]))[:32]
    nodes, rows = {}, []
    for s in x["slots"]:
        n = x["ids"][s]
        files = {"ca.pem": CHAIN, "node-cert.pem": leaves[n].encode(), "control-cert.pem": leaves["CP"].encode(),
                 "previous-node-cert.pem": b["nodes"][n]["current"].encode(), "previous-peer-policy.json": x["policy"][s],
                 **{k + ".json": r.canonical({"trial": k}) for k in ("peer-policy-overlap", "peer-policy-final", "peer-floor-observation")}}
        p = dict(common, schemaVersion="trial", rotationId=batch_id, nodeId=n, nodeIP=b["nodes"][n]["address"], currentChannelVersion=1,
                 targetChannelVersion=2, currentNodeCertificateSHA256=r.fingerprint(x["current"][n]), nextNodeCertificateSHA256=fp[n],
                 currentPeerPolicyVersion=1, currentPeerPolicySHA256=r.digest(x["policy"][s]), files={k: r.digest(v) for k, v in files.items()})
        if change:
            change(s, p, files)
        raw = (json.dumps(p, sort_keys=True, separators=(",", ":")) + "\n").encode()
        nodes[s] = (raw, p, files)
        rows.append(dict(nodeId=n, bundlePath="nodes/" + n, proposalDigest=r.digest(raw), currentChannelVersion=p["currentChannelVersion"],
                         targetChannelVersion=p["targetChannelVersion"], nextNodeCertificateSHA256=p["nextNodeCertificateSHA256"]))
    m = dict(common, schemaVersion="trial", batchId=batch_id, nodes=rows)
    return m, nodes


def first_plans(out, case, slot, x, m, nodes, live_first="/etc/saintvision/s14"):
    """The other layout: the first renewal has no stop relay plan."""
    raw = (json.dumps(m, sort_keys=True, separators=(",", ":")) + "\n").encode()
    batch = r.digest(raw)
    place(out, case, slot, x, m, nodes)
    home = out / "first" / case / batch
    files = {f"bundle/nodes/{ID[s]}/{f}": d for s in SLOTS for f, d in {**nodes[s][2], "rotation.json": nodes[s][0]}.items()}
    files["bundle/batch.json"] = raw
    for role, s in [("install", slot), *([("check", s) for s in SLOTS] if slot == "node3" else [])]:
        files[f"{s}/{role}/plan.json"] = json.dumps({"node": ID[s], "slot": s, "batch": batch, "bundle": f"{live_first}/{batch}/bundle",
                                                     "worker-root": "/srv/trial-worker"}).encode()
    for name_, data in files.items():
        path = home / name_
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def place(out, case, slot, x, m, nodes, live="/etc/saintvision/renewal-relay", proof=None, drop=None, swap=False):
    raw = (json.dumps(m, sort_keys=True, separators=(",", ":")) + "\n").encode()
    batch = r.digest(raw)
    home, real = out / "plans" / case / batch, f"{live}/{batch}"
    def put(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for file, data in {"request.json": x["raw"], "response.json": x["response"], "confirmation.json": proof or x["proof"], "batch.json": raw}.items():
        if file != drop:
            put(home / "approval" / file, data)
    for s in nodes:
        for file, data in {**nodes[s][2], "rotation.json": nodes[s][0]}.items():
            put(home / "public" / s / file, data)
    for action in ("install", "finalize"):
        source = {"node1": "node2", "node2": "node1", "node3": "node4", "node4": "node1"}[slot] if swap else slot
        if slot in nodes:
            put(home / action / slot / "worker" / "plan.json", json.dumps({
                "node": ID[slot], "bundle": f"{real}/public/{source}", "renewal-batch": f"{real}/approval/batch.json"}).encode())
        for s in nodes if slot == "node3" else ():
            put(home / action / s / "issue" / "plan.json", json.dumps({
                "node": x["ids"][s], "tenant": x["b"]["tenant"], "epoch": x["b"]["epoch"], "proposal": f"{real}/public/{s}/rotation.json",
                "node-cert": f"{real}/public/{s}/" + ("previous-node-cert.pem" if action == "install" else "node-cert.pem")}).encode())
    with (out / "cases.txt").open("a") as f:
        f.write(f"{case} {batch}\n")
    return batch


def main(out, slot, live="/etc/saintvision/renewal-relay"):
    trust = out / "trust"
    trust.mkdir(parents=True)
    (trust / "bootstrap.pub").write_bytes(OWNER.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    (trust / "bootstrap.spki-sha256").write_text(r.pin(OWNER.public_key()))
    (trust / "ca.pem").write_bytes(CHAIN)
    (trust / "scope.json").write_bytes(r.canonical(dict(tenant=TENANT, epoch=EPOCH, nodes=ID)))
    put = lambda case, x, change=None, **k: place(out, case, slot, x, *assemble(x, change), live=live, **k)
    good = renewal()
    m, nodes = assemble(good)
    # The product's own controller check must accept the same files.
    from node_renewal_exchange import match_batch
    issuer, leaves = r.check_result(good["raw"], good["response"], CHAIN, r.now())
    match_batch(dict(issuer=issuer, ca=CHAIN, leaves=leaves, previous=good["current"], request=good["b"], batch=m["batchId"]),
                m, {ID[s]: v for s, v in nodes.items()})
    place(out, "good", slot, good, m, nodes, live=live)
    other = renewal()
    put("next", other)
    put("no-confirmation", good | {"made": good["made"] + timedelta(seconds=1)}, drop="confirmation.json")
    put("no-result", good | {"made": good["made"] + timedelta(seconds=2)}, drop="response.json")
    put("same-confirmation-again", good | {"made": good["made"] + timedelta(seconds=3)})
    put("other-signer", renewal(owner=new()))
    put("other-confirmation", renewal(), proof=other["proof"])
    put("other-result", dict(renewal(), response=other["response"]))
    put("other-tenant", renewal(tenant=str(uuid4())))
    put("other-epoch", renewal(epoch=str(uuid4())))
    put("two-person", renewal(mode=r.TWO))
    put("other-bundle", renewal(), swap=True)
    first = lambda key, value: lambda s, p, files: p.update({key: value}) if s == slot else None
    put("other-leaf", renewal(), first("nextNodeCertificateSHA256", "0" * 64))
    put("other-address", renewal(), first("nodeIP", "10.0.0.99"))
    put("other-channel", renewal(), lambda s, p, f: p.update(currentChannelVersion=2, targetChannelVersion=3))
    put("other-policy", renewal(), first("currentPeerPolicySHA256", "0" * 64))
    x = renewal()
    m, nodes = assemble(x)
    place(out, "other-batch-id", slot, x, dict(m, batchId="0" * 32), nodes, live=live)
    x = renewal()
    m, nodes = assemble(x)
    place(out, "longer-overlap", slot, x, dict(m, overlapExpiresAt=r.stamp(x["made"] + timedelta(hours=5))), nodes, live=live)
    x = renewal()
    m, nodes = assemble(x)
    place(out, "missing-node", slot, x, dict(m, nodes=m["nodes"][:4]), nodes, live=live)
    put("late-batch", renewal(created=NOW - timedelta(minutes=40), life=1800, assembled=NOW - timedelta(minutes=5)))
    put("install-over", renewal(created=NOW - timedelta(minutes=40), life=1800))
    x = renewal()
    first_plans(out, "first", slot, x, *assemble(x))
    x = renewal()
    first_plans(out, "first-bad", slot, x, *assemble(x, first("nodeIP", "10.0.0.99")))
    # Approved renewals of a fleet that lost a member, and what the controller's ledger answers.
    def ledger(case, x, closed):
        m, nodes = assemble(x)
        place(out, case, slot, x, m, nodes, live=live)
        raw = (json.dumps(m, sort_keys=True, separators=(",", ":")) + "\n").encode()
        for action in ("install", "finalize"):
            path = out / "roster" / case / action
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(r.canonical(dict(batch=r.digest(raw), action=action, active=sorted(x["b"]["nodes"]), closed=closed)))
    ledger("four", renewal(slots=SLOTS[:4]), [ID["node5"]])
    ledger("four-open", renewal(slots=SLOTS[:4]), [])
    ledger("without-me", renewal(slots=[s for s in SLOTS if s != slot]), [ID[slot]])
    stranger = dict(ID, node5="nod_" + "6" * 26)
    put("stranger", renewal(ids=stranger))
    x = renewal(created=NOW - timedelta(minutes=40), life=1800, slots=SLOTS[:4])
    ledger("resume", x, [ID["node5"]])
    put("all-over", renewal(created=NOW - timedelta(hours=3)))


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
