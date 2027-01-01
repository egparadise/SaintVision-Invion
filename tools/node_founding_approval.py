"""Detached, purpose-bound authorization for new five-node identities."""
from datetime import datetime, timezone
from ipaddress import IPv4Address
import json
import re
from urllib.parse import urlsplit
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/lan"))

from node_transition_approval import HEX, NODE, digest, require, secure, unique
from node_authority import verify_authority
from node_requester_identity import verify_request
from node_overlap_authorization import verify_votes, uuid_text

PURPOSE = "saintvision/node-fleet-founding/v1"
ISSUE = "saintvision/node-fleet-founding/issuance/v1"
ACTIONS = {PURPOSE: "begin", PURPOSE+"/cancel": "cancel", PURPOSE+"/succeed": "succeed"}
SLOTS = {f"node{i}" for i in range(1, 6)}


def canonical(doc):
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def parse(raw):
    require(isinstance(raw, bytes) and len(raw) <= 65536, "invalid document size")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(doc, dict) and raw == canonical(doc), "noncanonical founding document")
    return doc


def verify_independent(doc, raw, signatures, trust):
    """Return DER SPKI pins of all authenticated people, never caller-provided pins."""
    require(doc == parse(raw) and canonical(doc) == raw, "approval bytes differ")
    purpose = doc["purpose"]
    require(purpose in ACTIONS or purpose == ISSUE, "unexpected authorization purpose")
    require(doc["approvalMode"] == "independent-two", "unsupported approval mode")
    proof = parse(signatures)
    require(set(proof) == {"requester", "approvals"}, "unexpected proof fields")
    votes = proof["approvals"]
    require(isinstance(votes, dict) and len(votes) == 2
            and all(isinstance(x, str) and re.fullmatch("[0-9a-f]{128}", x)
                    for x in votes.values()), "two canonical signatures required")
    requester = verify_request(trust, purpose, raw, doc["requester"], proof["requester"])
    pins = verify_votes(doc, raw, votes, trust, domain=purpose+"/approve")
    require(len(pins | {requester}) == 3, "requester and approver keys must be distinct")
    return pins | {requester}

FIELDS = set("""purpose operation tenant epoch requester expires predecessor kill searchDigest
provenanceDigest backupDigest restoreReceiptDigest legacy serverIP controlExecutable planDigest
caDigest controlCertificate controlSpki signerSpki renewal members approvalMode approvalModeVersion""".split())


def validate(doc, now):
    from node_overlap_authorization import utc
    require(set(doc) == FIELDS and doc["purpose"] in ACTIONS, "unexpected founding fields")
    require(uuid_text(doc["operation"]).version == 4, "fresh operation required")
    for name in ("tenant", "epoch", "requester"):
        uuid_text(doc[name])
    require(now < utc(doc["expires"]), "founding approval expired")
    require(str(IPv4Address(doc["serverIP"])) == doc["serverIP"], "invalid server address")
    kill = doc["kill"]
    require(isinstance(kill, list) and len(kill) == 2 and type(kill[0]) is int
            and kill[0] > 0 and isinstance(kill[1], str) and kill[1], "invalid kill")
    for name in ("searchDigest","provenanceDigest","backupDigest","restoreReceiptDigest","controlExecutable",
                 "planDigest","caDigest","controlCertificate","controlSpki","signerSpki"):
        require(HEX.fullmatch(doc[name]), "missing evidence digest")
    before = doc["predecessor"]
    if doc["purpose"] == PURPOSE:
        require(before is None, "unexpected predecessor")
    else:
        require(isinstance(before, dict) and set(before) == {"operation","digest","phase","checkpoint"}
                and uuid_text(before["operation"]).version == 4 and before["operation"] != doc["operation"]
                and before["phase"] in ("prepared","switched","superseded")
                and HEX.fullmatch(before["digest"]) and HEX.fullmatch(before["checkpoint"]),
                "invalid predecessor")
    old = doc["legacy"]
    require(isinstance(old, list) and old, "missing legacy census")
    ids = set()
    for row in old:
        require(set(row) == {"id","node","channel","audit"} and NODE.fullmatch(row["id"])
                and row["id"] not in ids and HEX.fullmatch(row["node"]) and HEX.fullmatch(row["audit"])
                and (row["channel"] is None or HEX.fullmatch(row["channel"])), "invalid legacy census")
        ids.add(row["id"])
    require([r["id"] for r in old] == sorted(ids), "unordered census")
    keys = {doc["controlSpki"], doc["signerSpki"]}
    hosts, leaves, requests = set(), {doc["controlCertificate"]}, set()
    require(len(keys) == 2 and set(doc["members"]) == SLOTS, "five independent reservations required")
    for row in doc["members"].values():
        require(set(row) == {"id","endpoint","csr","spki","leaf","policy","executable","layout"}
                and NODE.fullmatch(row["id"]) and row["id"] not in ids, "invalid member")
        ids.add(row["id"])
        endpoint = urlsplit(row["endpoint"])
        host = str(IPv4Address(endpoint.hostname))
        require(endpoint.port and row["endpoint"] == f"https://{host}:{endpoint.port}"
                and host not in hosts, "invalid or repeated host")
        hosts.add(host)
        for name, seen in (("leaf",leaves),("spki",keys),("csr",requests)):
            require(HEX.fullmatch(row[name]) and row[name] not in seen, "duplicate founding material")
            seen.add(row[name])
        require(HEX.fullmatch(row["policy"]) and HEX.fullmatch(row["executable"]), "missing device pins")
        layout = row["layout"]
        require(isinstance(layout,dict) and set(layout) in ({"directory","ca","leaf","policy"},
                {"directory","ca","leaf","policy","policyDirectory"})
                and all(re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+", layout[k])
                        for k in ("directory","policyDirectory") if k in layout)
                and all(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*",layout[k]) for k in ("ca","leaf","policy"))
                and len({layout[k] for k in ("ca","leaf","policy")}) == 3, "unsafe layout")
        if "policyDirectory" in layout:
            require(layout == dict(directory="/config",ca="client-ca.pem",leaf="node-cert.pem",
                                   policyDirectory="/state",policy="peer-policy.json"),
                    "unsupported split policy layout")
    return keys


def read_approval(raw, signatures, trust, now=None, *, conn=None):
    doc = parse(raw)
    at = now or datetime.now(timezone.utc)
    keys = validate(doc, at)
    if doc["approvalMode"] == "single-operator":
        # Only validates the package. DB authority is mandatory in execute_locked.
        from node_authority import identity
        identity(doc,raw,"founding-"+ACTIONS[doc["purpose"]])
        require(doc["approvalModeVersion"] > 0 and signatures == b"{}", "invalid single evidence")
        people = set()
    else:
        people = verify_authority(doc, raw, signatures, trust)
    require(keys.isdisjoint(people), "approval and device keys overlap")
    if ACTIONS[doc["purpose"]] != "cancel":
        check_evidence(doc, trust)
        check_policies(doc, trust)
        check_material(doc, trust, at, people, conn)
    return doc


def plan_operation(conn, doc):
    """Only an uninstalled, byte-identical certificate cohort can inherit a plan."""
    owner = doc["operation"]
    prior = doc["predecessor"]
    seen = {owner}
    while prior and prior["phase"] != "switched":
        op = prior["operation"]
        require(op not in seen, "cyclic issuance history")
        seen.add(op)
        row, = conn.execute("""SELECT f.approval,o.digest FROM sv_transition.fleet_foundings f
            JOIN sv_transition.operations o USING(operation,scope)
            WHERE f.scope=%s AND f.operation=%s""",(doc["tenant"]+"/"+doc["epoch"],op)).fetchall()
        previous = bytes(row[0])
        require(row[1] == digest(previous) == prior["digest"], "issuance history differs")
        old = parse(previous)
        require(old["operation"] == op and (old["tenant"],old["epoch"]) == (doc["tenant"],doc["epoch"]),
                "wrong plan lineage")
        same = old["controlCertificate"] == doc["controlCertificate"] and all(
            old["members"][slot]["leaf"] == doc["members"][slot]["leaf"] for slot in SLOTS)
        require(same == (doc["planDigest"] == old["planDigest"]), "certificate and plan continuity differ")
        if not same:
            break
        owner, prior = op, old["predecessor"]
    return owner


def check_material(doc, trust, now, people, conn):
    from datetime import timedelta
    from importlib.util import spec_from_file_location, module_from_spec
    from cryptography import x509
    from cryptography.x509.oid import ExtendedKeyUsageOID
    from node_transition_material import spki, validate_ca, _leaf, fingerprint
    from node_overlap_authorization import utc

    gate_file = Path(__file__).resolve().parents[1]/"contracts/proposed/fleet5-node-ca-founding/issuance_gate.py"
    spec = spec_from_file_location("_fleet_founding_gate", gate_file)
    gate = module_from_spec(spec)
    spec.loader.exec_module(gate)
    home = trust/"founding"/doc["operation"]

    def get(name):
        return secure(home/name).read_bytes()

    if conn is None and doc["predecessor"] is not None:
        # Historical plan lookup requires the locked ledger. Rechecked inside the transaction.
        return
    owner = plan_operation(conn, doc)
    plan_dir = trust/"founding"/owner
    raw = secure(plan_dir/"plan.json").read_bytes()
    require(digest(raw) == doc["planDigest"], "issuance plan differs")
    signatures = secure(plan_dir/"plan-signatures.json").read_bytes()
    plan = gate.verify_founding(raw, signatures, trust, now)
    if plan["approvalMode"] == "single-operator" and conn is not None:
        from node_authority import verify_document_use
        verify_document_use(conn,plan,raw,"leaf-issuance")
        receipt = parse(signatures)["receipt"]
        proof, = conn.execute("""SELECT request_id::text,operator_person_id::text,decided_at,used_at
            FROM inv.single_use_proof(%s,'document',%s)""",
            (doc["tenant"],"leaf-issuance/"+plan["operation"])).fetchall()
        require(proof == (receipt["requestId"],receipt["operatorPersonId"],utc(receipt["decidedAt"]),
                          utc(receipt["usedAt"])), "issuance decision differs")
    require(plan["operation"] == owner and all(plan[k] == doc[k] for k in ("tenant","epoch","caDigest","signerSpki","renewal"))
            and plan["control"]["spki"] == doc["controlSpki"]
            and doc["controlCertificate"] not in plan["use01b"]["leaves"], "control plan differs")
    require(sorted(parse(secure(plan_dir/"legacy.json").read_bytes())["oldNodeIds"]) == [r["id"] for r in doc["legacy"]],
            "legacy inventory differs")
    ca = get("material/ca.pem")
    require(digest(ca) == doc["caDigest"], "actual CA differs")
    issuer, root = x509.load_pem_x509_certificates(ca)
    root.verify_directly_issued_by(root)
    issuer.verify_directly_issued_by(root)
    validate_ca(root, 1, now)
    validate_ca(issuer, 0, now)
    ca_keys = {spki(c.public_key()) for c in (issuer, root)}
    login_keys = {spki(c.public_key()) for c in x509.load_pem_x509_certificates(secure(trust/"login-ca.pem").read_bytes())}
    require(len(ca_keys) == 2 and ca_keys.isdisjoint(set(plan["forbiddenSpki"]) | people | validate(doc, now))
            and login_keys.isdisjoint(ca_keys | validate(doc,now) | people)
            and root.not_valid_before_utc <= issuer.not_valid_before_utc
            and issuer.not_valid_after_utc <= root.not_valid_after_utc, "issuer role or lifetime differs")
    for slot in ["cp", *sorted(SLOTS)]:
        cp = slot == "cp"
        if cp:
            key, pin, executable = doc["controlSpki"], doc["controlCertificate"], doc["controlExecutable"]
            identity, address = "control-plane", None
            pem, expiry = get("material/control-cert.pem"), doc["renewal"]["controlExpiry"]
        else:
            row = doc["members"][slot]
            require(plan["members"][slot] == {k:row[k] for k in ("id","endpoint","csr","spki")},
                    "member differs from issuance")
            key, pin, executable = row["spki"], row["leaf"], row["executable"]
            identity, address = "node/"+row["id"], urlsplit(row["endpoint"]).hostname
            pem = get(f"material/{slot}/node-cert.pem")
            expiry = doc["renewal"]["nodeExpiries"][slot]

        cert = _leaf(pem, intermediate=issuer, uri=f'spiffe://saintvision.ai/tenant/{doc["tenant"]}/{identity}/epoch/{doc["epoch"]}',
                     usage=ExtendedKeyUsageOID.CLIENT_AUTH if cp else ExtendedKeyUsageOID.SERVER_AUTH,
                     now=now, address=address)
        require(fingerprint(cert) == pin and spki(cert.public_key()) == key
                and cert.not_valid_after_utc == utc(expiry) <= issuer.not_valid_after_utc
                and cert.not_valid_after_utc-cert.not_valid_before_utc <= timedelta(hours=72)
                and digest(secure(trust/"executables"/slot).read_bytes()) == executable, "installed material differs")


def check_evidence(doc, trust):
    def get(name):
        return secure(trust/"founding"/doc["operation"]/name).read_bytes()

    report = get("search.md")
    require(report.strip(), "empty search report")
    search_raw = get("search.json")
    search = parse(search_raw)
    require(search == dict(tenant=doc["tenant"],epoch=doc["epoch"],originalLedger="not-found",
                           completed=True,reportDigest=digest(report)) and search["completed"] is True,
            "incomplete search evidence")
    for name in ("search", "provenance", "backup", "restore"):
        data = search_raw if name == "search" else get(name+".json")
        require(data.strip() and digest(data) == doc[("restoreReceipt" if name == "restore" else name)+"Digest"],
                "field evidence differs")


def check_policies(doc, trust, versions=None):
    from node_overlap_authorization import utc
    renewal = doc["renewal"]
    control = utc(renewal["controlExpiry"])
    replacing = doc["predecessor"] and doc["predecessor"]["phase"] == "switched"
    for slot, row in doc["members"].items():
        path = trust/"founding"/doc["operation"]/"material"/slot/"peer-policy.json"
        raw = secure(path).read_bytes()
        require(len(raw) <= 65536 and digest(raw) == row["policy"], "policy digest differs")
        policy = json.loads(raw, object_pairs_hook=unique)
        expiry = min(control, utc(renewal["nodeExpiries"][slot]))
        version = policy["version"]
        require(type(version) is int and (version > 1 if replacing else version == 1)
                and (versions is None or version == versions[row["id"]] + 1)
                and policy == dict(version=version,tenantId=doc["tenant"],nodeId=row["id"],
                                   recoveryEpoch=doc["epoch"],clientFingerprints=[doc["controlCertificate"]],
                                   expiresAt=expiry.isoformat().replace("+00:00","Z")), "peer policy differs")
