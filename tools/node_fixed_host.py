"""Verify the signed host binding before and after observing a non-root node."""
from pathlib import Path
import os
import stat
import secrets
import subprocess

from node_fixed_backup import signed_document
from node_signed_layout import inspect_projection, validate, verify_credential_directory
from node_transition_approval import HEX, TRUST, digest, require, secure

PURPOSE = "saintvision/node-fixed-host-target/v4"
FIELDS = {"purpose","expires","node","tenant","epoch","generation","workerRoot","container","layout",
          "configSource","stateSource","configObject","stateObject","executable"}


def marked(root):
    # A damaged or dangling fixed binding must still select the rejecting fixed path.
    return any(os.path.lexists(root / name) for name in ("fixed-host.json","fixed-host.sig"))


def object_id(directory, uid):
    secure(directory.parent)
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o022, "signed source must be a directory")
    return [info.st_dev, info.st_ino]


def founding_objects(config, *, create=False):
    from contextlib import ExitStack
    from node_fixed_files import marker_object
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    with ExitStack() as stack:
        secure(config)
        result = []
        fd = None
        held = []
        for name,uid in ((config,0),("state",1000),("journal",1000)):
            child = os.open(name,flags,dir_fd=fd)
            stack.callback(os.close,child)
            info = os.fstat(child)
            require(info.st_uid == uid and not info.st_mode & 0o022 and
                    (name!="journal" or stat.S_IMODE(info.st_mode)==0o700), "unsafe source")
            held.append((fd,name,info))
            result.append(marker_object(child,create=create))
            fd=child
        for parent,name,info in held:
            require(os.path.samestat(info,os.stat(name,dir_fd=parent,follow_symlinks=False)), "source replaced")
        return result


def check_objects(objects):
    require(len(objects)==3 and all(type(o) is dict and set(o)=={"inode","markerInode","markerSha256"}
            and all(type(o[k]) is int and o[k]>0 for k in ("inode","markerInode"))
            and HEX.fullmatch(o["markerSha256"]) for o in objects)
            and len({o["markerSha256"] for o in objects})==3, "invalid founding objects")


def check_sources(binding):
    config,state = Path(binding["configSource"]),Path(binding["stateSource"])
    if "journalObject" in binding:
        expected = [binding[k+"Object"] for k in ("config","state","journal")]
        check_objects(expected)
        require(state == config/"state" and founding_objects(config)==expected, "changed founding storage")
    else:
        require(object_id(config,0)==binding["configObject"] and object_id(state,1000)==binding["stateObject"],
                "configured source identity changed; signed relocation required")


def check_binding(binding):
    """Same closed shape for live hosts, offline signatures and renewal archives."""
    from node_signed_layout import volume_binding, canonical, PC5_ROOT
    require(type(binding) is dict and FIELDS <= set(binding), "incomplete host")
    extra = volume_binding(binding["configSource"])
    objects = [binding["configObject"],binding["stateObject"]]
    if "journalObject" in binding:
        check_objects([*objects,binding["journalObject"]])
        extra["journalObject"]=binding["journalObject"]
    else:
        require(all(type(o) is list and len(o)==2 and all(type(i) is int and i>0 for i in o)
                    for o in objects), "invalid legacy binding")
    require(set(binding) == FIELDS | set(extra)
            and ("volume" in extra) == (binding["workerRoot"] == PC5_ROOT + "/worker")
            and ("volume" in extra) == (binding["stateSource"] == PC5_ROOT + "/config/state")
            and canonical({k:binding[k] for k in extra}) == canonical(extra)
            and HEX.fullmatch(binding["executable"]), "signed host binding differs")


def inspect_target(root, trust=TRUST, *, admitted_at=None):
    secure(root)
    raw = secure(root/"fixed-host.json").read_bytes()
    binding = signed_document(raw, secure(root/"fixed-host.sig").read_bytes(), PURPOSE, trust, at=admitted_at)
    check_binding(binding)
    require(binding["workerRoot"] == str(root), "wrong worker root")
    config = Path(binding["configSource"])
    state = Path(binding["stateSource"])
    check_sources(binding)
    approval = secure(config/"transition-layout"/"layout.json").read_bytes()
    require(digest(approval) == binding["layout"], "installed layout digest differs")
    signature = secure(config/"transition-layout"/"layout.sig").read_bytes()
    entry, gid = inspect_projection(binding["container"])
    layout = validate(approval, signature, trust, node=binding["node"], tenant=binding["tenant"],
                      epoch=binding["epoch"], generation=binding["generation"], container=entry, socket_gid=gid, admitted_at=admitted_at)
    require(layout["configSource"] == str(config) and layout["stateSource"] == str(state),
            "signed mount sources differ from the host binding")
    if "storage" in layout:
        from node_signed_layout import check_storage_source
        check_storage_source(layout["storage"], root, trust)
    verify_credential_directory(layout, entry["Config"]["Cmd"])
    return binding, entry


def _observe_once(root, nonce, trust, prior=None):
    import peer_policy_phase as phase

    require(isinstance(nonce,str) and HEX.fullmatch(nonce), "fresh floor nonce required")
    binding, entry = inspect_target(root, trust)
    require(entry["running"] is True and entry["restarting"] is False and entry["status"] == "running",
            "fixed serving process is unavailable")
    cert_path = secure(Path(binding["configSource"])/"node-cert.pem")
    cert = cert_path.read_bytes()
    args = ["exec",binding["container"],"/inv-node","--observe-peer-policy-floor",
            "--fixed-layout-generation",str(binding["generation"]),"--tenant",binding["tenant"],
            "--node",binding["node"],"--epoch",binding["epoch"],"--state","/state/journal",
            "--peer-policy","/state/peer-policy.json","--tls-cert","/config/node-cert.pem",
            "--tls-key","/config/node-key.pem","--peer-floor-nonce",nonce]
    stream = dict(stdin=subprocess.DEVNULL)
    signing_cert = cert
    if prior is not None:
        signing_cert, witness = prior
        require(digest(cert) == witness["DiskCertificate"], "published certificate changed")
        args.insert(1, "-i")
        args.append("--fixed-prior-floor")
        stream = dict(input=phase.canonical(witness))
    result = subprocess.run(["/usr/bin/docker","--host","unix:///var/run/docker.sock",*args],
                            **stream, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=15, env={"PATH":"/usr/bin:/bin","HOME":"/nonexistent"})
    if result.returncode != 0:
        # Only enumerated categories leave custody. Unknown errors remain terminal.
        error = (result.stderr or b"").strip()
        category = "docker" if result.returncode in (125, 126, 127) else "unknown"
        if error.startswith(b"NODE-0041:"):
            category = "floor"
        elif error.startswith(b"NODE-0005:"):
            category = "arguments"
        raise ValueError("fixed floor observation failed (" + category + ")")
    require(0 < len(result.stdout) <= 65536, "fixed floor observation failed (response)")
    proof = phase.strict(result.stdout)
    scope = {"tenantId":binding["tenant"],"nodeId":binding["node"],"epoch":binding["epoch"]}
    phase.verify_floor(proof,signing_cert,scope,nonce=nonce)
    require(proof["servingPID"] == 1 and proof["journalUID"] == 1000
            and proof["servingExecutableSHA256"] == binding["executable"], "fixed process evidence differs")
    require((binding,entry) == inspect_target(root,trust) and cert == secure(cert_path).read_bytes(),
            "fixed process or custody changed during observation")
    stable = {k:v for k,v in proof.items() if k not in {"nonce", "observedAt", "nodeSignature"}}
    return (binding, entry, stable), proof


def observe(root, nonce, trust=TRUST, *, prior=None):
    from node_fixed_files import stable_read
    require(isinstance(nonce,str) and HEX.fullmatch(nonce), "fresh floor nonce required")
    challenges = iter((secrets.token_hex(32), nonce))
    return stable_read(lambda: _observe_once(root, next(challenges), trust, prior), timeout=30)


def missing_recovery_floor(root):
    """Stable operator codes only for verifiable interruption boundaries."""
    import json
    from node_fixed_files import read as read_bound
    from node_transition_approval import unique
    active = root/"overlap-recovery"/"active.json"
    if not active.exists():
        return None
    key = json.loads(secure(active).read_bytes(),object_pairs_hook=unique)
    journal = json.loads(secure(root/"leaf-rotation.json").read_bytes(),object_pairs_hook=unique)
    if journal["proposalDigest"] != key["proposal"] or journal["phase"] != "finalizing":
        return None
    binding,entry = inspect_target(root)
    if entry["status"] == "exited" and not entry["running"] and not entry["restarting"]:
        return 43
    from uuid import UUID
    attempt = str(UUID(key["attemptId"]))
    raw = secure(root/"overlap-recovery"/("ATTEMPT-"+attempt)/"grant.json").read_bytes()
    grant = json.loads(raw,object_pairs_hook=unique)
    if entry["running"] and digest(read_bound(binding,"peer-policy.json")) == grant["finalPolicySha256"]:
        return 42
    return None


def inspect_recovery_settlement(args, worker, rotation, runtime):
    import peer_policy_phase as phase
    from uuid import UUID

    attempt = UUID(args.attempt_id)
    require(attempt.version == 4 and str(attempt) == args.attempt_id
            and HEX.fullmatch(args.grant_sha256) and HEX.fullmatch(args.nonce),
            "invalid recovery settlement query")
    root = secure(args.worker_root)
    from node_overlap_authorization import authorized, attempt_record_sha256
    home = root/"overlap-recovery"
    folder = home/("ATTEMPT-" + str(attempt))
    with runtime.exclusive(root/"recovery-publication.lock", existing_only=True), runtime.exclusive(
            root/"leaf-rotation.lock", existing_only=True):
        proposal = worker._regular(args.bundle/"rotation.json")
        proposal_hash = digest(proposal)
        raw = worker._history_bytes(folder/"grant.json")
        signature = worker._history_bytes(folder/"signature.json")
        grant, _ = authorized(raw, signature, TRUST)
        require(grant["attemptId"] == args.attempt_id and digest(raw) == args.grant_sha256
                and grant["proposalSha256"] == proposal_hash, "different recovery settlement")
        head = phase.strict(worker._history_bytes(home/(proposal_hash+".head")))
        require(head == dict(attemptId=args.attempt_id, recordSha256=attempt_record_sha256(raw, signature))
                and phase.strict(worker._history_bytes(home/"active.json")) ==
                dict(attemptId=args.attempt_id, proposal=proposal_hash), "recovery attempt was superseded")
        settled = rotation.verify_settled(root)
        journal = phase.strict(worker._history_bytes(root/"leaf-rotation.json"))
        require(journal["proposalDigest"] == proposal_hash and journal["phase"] == "finalized"
                and digest(phase.canonical(journal["receipt"])) == grant["installationSha256"],
                "settled recovery journal differs")
        floor = observe(root, args.nonce)
        phase.match_floor(floor, phase.strict(proposal), "final")
        receipt = dict(attemptId=args.attempt_id, grantSha256=args.grant_sha256,
                       archiveSHA256=settled["archiveSHA256"], proposalDigest=proposal_hash)
        marker = folder/"completed.json"
        if not os.path.lexists(marker):
            # Only the owning publisher, after admission, can record this intent.
            # Fence-only admission is insufficient to claim a pre-existing archive.
            require(worker._history_bytes(folder/"applying.json") == phase.canonical(head),
                    "no publication intent for this recovery attempt")
        worker._immutable(marker, phase.canonical(receipt), publish=True)
        return dict(attemptId=args.attempt_id, grantSha256=args.grant_sha256,
                    archiveSHA256=receipt["archiveSHA256"], journal=journal, floor=floor)


def dispatch(args):
    if args.command == "observe-floor":
        return observe(args.worker_root,args.nonce)
    commands = {"inspect-source","inspect-install","install","resume-publication","verify-settled","finalize","attest-finalized","inspect-recovery-settlement","recover-final-publication"}
    require(args.command in commands,"unsupported signed fixed layout operation")
    import fixed_worker_leaf_rotation as worker
    import fixed_worker_plain_rotation as rotation
    import node_fixed_runtime as runtime

    root = args.worker_root
    import peer_policy_phase as phase
    if args.command in {"inspect-source","inspect-install","install","resume-publication","finalize","recover-final-publication"}:
        from node_host_container import require_paused
        require_paused(root)
    runtime.activate(root)
    worker.runtime_preflight()
    if args.command == "inspect-source":
        from node_fleet_preflight import inspect_source
        return inspect_source(args, runtime)
    if args.command == "inspect-install":
        from node_fleet_preflight import inspect_install
        return inspect_install(args, worker, runtime)
    if args.command == "install":
        from node_fleet_preflight import before_install
        before_install(args, worker)
    if args.command == "inspect-recovery-settlement":
        return inspect_recovery_settlement(args, worker, rotation, runtime)
    with runtime.exclusive(root/"recovery-publication.lock"):
        if args.command == "recover-final-publication":
            from node_overlap_worker import PublicationFence
            grant = PublicationFence(args,worker)
            grant.accept(register=args.fence_only)
            if args.fence_only:
                return dict(attemptId=grant.grant["attemptId"],grantSha256=digest(grant.raw))
            worker._immutable(grant.folder/"applying.json", phase.canonical(
                dict(attemptId=grant.grant["attemptId"], recordSha256=grant.record)), publish=True)
            result = guarded_final_publication(args,worker,rotation,runtime,recovery=grant)
            return grant.complete(result["archiveSHA256"])
        active = root/"overlap-recovery"/"active.json"
        if active.exists():
            import peer_policy_phase as phase
            from uuid import UUID
            key = phase.strict(worker._history_bytes(active))["attemptId"]
            require(str(UUID(key)) == key and
                    (active.parent/("ATTEMPT-"+key)/"completed.json").is_file(),
                    "recovery is unfinished; keep assignments closed and use its signed attempt")
        return ordinary_dispatch(args,worker,rotation,runtime)


def ordinary_dispatch(args,worker,rotation,runtime):
    root = args.worker_root
    if args.command in ("install","finalize"):
        marker=root/"first-fixed-finalized.json"
        if os.path.lexists(marker):
            require(args.renewal_attempt and args.renewal_batch and args.stop_exchange,
                    "regular publication requires scoped CP stop exchange")
            runtime.prepare_stop(args,worker)
        elif (root/"leaf-rotation-finalized").exists() and any((root/"leaf-rotation-finalized").iterdir()):
            require(args.command=="finalize" and args.first_release is not None,
                    "prior publication without immutable first completion")

    if args.command == "install":
        from node_finalization_release import distinct_authorities
        distinct_authorities(worker._regular(args.bundle/"control-cert.pem"))
        return rotation.install(args.bundle,root,restart=runtime.restart,
                                superseded_bundle=args.supersede_expired_bundle)
    if args.command == "verify-settled":
        with worker._exclusive(root/"leaf-rotation.lock"):
            return rotation.verify_settled(root)
    if args.command == "attest-finalized":
        return worker.attest_finalized(args.bundle,root)
    return guarded_final_publication(args,worker,rotation,runtime)


def guarded_final_publication(args,worker,rotation,runtime,*,recovery=None):
    import json
    import peer_policy_phase as phase
    from node_finalization_release import finish_once,verify_node

    root = args.worker_root
    binding,_ = inspect_target(root)
    manifest_raw=worker._regular(args.bundle/"rotation.json")
    manifest=phase.strict(manifest_raw)
    identity = (binding["node"],binding["tenant"],binding["epoch"])
    require(identity==(manifest["nodeId"],manifest["tenantId"],manifest["recoveryEpoch"]),
            "signed finalization device scope differs")
    def resume():
        return rotation.resume_publication(args.bundle,root,commit_receipt=args.commit_receipt)
    def finalize():
        if recovery is None:
            return rotation.finalize(args.bundle,root,args.commit_receipt,restart=runtime.restart)
        return rotation.finalize(args.bundle,root,args.commit_receipt,restart=recovery.restart,recovery=recovery)

    journal=phase.strict(worker._history_bytes(root/"leaf-rotation.json"))
    require(journal["proposalDigest"]==digest(manifest_raw) and journal["peerSchemaVersion"]==4,
            "fixed publication proposal differs")
    if args.command=="resume-publication" and journal["phase"] in ("installing","installed","restarted"):
        return resume()
    marker=root/"first-fixed-finalized.json"
    first=phase.strict(worker._history_bytes(marker)) if marker.exists() else None
    if first is not None:
        require(set(first)=={"node","tenant","epoch","version","proposal","result"} and
                (first["node"],first["tenant"],first["epoch"])==identity and HEX.fullmatch(first["result"]),
                "first fixed completion differs")
        if manifest["targetChannelVersion"]>first["version"]:
            if recovery is not None:
                finalize()
                with worker._exclusive(root/"leaf-rotation.lock"):
                    return rotation.verify_settled(root)
            return resume() if args.command=="resume-publication" else finalize()
        require(manifest["targetChannelVersion"]==first["version"] and first["proposal"]==digest(manifest_raw),
                "first fixed publication regressed")
        if args.command == "resume-publication" and journal["phase"] == "finalized":
            archive = root / "leaf-rotation-finalized" / (manifest["rotationId"] + ".json")
            evidence = worker._history_bytes(archive, limit=1024*1024)
            require(digest(evidence) == first["result"] and
                    phase.strict(evidence)["journalRaw"].encode() == worker._history_bytes(root/"leaf-rotation.json"),
                    "first completion and archived final journal differ")
            result = resume()
            with worker._exclusive(root/"leaf-rotation.lock"):
                settled = rotation.verify_settled(root)
                require(settled["archiveSHA256"] == first["result"], "restarted first completion differs")
            return result

    require(all((args.first_operation,args.first_batch_manifest,args.first_release,args.first_release_signature,
                 args.commit_receipt)), "first fixed finalization requires the per-device release and control commit")
    batch_raw=worker._regular(args.first_batch_manifest)
    batch=phase.strict(batch_raw)
    rows=[r for r in batch["nodes"] if r["nodeId"]==binding["node"]]
    require(len(rows)==1 and rows[0]["proposalDigest"]==digest(manifest_raw) and
            batch["batchId"]==manifest["rotationId"],"release batch and proposal differ")
    scope=dict(operation=args.first_operation,batch=digest(batch_raw),node=identity[0],tenant=identity[1],
               epoch=identity[2],generation=binding["generation"])
    proof=dict(raw=worker._regular(args.first_release),signature=worker._regular(args.first_release_signature),
               scope=scope,commit=worker._regular(args.commit_receipt),expected_commit=phase.commit_body(manifest,manifest_raw),
               control_certificate=worker._regular(args.bundle/"control-cert.pem"))
    proof["batch_nodes"] = [row["nodeId"] for row in batch["nodes"]]
    if args.command=="resume-publication":
        verify_node(**proof)
        return resume()

    def complete():
        finalize()
        with worker._exclusive(root/"leaf-rotation.lock"):
            actual=phase.strict(worker._history_bytes(root/"leaf-rotation.json"))
            require(actual["proposalDigest"]==digest(manifest_raw) and actual["phase"]=="finalized",
                    "fixed finalization was superseded before settlement")
            settled=rotation.verify_settled(root)
            return settled["archiveSHA256"]
    if recovery is not None:
        recovery.check()
    result=finish_once(root,apply=complete,**proof)
    if recovery is not None:
        recovery.check()
    body=dict(node=identity[0],tenant=identity[1],epoch=identity[2],version=manifest["targetChannelVersion"],
              proposal=digest(manifest_raw),result=result)
    worker._immutable(marker,phase.canonical(body),publish=True)
    return dict(finalized=True,channelVersion=body["version"],archiveSHA256=result)
