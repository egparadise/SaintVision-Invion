"""Preserve a closed bootstrap publication and attest one co-located replacement."""
import json
import os
from pathlib import Path
import re
from cryptography import x509

from node_contribution_approval import canonical, load, verify, verify_installed
from node_fixed_files import read
from node_transition_approval import HEX, TRUST, digest, require, secure, unique

LEAF = "leaf-rotation.json"
FIRST = "first-fixed-finalized.json"
ARCHIVES = "leaf-rotation-finalized"
TREES = (ARCHIVES, "release-history", "leaf-rotation-backup")
KIND = "contribution-replacement"


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique)


def regular(path):
    info = secure(path).stat()
    require(path.is_file() and info.st_nlink == 1 and info.st_size <= 1024**2, "unsafe history")
    return path.read_bytes()


def inventory(root):
    require(not os.path.lexists(root / (LEAF + ".next")), "unsettled publication")
    files = {}

    def collect(path):
        require(not path.name.endswith(".next"), "unfinished history")
        if secure(path).is_dir():
            for child in path.iterdir():
                collect(child)
        else:
            files[path.relative_to(root).as_posix()] = regular(path)

    for name in (LEAF, FIRST, *TREES):
        if os.path.lexists(root / name):
            collect(root / name)
    return files


def preserve(root, files):
    from node_created_start import record
    for name, raw in files.items():
        path = root / name
        directory = root
        for component in Path(name).parts[:-1]:
            directory = directory / component
            directory.mkdir(mode=0o700, exist_ok=True)
            secure(directory)
        secure(path.parent)
        record(path, raw)
    require(inventory(root) == files, "copied history differs")


def retirement_record(old, raw):
    import fixed_worker_leaf_rotation as fixed
    tenant, epoch, node = (old[k] for k in ("tenant", "epoch", "node"))
    archive = decode(raw)
    batch = decode(archive["batchManifest"])
    step = archive["nodeFinalizations"][node].encode()
    attestation = decode(step)
    evidence = decode(attestation["evidence"])
    manifest = evidence["rotationManifest"].encode()
    material = {k: v.encode() for k, v in evidence["files"].items()}
    signature = bytes.fromhex(archive.pop("controlSignature"))
    control = x509.load_pem_x509_certificate(material["control-cert.pem"])
    control.public_key().verify(signature, (json.dumps(archive, ensure_ascii=False, sort_keys=True,
                                                     separators=(",", ":")) + "\n").encode())
    terminal = decode(archive["terminalJournalRaw"])
    require(archive["schemaVersion"] == "saintvision-lan-finalized-batch:3"
            and terminal["phase"] == "finalized"
            and decode(archive["journalRaw"]) == dict(terminal, phase="switched")
            and batch["tenantId"] == tenant and batch["recoveryEpoch"] == epoch
            and [r["proposalDigest"] for r in batch["nodes"] if r["nodeId"] == node] == [digest(manifest)],
            "retirement differs")
    verified = fixed.verify_finalized_attestation(attestation, manifest, material)
    return archive, batch, step, evidence, material, verified


def server_closure(cur, old, channel, archive, step):
    tenant, epoch, node = (old[k] for k in ("tenant", "epoch", "node"))
    row = cur.execute("""SELECT s.channel_version,s.certificate_sha256,s.evidence_digest,o.phase
        FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o USING(operation)
        WHERE o.scope=%s AND s.node_id=%s ORDER BY s.channel_version DESC LIMIT 1 FOR SHARE OF s,o""",
        (tenant + "/" + epoch, node)).fetchone()
    require(row and tuple(row.values()) == (channel["version"], channel["certificate_sha256"],
                                            digest(step), "complete"), "server closure differs")
    require(cur.execute("""SELECT 1 FROM sv_transition.membership_additions m
        JOIN sv_transition.successor_batches b ON b.kind='membership' AND b.authority_id=m.grant_id
        WHERE m.tenant=%s AND m.epoch=%s AND m.phase='handed-over' AND cardinality(m.after_nodes)=5
        AND b.phase='accepted' AND b.candidate_digest=%s FOR SHARE OF m,b""",
        (tenant, epoch, digest(archive["batchManifest"].encode()))).fetchone(), "bootstrap retirement required")


def closed(cur, old, channel, raw, files, layout):
    from node_fixed_runtime import stable_context, journal_floor, expected_floor
    tenant, epoch, node = (old[k] for k in ("tenant", "epoch", "node"))
    archive, batch, step, evidence, material, verified = retirement_record(old, raw)
    journal = verified["journal"]
    rotation = journal["rotationId"]
    attestation = decode(step)
    require(re.fullmatch("[a-f0-9]{32}", rotation) and rotation == batch["batchId"]
            and journal["phase"] == "finalized" and journal["restartRequired"] is False
            and journal["peerSchemaVersion"] == 4 and journal["targetChannelVersion"] == channel["version"]
            and verified["journalRaw"].encode() == files[LEAF]
            and files[f"{ARCHIVES}/{rotation}.json"] == attestation["evidence"].encode()
            and stable_context(journal["targetContext"]) == stable_context(
                dict(host=canonical(old), layout=layout)), "final target differs")
    first = decode(files[FIRST])
    require((first["tenant"], first["epoch"], first["node"]) == (tenant, epoch, node)
            and any(name.startswith(ARCHIVES + "/") and digest(data) == first["result"]
                    and decode(data)["journal"]["proposalDigest"] == first["proposal"]
                    and decode(data)["journal"]["targetChannelVersion"] == first["version"]
                    for name, data in files.items()), "first publication differs")
    for live, prior in (("node-cert.pem", "node-cert.pem"), ("ca.pem", "ca.pem"),
                        ("peer-policy.json", "peer-policy-final.json")):
        require(read(old, live) == material[prior], "retired credentials differ")
    require(journal_floor(old) == expected_floor(material["peer-policy-final.json"]), "peer floor differs")
    server_closure(cur, old, channel, archive, step)
    return dict(attestation=digest(step), retirement=digest(raw), journal=digest(files[LEAF]),
                inventory=digest(canonical({k: digest(v) for k, v in files.items()})))


def history(cur, old, channel, root, *, retirement=None, copy=False, partial=False):
    from node_created_start import record
    if hasattr(cur, "device_history"):
        return cur.device_history(old, channel, root, copy=copy, partial=partial)
    prior = Path(old["workerRoot"])
    files, target = inventory(prior), inventory(root)
    managed = cur.execute("SELECT to_regclass('sv_transition.closed_node_steps') AS tab").fetchone()["tab"]
    if not files:
        require(not managed and not target and retirement is None, "missing bootstrap history")
        return None
    require(managed and all(files.get(k) == v for k, v in target.items()), "foreign history")
    local = root / "retirement.json"
    raw = regular(retirement or local)
    layout = root / "previous.json"
    if not layout.exists():
        layout = Path(old["configSource"]) / "transition-layout/layout.json"
    result = closed(cur, old, channel, raw, files, regular(layout))
    if retirement:
        require(not os.path.lexists(retirement.with_name(retirement.name + ".next")), "unsettled retirement")
        record(local, raw)
    if copy:
        preserve(root, files)
    elif not partial:
        require(files == target, "incomplete history")
    return result


def revalidate(cur, plan, **options):
    actual = history(cur, plan["previousHost"], plan["channel"], Path(plan["host"]["workerRoot"]), **options)
    require(actual == plan.get("history"), "approved history changed")


def admitted(root, journal, live=None):
    from node_fixed_runtime import stable_context
    plan = load(root / "proposal.json")
    verify_installed(root, plan["start"])
    require(plan["history"]["journal"] == digest(regular(root / LEAF))
            and decode(regular(root / LEAF)) == journal and journal["phase"] == "finalized",
            "unapproved publication")
    if live is not None:
        require(stable_context(live) == stable_context(dict(host=canonical(plan["host"]),
                                                           layout=canonical(plan["layout"]))),
                "replacement binding differs")
    return True


def resolve(cur, tenant, node, epoch, prior, previous, *, publish=None):
    """Only the server anchor plus the exact independently signed receipt can move a scope."""
    version, certificate, step = prior
    require(HEX.fullmatch(step), "bad closure")
    home = TRUST / "contribution-replacements"
    path = home / (step + ".json")
    rows = cur.execute("""SELECT detail FROM public.audit_events WHERE tenant_id=%s
        AND actor_type='system' AND action=%s AND outcome='allow' AND target_type='node'
        AND target_id=%s AND detail->>'attestation'=%s""",
        (tenant, "node.provision." + KIND, node, step)).fetchall()
    if publish is None and not rows and not os.path.lexists(path):
        return previous
    if publish is not None:
        from node_created_start import record
        secure(TRUST)
        home.mkdir(mode=0o700, exist_ok=True)
        record(secure(home) / path.name, canonical(publish))
    receipt = load(path)
    plan = receipt["proposal"]
    verify(plan, receipt["issuer"], receipt["votes"])
    if "stage" in plan:
        from cryptography.hazmat.primitives import hashes
        import node_contribution_wire as wire
        wire.check_plan(plan, wire.votes(receipt["stage"]))
        leaf = x509.load_pem_x509_certificate(receipt["certificate"].encode("ascii"))
        require(leaf.fingerprint(hashes.SHA256()).hex() == certificate
                and wire.checked(leaf.public_key(), "installed", receipt["device"]) == wire.receipt(plan),
                "missing device confirmation")
    host, old, ch = plan["host"], plan["previousHost"], plan["channel"]
    current = host["container"]
    require((old["tenant"], old["node"], old["epoch"], old["container"]) == (tenant, node, epoch, previous)
            and host == dict(old, container=current, workerRoot=host["workerRoot"], layout=host["layout"])
            and HEX.fullmatch(current) and current != previous and plan["history"]["attestation"] == step
            and (ch["version"], ch["certificate_sha256"]) == (version, certificate)
            and plan["start"]["previous"] == previous and plan["start"]["container"] == current
            and plan["start"]["operation"] == plan["operation"], "replacement lineage differs")
    detail = dict(attestation=step, approval=plan["operation"], receipt=digest(canonical(receipt)),
                  previous=previous, current=current, certificate=certificate, version=version, epoch=epoch)
    if publish is not None and not rows:
        from provision_node_execution import audit
        actor = cur.execute("SELECT session_user AS actor").fetchone()["actor"]
        audit(cur, actor, (tenant, node), KIND, "approved contribution", detail)
    else:
        require(len(rows) == 1 and rows[0]["detail"] == dict(detail, reason="approved contribution"),
                "server replacement evidence missing or conflicting")
    return current


def link(cur, plan, *, publish=False):
    if hasattr(cur, "device_history"):
        return  # Only the control host publishes after authenticating the device response.
    if plan.get("history"):
        old, host, ch = plan["previousHost"], plan["host"], plan["channel"]
        root = Path(host["workerRoot"])
        receipt = dict(proposal=plan, issuer=load(root / "issuer.json"),
                       votes=[load(root / f"vote{i}.json") for i in (1, 2)]) if publish else None
        prior = (ch["version"], ch["certificate_sha256"], plan["history"]["attestation"])
        require(resolve(cur, old["tenant"], old["node"], old["epoch"], prior, old["container"],
                        publish=receipt) == host["container"], "replacement not committed")
