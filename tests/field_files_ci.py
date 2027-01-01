"""Disposable hosted Linux test only. No site inputs or real identities."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization as fmt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def test_field_files():
    import node_transition_approval as auth
    import node_first_record_command as cmd
    import node_contribution_receiver as receiver
    import node_contribution_enrollment as enrollment
    import node_host_boot as boot
    import node_overlap_command as overlap
    from test_transition_approval import sample
    from tools import ac11_field_input as ac, screen_load as screen, role_gateway_apply as gateway

    base = Path.cwd()
    assert str(base).startswith("/root/field-test.") and os.getuid() == 0
    os.umask(0o077)
    trust = auth.TRUST
    trust.mkdir(parents=True)
    key = Ed25519PrivateKey.generate()
    pub = key.public_key()
    def pin(folder, name):
        (folder / (name+".pub")).write_bytes(pub.public_bytes(fmt.Encoding.PEM, fmt.PublicFormat.SubjectPublicKeyInfo))
        digest = auth.digest(pub.public_bytes(fmt.Encoding.DER, fmt.PublicFormat.SubjectPublicKeyInfo))
        (folder / (name+".spki-sha256")).write_text(digest)
    pin(trust, "operator")
    person = str(uuid4())
    folder = trust/"ac11-approvers"/person
    folder.mkdir(parents=True)
    pin(folder, "approver")
    assert ac.approver(person).public_bytes_raw() == pub.public_bytes_raw()
    (folder/"approver.spki-sha256").write_text("0"*64)
    with pytest.raises(ValueError):
        ac.approver(person)
    doc = sample()
    raw = json.dumps(doc).encode()
    args = SimpleNamespace(approval=base/"sample", signature=base/"signature",
                           independent_backup=base/"independent", restore_report=base/"proof",
                           backup_sha256=auth.digest(b"fixture"))
    args.approval.write_bytes(raw)
    args.signature.write_bytes(key.sign(auth.DOMAIN + raw))
    args.independent_backup.write_bytes(b"fixture")
    report = dict(purpose="pc3-independent-restore/v1", operation=doc["operation"],
                  approvalSHA256=auth.digest(raw), backupSHA256=args.backup_sha256,
                  restoreResult="verified", databaseOid=1, systemIdentifier="fixture")
    args.restore_report.write_text(json.dumps(report))
    pins = trust/"restore-verifications"
    pins.mkdir()
    (pins/(doc["operation"]+".sha256")).write_text(auth.digest(args.restore_report.read_bytes()))
    assert cmd.verify_prerequisite(args) == report
    args.independent_backup.write_bytes(b"changed")
    with pytest.raises(cmd.Refused):
        cmd.verify_prerequisite(args)
    gateway._persistent(base)
    with pytest.raises(gateway.ApplyError):
        gateway._persistent(Path("/tmp"))
    private = base/"private"
    private.mkdir()
    screen.private(private, True)
    for i in range(2):
        screen.persist(private/"journal", {"step":i})
        assert json.loads(screen.private(private/"journal").read_bytes()) == {"step":i}
    boot.save(private/"boot", b"paused")
    assert overlap.read(private/"boot") == b"paused"
    assert b"ExecStart=" in boot.unit(private)
    enrollment.policy_directory(private)
    assert (private/"storage-by-cert").stat().st_mode & 0o777 == 0o750
    for _ in range(2):
        receiver.record(private/"receipt", b"same")
    with pytest.raises(ValueError):
        receiver.record(private/"receipt", b"changed")

    import node_contribution_control as control
    import node_contribution_wire as wire
    import node_contribution_approval as approval
    from test_contribution_split import stage
    from test_node_contribution_enrollment import pin as voter_pin

    (trust/"operator.person-id").write_text(str(uuid4()))
    proposal = stage()
    proposal["closure"].update(journal="a"*64, attestation="b"*64)
    (private/"stage.json").write_bytes(approval.canonical(proposal))
    (private/"stage-issuer.json").write_bytes(approval.canonical(approval.sign(proposal, key)))
    for n in (1, 2):
        voter, signer = str(uuid4()), Ed25519PrivateKey.generate()
        voter_pin(trust/"overlap-approvers"/voter, "approver", signer)
        (private/f"stage-vote{n}.json").write_bytes(approval.canonical(approval.sign(proposal, signer, voter)))
    bundle = control.bundle(private, stage=True)
    assert wire.votes(bundle) == proposal
    bundle["votes"].pop()
    with pytest.raises(ValueError):
        wire.votes(bundle)
    old = dict(node="n", epoch="e", tenant="t", workerRoot="/old", container="a"*64)
    plan = dict(previousHost=old, host=dict(old, workerRoot="/new", layout="layout", container="c"*64),
                operation=proposal["operation"], stage=auth.digest(approval.canonical(proposal)),
                registration=proposal["registration"], channel={}, previousRoot="/old",
                start=dict(previous="a"*64, container="c"*64), history=proposal["closure"])
    wire.check_plan(plan, proposal)
    plan["previousRoot"] = "/changed"
    with pytest.raises(ValueError):
        wire.check_plan(plan, proposal)


def test_postgres_container(tmp_path):
    from tools import pitr_archive as p, lan_pilot as lan
    from tools import run_five_node_release_load as load
    assert callable(load._collector_function())
    assert lan.run([sys.executable, "-c", "print(7)"]) == "7"
    assert lan.runtime(dict(runtimeDSN="dbname=synthetic", epoch=str(uuid4()))) is not None
    for name in ("archive", "backups"):
        (tmp_path/name).mkdir(mode=0o700)
    config = tmp_path/"config"
    config.write_text(json.dumps(dict(container=os.environ["TEST_PG"], archive=str(tmp_path/"archive"),
                    backups=str(tmp_path/"backups"), offsite=None, recipient=None, minFreeGiB=1, keepDays=30)))
    site = p.Site(config)
    query = "select setting from pg_file_settings where name='archive_timeout' and applied"
    assert not site.sql(query)
    try:
        p.store(site, "archive_timeout", "60s")
        assert site.sql(query) == "60s"
    finally:
        p.store(site, "archive_timeout", None)
    assert not site.sql(query)
