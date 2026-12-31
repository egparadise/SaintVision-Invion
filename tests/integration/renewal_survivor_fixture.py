"""Signed synthetic batch for the disposable PostgreSQL departure ledger."""
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from inv.ids import new_id
from inv.node_channels import provision_channel, revoke_channel
from inv.tooling import NodePrincipal
from test_regular_renewal_fence import fixture_leaf


def signed_departure(c, env, root, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "deploy/lan"))
    import node_transition_approval as auth
    import node_departure_receipt as receipt
    import node_requester_identity as requester
    import node_renewal_survivors as dep
    import peer_policy_phase as phase
    from node_overlap_recovery import committed_fleet

    # Only the Linux ownership boundary is substituted on this synthetic volume.
    for module in (auth, receipt, requester):
        monkeypatch.setattr(module, "secure", lambda p: p)
    monkeypatch.setattr(auth, "TRUST", root)
    signing = Ed25519PrivateKey.generate()
    control = fixture_leaf(env, NodePrincipal(env.tenant, env.node), signing, 77)
    pem = serialization.Encoding.PEM
    der = serialization.Encoding.DER
    (root/"control-cert.pem").write_bytes(control.public_bytes(pem))
    ids = sorted(new_id("nod") for _ in range(5))
    old, *left = ids
    state = dict(tenantId=env.tenant, epoch=env.epoch, caBundleSHA256="e"*64,
                 nodes=[dict(nodeId=n) for n in ids], adminDSN=env.owner)
    state["nodes"][0].update(credentialRevoked=True, credentialRevocationReason="cessation-of-operation")
    c.execute("INSERT INTO inv.tenant_controls(tenant_id,kill_switch) VALUES(%s,true) "
              "ON CONFLICT (tenant_id) DO UPDATE SET kill_switch=true", (env.tenant,))
    batch = dict(tenantId=env.tenant, recoveryEpoch=env.epoch, caBundleSHA256="e"*64,
                 schemaVersion=phase.BATCH_SCHEMA, batchId=uuid4().hex, nodes=[],
                 nextControlCertificateSHA256=control.fingerprint(hashes.SHA256()).hex())
    bundles, commits, keys = {}, {}, {}
    canon = lambda value: receipt.canonical(value) + b"\n"
    for name in ids:
        c.execute("""INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds)
            VALUES (%s,%s,'online',%s,0)""", (env.tenant,name,env.epoch))
        principal = NodePrincipal(env.tenant,name)
        keys[name] = Ed25519PrivateKey.generate()
        leaves = [fixture_leaf(env,principal,keys[name],i+1) for i in range(2)]
        for i,leaf in enumerate(leaves):
            provision_channel(c,principal,epoch=env.epoch,endpoint="https://192.0.2.3",
                              certificate_der=leaf.public_bytes(der),expected_version=i)
        spec = dict(schemaVersion=phase.SCHEMA,nodeId=name,rotationId=batch["batchId"],
                    tenantId=env.tenant,recoveryEpoch=env.epoch,currentChannelVersion=1,targetChannelVersion=2,
                    currentPeerPolicyVersion=1,overlapPeerPolicyVersion=2,finalPeerPolicyVersion=3,
                    currentNodeCertificateSHA256=leaves[0].fingerprint(hashes.SHA256()).hex(),
                    nextNodeCertificateSHA256=leaves[1].fingerprint(hashes.SHA256()).hex(),
                    nextControlCertificateSHA256=batch["nextControlCertificateSHA256"])
        for k in phase.PEER_FIELDS:
            spec.setdefault(k,"c"*64)
        raw = canon(spec)
        bundles[name] = raw,spec,{"previous-node-cert.pem":leaves[0].public_bytes(pem),
                                  "node-cert.pem":leaves[1].public_bytes(pem),"control-cert.pem":control.public_bytes(pem)}
        batch["nodes"].append(dict(nodeId=name,proposalDigest=auth.digest(raw)))
        body = phase.commit_body(spec,raw)
        commits[name] = canon(dict(body,controlSignature=signing.sign(canon(body)).hex()))
        (root/(name+".json")).write_bytes(commits[name])
    raw = canon(batch)
    journal = dict(phase="switched", stagedNodeIds=ids, bundlePath=str(root))
    origin,_ = committed_fleet(raw,bundles,commits,control.public_bytes(pem))
    c.execute("UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s AND node_id=%s",(env.tenant,old))
    revoke_channel(c,NodePrincipal(env.tenant,old),expected_version=2)
    revoked,now = c.execute("SELECT recorded_at,clock_timestamp() FROM inv.node_channel_audit "
                            "WHERE tenant_id=%s AND node_id=%s AND version=3",(env.tenant,old)).fetchone()
    from datetime import timezone
    now = now.astimezone(timezone.utc)
    from node_renewal_unknown import snapshot
    with c.transaction():
        c.execute("SELECT set_config('inv.tenant_id',%s,true)", (env.tenant,))
        work = snapshot(c,env.tenant,old)
    doc = dict(workSHA256=work,purpose=dep.SWITCHED,authorization=str(uuid4()),requester=str(uuid4()),tenant=env.tenant,
               epoch=env.epoch,issuedAt=now.isoformat(),expires=(now+timedelta(minutes=1)).isoformat(),
               batchId=batch["batchId"],batchSHA256=auth.digest(raw),originalCommitSHA256=origin,
               journalSHA256=auth.digest(canon(journal)),removedNodeId=old,revokedVersion=3,
               revokedAt=revoked.astimezone(timezone.utc).isoformat(),reason="cessation-of-operation",
               oldCertificate=bundles[old][1]["currentNodeCertificateSHA256"],
               nextCertificate=bundles[old][1]["nextNodeCertificateSHA256"],
               keySHA256=dep.key_pin(bundles[old][2]["node-cert.pem"]),generation=1,previousApprovalSHA256=None,
               quarantine=dict(mode="automatic",status="quarantined",cause="fixture"),attempts=[],
               remaining=[dict(nodeId=n,channelVersion=2,certificate=bundles[n][1]["nextNodeCertificateSHA256"])
                          for n in left])
    approval = receipt.canonical(doc)
    signatures = dict(approvals={})
    people = {}
    for who in (doc["requester"],str(uuid4()),str(uuid4())):
        asking = who == doc["requester"]
        folder = root/("requesters" if asking else "withdrawal-approvers")/who
        folder.mkdir(parents=True)
        key = Ed25519PrivateKey.generate()
        people[who] = key
        label = "requester" if asking else "approver"
        public = key.public_key().public_bytes
        fmt = serialization.PublicFormat.SubjectPublicKeyInfo
        (folder/(label+".pub")).write_bytes(public(pem,fmt))
        (folder/(label+".spki-sha256")).write_text(auth.digest(public(der,fmt)))
        if asking:
            signatures["requester"] = key.sign(requester.request_message(dep.SWITCHED,approval)).hex()
        else:
            (folder/"custody").write_text("offline-independent")
            signatures["approvals"][who] = key.sign(dep.SWITCHED.encode()+b"\0"+approval).hex()
    (root/"approval.json").write_bytes(approval)
    (root/"signatures.json").write_bytes(canon(signatures))
    archive = root/"archive.json"
    pilot = SimpleNamespace(configured_nodes=lambda s:s["nodes"],active_configured_nodes=lambda s:s["nodes"][1:],
        worker_rotation=SimpleNamespace(_regular=Path.read_bytes,_require_settled_archive=lambda p:p.stat(),
                                        _history_bytes=lambda p,limit:p.read_bytes()),
        _load_revocations=lambda p:{doc["oldCertificate"],doc["nextCertificate"]},_canonical_json=canon,
        _batch_archive_path=lambda *a:archive,_batch_material=lambda p:(raw,batch,bundles),
        _load_batch_journal=lambda p:journal)
    pilot.node_certificate_path = lambda path, state, node: root / (node["nodeId"] + ".pem")
    for name in left:
        (root / (name+".pem")).write_bytes(bundles[name][2]["node-cert.pem"])
    (root/"control-key.pem").write_bytes(signing.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    # Exercise a later revocation of a fully finalized fleet in a rolled-back branch.
    # Only hardware attestation and CP file layout are substituted here.
    import node_transition_closure as closure
    terminal = dict(journal, phase="finalized")
    terminal_raw = canon(terminal)
    closed = dict(doc, journalSHA256=auth.digest(terminal_raw))
    body = dict(schemaVersion="saintvision-lan-finalized-batch:3", batchManifest=raw.decode(),
                journalRaw=canon(journal).decode(), terminalJournalRaw=terminal_raw.decode(),
                nodeFinalizations={n:commits[n].decode() for n in ids})
    initial = canon(dict(body,controlSignature=signing.sign(canon(body)).hex()))
    archive.write_bytes(initial)
    marker = root/"terminal.json"
    marker.write_bytes(terminal_raw)
    pilot._batch_journal_path = lambda path: marker
    pilot._current_finalized_batch = lambda *args: signing
    pilot.worker_rotation._immutable = lambda location,data,publish: location.write_bytes(data)
    with monkeypatch.context() as patch, c.transaction(force_rollback=True):
        checked = []
        patch.setattr(closure, "verify_device_finalization", lambda c,s,v,*args: checked.append(v["nodeId"]))
        operation = uuid4()
        c.execute("INSERT INTO sv_transition.operations VALUES (%s,%s,repeat('a',64),'fixture',NULL,repeat('b',64),'complete')",
                  (operation, env.tenant + "/" + env.epoch))
        for n in ids:
            c.execute("INSERT INTO sv_transition.closed_node_steps VALUES (%s,%s,%s,2,%s)",
                      (operation,n,bundles[n][1]["nextNodeCertificateSHA256"],auth.digest(commits[n])))
        with pytest.raises(ValueError, match="missing signed renewal"):
            from node_work_preflight import before_regular_batch
            before_regular_batch(state,left,pilot=pilot,path=root,revocations=root)
        with pytest.raises(ValueError,match="ordinary finalized"):
            dep.close_after_finalized(c,pilot,root,state,terminal,(raw,batch,bundles),doc,
                                      auth.digest(approval),set(left),apply=False)
        dep.close_after_finalized(c,pilot,root,state,terminal,(raw,batch,bundles),closed,
                                  auth.digest(receipt.canonical(closed)),set(left),apply=False)
        assert checked == ids and archive.read_bytes() == initial
        assert not dep.departure_path(archive, closed).exists()
        # The dry run now owns the admission lock until this transaction ends.
        with pytest.raises(ValueError, match="membership writer busy"):
            before_regular_batch(state,left,pilot=pilot,path=root,revocations=root)
        closed_raw = receipt.canonical(closed)
        closed_sigs = dict(requester=people[doc["requester"]].sign(
            requester.request_message(dep.SWITCHED,closed_raw)).hex(),
            approvals={who:key.sign(dep.SWITCHED.encode()+b"\0"+closed_raw).hex()
                       for who,key in people.items() if who != doc["requester"]})
        (root/"approval.json").write_bytes(closed_raw)
        (root/"signatures.json").write_bytes(canon(closed_sigs))
        for _ in range(2):
            approved, sha, live, _ = dep.authorize(c,pilot,root,state,terminal,(raw,batch,bundles),
                                                   root,root,apply=True)
            dep.close_after_finalized(c,pilot,root,state,terminal,(raw,batch,bundles),approved,sha,live,apply=True)
            assert archive.read_bytes() == initial
            assert set(dep.after_abort(c,pilot,root,state,initial,bundles)) == set(left)
            with pytest.raises(ValueError,match="different abort predecessor"):
                dep.after_abort(c,pilot,root,state,initial+b" ",bundles)
        # Another loss after closure and before the next batch must consume fresh votes.
        second = left[0]
        survivors = left[1:]
        c.execute("UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s AND node_id=%s",
                  (env.tenant, second))
        revoke_channel(c,NodePrincipal(env.tenant,second),expected_version=2)
        second_state = dict(state, nodes=[dict(n) for n in state["nodes"]])
        second_state["nodes"][1].update(credentialRevoked=True,credentialRevocationReason=doc["reason"])
        patch.setattr(pilot, "active_configured_nodes", lambda s:s["nodes"][2:])
        patch.setattr(pilot, "_load_revocations", lambda p:{
            bundles[n][1][field] for n in (old,second)
            for field in ("currentNodeCertificateSHA256","nextNodeCertificateSHA256")})
        extra = (pilot,root,second_state,terminal,(raw,batch,bundles))
        with pytest.raises(ValueError,match="approved history"):
            dep.authorize(c,*extra,root,root,apply=True)
        new = dep.draft(c,*extra,SimpleNamespace(requester=doc["requester"],automatic_cause="fixture",
                        departure=root,previous_archive=None,revocations=root))
        assert new["previousApprovalSHA256"] == sha and new["authorization"] != closed["authorization"]
        new_raw = receipt.canonical(new)
        (root/"approval.json").write_bytes(new_raw)
        from cryptography.exceptions import InvalidSignature
        with pytest.raises((InvalidSignature,ValueError)):
            dep.authorize(c,*extra,root,root,apply=True)

        new_sigs = dict(requester=people[doc["requester"]].sign(
            requester.request_message(dep.SWITCHED,new_raw)).hex(),
            approvals={who:key.sign(dep.SWITCHED.encode()+b"\0"+new_raw).hex()
                       for who,key in people.items() if who != doc["requester"]})
        (root/"signatures.json").write_bytes(canon(new_sigs))
        new_doc, new_sha, live, _ = dep.authorize(c,*extra,root,root,apply=True)
        dep.close_after_finalized(c,*extra,new_doc,new_sha,live,apply=True)
        assert set(dep.after_abort(c,pilot,root,second_state,initial,bundles)) == set(survivors)
        assert len(dep.history(c,second_state)) == 2
        (root/"approval.json").write_bytes(approval)
        (root/"signatures.json").write_bytes(canon(signatures))
    missing = root / (left[0]+".json")
    missing.unlink()
    assert dep.commit_bytes(pilot, root, root, bundles, journal) == commits
    with pytest.raises(ValueError, match="missing original"):
        dep.commit_bytes(pilot, root, root, bundles, dict(journal,phase="finalized"))
    assert not missing.exists()
    with c.transaction():
        proposed = dep.draft(c, pilot, root, state, journal, (raw,batch,bundles),
                             SimpleNamespace(requester=doc["requester"], automatic_cause="fixture",
                                             departure=root, previous_archive=None, revocations=root))
        for field in doc.keys() - {"issuedAt","expires","authorization"}:
            assert proposed[field] == doc[field]
    args = (pilot,root,state,journal,(raw,batch,bundles),root,root)
    with c.transaction():
        assert dep.authorize(c,*args,apply=False)[2] == set(left)
        assert c.execute("SELECT count(*) FROM inv.renewal_departures WHERE tenant=%s",(env.tenant,)).fetchone()==(0,)
    with c.transaction():
        with psycopg.connect(env.owner) as competing:
            competing.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(env.tenant+"/"+env.epoch,))
            with pytest.raises(ValueError,match="membership writer busy"):
                dep.authorize(c,*args,apply=True)
        assert c.execute("SELECT count(*) FROM inv.renewal_departures WHERE tenant=%s",(env.tenant,)).fetchone()==(0,)
    with c.transaction():
        d, sha, live, _ = dep.authorize(c,*args,apply=True)
        assert live == set(left)
        assert dep.authorize(c,*args,apply=True)[1] == sha
        body = dict(batchManifest=raw.decode(),journalRaw=canon(journal).decode(),departureApprovalSHA256=sha)
        archive.write_bytes(canon(dict(body,controlSignature=signing.sign(canon(body)).hex())))
        dep.close_record(c,d,archive.read_bytes())
    from node_work_preflight import before_regular_batch
    from node_transition_closure import record_renewed_devices
    operation = uuid4()
    c.execute("INSERT INTO sv_transition.operations VALUES (%s,%s,repeat('a',64),'fixture',NULL,repeat('b',64),'complete')",
              (operation, env.tenant + "/" + env.epoch))
    for n in ids:
        c.execute("INSERT INTO sv_transition.closed_node_steps VALUES (%s,%s,%s,1,repeat('a',64))",
                  (operation,n,bundles[n][1]["currentNodeCertificateSHA256"]))
    with c.transaction():
        record_renewed_devices(c,state,bundles,{n:commits[n].decode() for n in left},pilot=pilot,path=root)
    for version in (3,4):
        before_regular_batch(state,left,pilot=pilot,path=root,revocations=root,leaf_seconds=7200)
        successor = {}
        for name in left:
            principal = NodePrincipal(env.tenant,name)
            leaf = fixture_leaf(env,principal,keys[name],version)
            assert provision_channel(c,principal,epoch=env.epoch,endpoint="https://192.0.2.3",
                                     certificate_der=leaf.public_bytes(der),expected_version=version-1) == version
            successor[name] = None,dict(targetChannelVersion=version,
                                         nextNodeCertificateSHA256=leaf.fingerprint(hashes.SHA256()).hex()),None
        with c.transaction():
            record_renewed_devices(c,state,successor,{n:f"synthetic-{n}-{version}" for n in left},
                                   pilot=pilot,path=root)
        stored = dict(c.execute("SELECT node_id,max(channel_version) FROM sv_transition.closed_node_steps "
                                "WHERE operation=%s GROUP BY node_id",(operation,)).fetchall())
        assert stored == {old:1, **dict.fromkeys(left,version)}
    with pytest.raises(ValueError,match="local revocation markers missing"):
        before_regular_batch(dict(state, nodes=state["nodes"][1:]),left,pilot=pilot,path=root,revocations=root)
    cert_path = root / (left[0]+".pem")
    prior = cert_path.read_bytes()
    cert_path.write_bytes(fixture_leaf(env, NodePrincipal(env.tenant,left[0]),keys[old],5).public_bytes(pem))
    with pytest.raises(ValueError,match="revoked device key"):
        before_regular_batch(state,left,pilot=pilot,path=root,revocations=root)
    cert_path.write_bytes(prior)
    archive.unlink()
    with pytest.raises(FileNotFoundError):
        before_regular_batch(state,left,pilot=pilot,path=root,revocations=root,leaf_seconds=7200)
