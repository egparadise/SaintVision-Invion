"""Exercise the installed PC3 issuance gate outside the CLI crash fixture."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest
from cryptography import x509

from tests.test_single_founding_issuance import f, full, issue
from tests.test_founding_issuance import ca, canonical, leaf, new_key, sha
from tests.pg_fleet_founding import materials, member
import node_founding_approval as approval
import node_overlap_authorization
import node_transition_approval
from node_transition_material import fingerprint


def test_resume_material_without_database(f, monkeypatch):
    """The unlocked read of the original founding has no DB or clock double."""
    signatures = full(f)
    plan = f.plan
    doc = {
        k: plan[k]
        for k in (
            "operation",
            "tenant",
            "epoch",
            "approvalMode",
            "approvalModeVersion",
            "signerSpki",
            "caDigest",
            "requester",
        )
    }
    doc.update(
        purpose=approval.PURPOSE,
        expires=(f.now + timedelta(hours=2)).isoformat(),
        predecessor=None,
        kill=[1, str(uuid4())],
        serverIP="192.0.2.6",
        legacy=[dict(id="nod_" + "8" * 26, node="a" * 64, channel=None, audit="b" * 64)],
        planDigest=sha(canonical(plan)),
        controlSpki=plan["control"]["spki"],
        controlCertificate="0" * 64,
        members={f"node{i}": member(i) for i in range(1, 6)},
    )
    home = materials(doc, f.trust)
    doc["renewal"] = plan["renewal"]
    (home / "material/ca.pem").write_bytes(f.chain)
    (f.trust / "executables").mkdir()
    login = new_key()
    (f.trust / "login-ca.pem").write_bytes(leaf.pem(ca(login, login, f.now, True)))
    for slot in ["CP", *sorted(doc["members"])]:
        pem = issue(f, signatures, slot)
        pin = fingerprint(x509.load_pem_x509_certificates(pem)[0])
        program = slot.encode()
        (f.trust / "executables" / slot.lower()).write_bytes(program)
        if slot == "CP":
            (home / "material/control-cert.pem").write_bytes(pem)
            doc.update(controlCertificate=pin, controlExecutable=sha(program))
        else:
            row = doc["members"][slot]
            policy = canonical(
                dict(
                    version=1,
                    tenantId=doc["tenant"],
                    nodeId=plan["members"][slot]["id"],
                    recoveryEpoch=doc["epoch"],
                    expiresAt=plan["renewal"]["nodeExpiries"][slot].replace("+00:00", "Z"),
                    clientFingerprints=[doc["controlCertificate"]],
                )
            )
            row.update(plan["members"][slot], leaf=pin, executable=sha(program), policy=sha(policy))
            (home / "material" / slot / "peer-policy.json").write_bytes(policy)
            (home / "material" / slot / "node-cert.pem").write_bytes(pem)
    for path, data in f.files.items():
        if path.is_relative_to(f.trust):
            path.write_bytes(data)

    def local(path):
        assert path.resolve(strict=True).is_relative_to(f.trust.resolve())
        return path

    for module in (node_transition_approval, node_overlap_authorization, approval):
        monkeypatch.setattr(module, "secure", local)
    raw = canonical(doc)

    def read(at):
        return approval.read_approval(raw, b"{}", f.trust, now=at)

    assert read(f.now) == doc
    with pytest.raises(ValueError, match="receipt not yet valid or expired"):
        read(f.now + timedelta(minutes=10))
    with pytest.raises(ValueError, match="expired founding authorization"):
        read(f.now + timedelta(hours=1))
    with pytest.raises(ValueError, match="founding approval expired"):
        read(f.now + timedelta(hours=2))
    for field in ("productSignature", "transferSignature"):
        broken = json.loads(signatures)
        broken[field] = ("B" if broken[field][0] == "A" else "A") + broken[field][1:]
        (home / "plan-signatures.json").write_bytes(canonical(broken))
        with pytest.raises(ValueError, match="invalid issuance signature"):
            read(f.now)
    (home / "plan-signatures.json").write_bytes(signatures)
    assert read(f.now) == doc

    for name in ("plan.json", "plan-signatures.json", "legacy.json", "use01b.json"):
        path = home / name
        original = path.read_bytes()
        path.unlink()
        with pytest.raises(FileNotFoundError):
            read(f.now)
        path.write_bytes(original)
    assert read(f.now) == doc
