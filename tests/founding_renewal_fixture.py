"""Isolated installed-pilot fixture with synthetic worker and host signatures."""


def prepare(offline=False):

    import sys
    from pathlib import Path
    from types import SimpleNamespace

    p = Path(sys.argv[1])
    sys.path[:0] = [str(p / "normal/tools"), sys.argv[3]]
    import lan_pilot as pilot

    assert pilot._load_batch_journal(p / "state") is None
    args = SimpleNamespace(
            state=p / "state",
            output=p / "next",
            csr=list(p.glob("*.csr")),
            ca_key=p / "issuer",
            ca_key_password_file=p / "password",
            ca_chain=p / "state/ca.pem",
            revocations=p / "revocations",
            safety_window_hours=48,
            overlap_seconds=3600,
            leaf_valid_seconds=172800,
            peer_floor_nonce=sys.argv[2],
            peer_floor_observations=p / "fresh",
    )
    if offline:
        split(pilot, p, args)
    else:
        pilot.prepare_leaf_rotation_batch(args)
    assert pilot._load_batch_journal(p / "state")["phase"] == "prepared"


def retire():

    import sys, json, time
    from pathlib import Path
    from types import SimpleNamespace

    p = Path(sys.argv[1])
    sys.path[:0] = [str(p / "normal/tools"), sys.argv[3]]
    import lan_pilot as pilot
    import fixed_worker_leaf_rotation as w
    import node_fixed_backup as backup
    import node_fixed_runtime as fixed
    import peer_policy_phase as peer
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization as ser

    state = p / "state"
    saved = pilot.load(state)
    bundle = p / "next"
    batch_raw, batch, bundles = pilot._batch_material(bundle)
    operator = Ed25519PrivateKey.generate()
    fixed.TRUST = p

    def fixture_path(path):
        assert path.resolve().is_relative_to(p) and not path.is_symlink()
        return path

    backup.secure = fixture_path
    pub = operator.public_key()
    (p / "operator.pub").write_bytes(
        pub.public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo)
    )
    (p / "operator.spki-sha256").write_text(
        peer.digest(pub.public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo))
    )
    cp = ser.load_pem_private_key((state / "control-key.pem").read_bytes(), None)
    receipts = []
    for n, (raw, m, files) in bundles.items():
        key = ser.load_pem_private_key((p / "workers" / (n + ".pem")).read_bytes(), None)

        def floor(phase):
            d = json.loads((Path(sys.argv[2]) / "observations" / (n + ".json")).read_bytes())
            del d["nodeSignature"]
            d.update(
                schemaVersion="saintvision-node-peer-policy-floor:3",
                servingInstanceSHA256=peer.digest(phase.encode()),
                observedAt=int(time.time()),
                peerPolicyVersion=m[phase + "PeerPolicyVersion"],
                peerPolicySHA256=m[phase + "PeerPolicySHA256"],
                certificateDER_SHA256=m[
                    "currentNodeCertificateSHA256" if phase == "current" else "nextNodeCertificateSHA256"
                ],
            )
            d["nodeSignature"] = key.sign(peer.INSTANCE_DOMAIN + peer.floor_canonical(d)).hex()
            return d

        before, after, final = map(floor, ("current", "overlap", "final"))
        identity = dict(
            rotationId=m["rotationId"],
            proposalDigest=peer.digest(raw),
            targetChannelVersion=m["targetChannelVersion"],
        )
        receipt = dict(
            identity,
            schemaVersion=m["schemaVersion"],
            nodeId=n,
            installedNodeCertificateSHA256=m["nextNodeCertificateSHA256"],
            restartObserved=True,
            installedAt=m["createdAt"],
            prePeerFloor=before,
            postPeerFloor=after,
            **peer.binding(m),
        )
        receipt["nodeSignature"] = key.sign(w._canonical(receipt)).hex()
        commit = peer.commit_body(m, raw)
        commit["controlSignature"] = cp.sign(w._canonical(commit)).hex()
        common = dict(
            node=n,
            tenant=saved["tenantId"],
            epoch=saved["epoch"],
            generation=1,
            configSource="/fixture/config",
            stateSource="/fixture/state",
            expires=m["overlapExpiresAt"],
        )
        layout = w._canonical(dict(common, purpose=fixed.LAYOUT))
        host = w._canonical(
            dict(
                common,
                purpose=fixed.PURPOSE,
                layout=peer.digest(layout),
                workerRoot="/fixture",
                container="fixture",
                **{
                    name + "Object": dict(inode=i, markerInode=i + 10, markerSha256=f"{i:064x}")
                    for i, name in enumerate(("config", "state", "journal"), 1)
                },
                executable="1" * 64,
            )
        )

        def sign(purpose, data):
            return operator.sign(purpose.encode() + b"\0" + data).hex()

        context = dict(
            host=host.decode(),
            hostSignature=sign(fixed.PURPOSE, host),
            layout=layout.decode(),
            layoutSignature=sign(fixed.LAYOUT, layout),
        )
        journal = dict(
            identity,
            phase="finalized",
            restartRequired=False,
            receipt=receipt,
            peerSchemaVersion=4,
            publicationIntent=True,
            peerPhaseBinding=peer.binding(m),
            prePeerFloor=before,
            targetContext=context,
            finalPeerFloor=final,
        )
        data = w._finalized_evidence(
            dict(manifest=m, files=files), raw, w._canonical(commit), journal, w._canonical(journal)
        )
        att = w._finalization_body(m, raw, files, data, final)
        att.update(evidence=data.decode(), nodeSignature=key.sign(w._canonical(att)).hex())
        path = p / (n + ".receipt")
        path.write_bytes(w._canonical(att))
        receipts.append(path)
        node = pilot.node_by_id(saved, n)
        pilot.node_certificate_path(state, saved, node).write_bytes(files["node-cert.pem"])
        pilot.node_policy_path(state, saved, node).write_bytes(files["peer-policy-final.json"])
        (state / "control-cert.pem").write_bytes(files["control-cert.pem"])
    pilot._write_batch_journal(
        state, manifest_raw=batch_raw, manifest=batch, bundle=bundle, phase="switched", staged=list(bundles)
    )
    pilot.retire_leaf_rotation_batch(
        SimpleNamespace(state=state, bundle=bundle, finalized_receipt=receipts)
    )
    assert pilot._load_batch_journal(state)["phase"] == "finalized"


def split(pilot, p, args):
    """Use fresh synthetic worker observations after the real confirmation delay."""
    import getpass
    import os
    import sys
    import time
    from types import SimpleNamespace
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import node_bootstrap_issuance as boot
    import node_bootstrap_windows as windows
    import node_issuance_authority as authority
    import node_overlap_authorization as votes
    import node_offline_renewal as renewal
    import node_renewal_exchange as exchange
    from node_fleet_preflight import source_nonce

    def fixture_path(path):
        assert path.resolve().is_relative_to(p.resolve()) and not path.is_symlink()
        return path

    for mod in (boot, windows, authority, votes, renewal):
        mod.secure = fixture_path
    authority.public_key = authority.linux_public_key
    exchange.TRUST = p / "pc3"
    password = args.ca_key_password_file.read_bytes()
    del args.ca_key, args.ca_key_password_file
    args.request = p / "request.json"
    args.requester = None
    args.command = "request-leaf-renewal"
    pilot.request_leaf_renewal(SimpleNamespace(**vars(args)))
    raw = args.request.read_bytes()
    body = renewal.parse(raw)["request"]
    assert body["approvalMode"] == "single-operator"
    owner = Ed25519PrivateKey.generate()
    for side in ("pc2", "pc3", "pc5"):
        home = p / side / "issuance"
        scope = home / "regular" / body["tenant"]
        scope.mkdir(parents=True)
        (scope / "ca.pem").write_bytes(args.ca_chain.read_bytes())
        (scope / "current.sha256").write_text(renewal.inventory(body))
        (home / "bootstrap.pub").write_bytes(owner.public_key().public_bytes(
            ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
        (home / "bootstrap.spki-sha256").write_text(boot.pin(owner.public_key()))
    owner_path = p / "pc5" / "key"
    owner_path.write_bytes(owner.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8,
                                              ser.BestAvailableEncryption(password)))
    owner_path.chmod(0o600)
    sys.stdin = SimpleNamespace(isatty=lambda: True)
    getpass.getpass = lambda prompt: password.decode()
    renewal.input = lambda prompt: renewal.digest(raw)
    proof = renewal.confirm(p / "pc5", raw, owner_path)
    result = renewal.authorize(p / "pc2", raw, proof, p / "issuer")
    assert result == renewal.authorize(p / "pc2", raw, proof, p / "missing-key")
    args.response, args.approval = p / "result.json", p / "approval.json"
    args.response.write_bytes(result)
    args.approval.write_bytes(proof)
    args.command = "import-leaf-renewal"
    args.peer_floor_nonce = os.urandom(32).hex()
    for slot in body["nodes"]:
        key = ser.load_pem_private_key((p / "workers" / (slot + ".pem")).read_bytes(), None)
        path = p / "fresh" / (slot + ".json")
        observation = renewal.parse(path.read_bytes())
        del observation["nodeSignature"]
        observation.update(observedAt=int(time.time()), nonce=source_nonce(args.peer_floor_nonce))
        observation["nodeSignature"] = key.sign(pilot.peer_phase.DOMAIN +
                                                pilot.peer_phase.floor_canonical(observation)).hex()
        path.write_bytes(renewal.canonical(observation))
    # Advance only the publication clock after a successful initial verification.
    original_match, original_now = exchange.match_batch, exchange.now

    def expire_after_match(*values):
        original_match(*values)
        exchange.now = lambda: renewal.utc(body["expires"])

    def expired(existing):
        exchange.match_batch = expire_after_match
        try:
            pilot.import_leaf_renewal(SimpleNamespace(**vars(args)))
        except ValueError as exc:
            assert str(exc) == "renewal request expired before publication"
        else:
            raise AssertionError("stale approval accepted")
        finally:
            exchange.match_batch, exchange.now = original_match, original_now
        assert args.output.exists() == existing
        assert pilot._load_batch_journal(args.state) is None

    expired(False)

    def stop(point):
        assert point == "after-batch-publication"
        raise InterruptedError(point)

    try:
        pilot.import_leaf_renewal(SimpleNamespace(**vars(args), _kill=stop))
    except InterruptedError as exc:
        assert str(exc) == "after-batch-publication"
    else:
        raise AssertionError("expected interruption before recording the batch")
    expired(True)
    pilot.import_leaf_renewal(SimpleNamespace(**vars(args)))
    pilot.import_leaf_renewal(SimpleNamespace(**vars(args)))


if __name__ == "__main__":
    import sys

    {"prepare": prepare, "offline": lambda: prepare(True), "retire": retire}[sys.argv[4]]()
