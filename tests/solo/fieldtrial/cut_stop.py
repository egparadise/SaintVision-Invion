"""The one case in which the owner stops one node by hand in the first renewal.

Its closing was cut after the final policy was placed and before the product stopped the container. The product's closing and its
resume-publication are both refused while the container runs. The stop is what the closing itself would have done next.

cut_stop.py server BATCH SLOT        PC3, root. The owner types the installation login. Reads only.
                                     Prints one line when the server agrees
cut_stop.py node SLOT LINE ...       the node's own host, root, within two minutes of that line. Stops that one container or nothing
cut_stop.py pc5 REPO BATCH LINE      the same for node5, inside the product's own manager

Every condition must be seen. A failed read or any other state ends here without a stop. It starts, changes and deletes nothing.
The line of PC3 is no permit and proves nothing about where it came from: the owner carries it by hand and compares it with the
screen of PC3, and nobody changes the assignments or the renewal from that line until the stop. The signed permit is the closing's own.
"중단" means that no stop was asked. "상태 미확인" means that one was, or may have been: the node may be off. From right before the
stop until the last line is written, every failure ends as the second.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

WORKER = (Path("/opt/saintvision/normal/deploy/lan"), Path("/opt/saintvision/worker"))      # Linux, node5's manager
LINE = re.compile(r"CUT_STOP_ALLOWED (node[1-5]) (nod_[0-9A-Z]{26}) ([0-9a-f]{64}) ([0-9]{10})")
FRESH = 120


class Told(ValueError):
    """One of our own fixed sentences. Of any other error only its type is shown."""


class Unsure(Exception):
    """A stop was asked, or may have been, and its outcome was not seen."""


asked = False               # true from right before the stop, and never false again unless the manager says that it asked none
UNSURE, REFUSED = 3, 4      # exit codes. 4 only from here, before any stop; 1 and the rest can also come from Docker or Python


def require(condition, text):
    if not condition:
        raise Told(text)


def modules():
    found = [str(p) for p in WORKER if (p / "fixed_worker_plain_rotation.py").is_file()]
    require(len(found) == 1, "one installed node package required")
    sys.path.insert(0, found[0])


def server(batch, slot):
    base = Path("/opt/saintvision/repo")
    sys.path[:0] = [str(base / p) for p in ("tools", "deploy/lan", "services/control-plane/src", "src", "contracts/proposed/fleet5-node-ca-r3", "fieldtrial")]
    import psycopg
    from departure_note import SCOPE, loads, now, read
    from node_departure_session import local_input
    from node_work_preflight import check_pending_work
    require(re.fullmatch("[0-9a-f]{64}", batch) and re.fullmatch("node[1-5]", slot), "batch and slot required")
    state, bundle, journal, members, gone = now()
    node = loads(read(SCOPE))["nodes"][slot]
    require(journal["batchDigest"] == batch and journal["phase"] == "switched", "the server is not between the switch and the closing of this renewal")
    require(node in members and node not in gone and node in journal["stagedNodeIds"], "this node is not a recorded member of this renewal")
    proposal = loads(read(bundle / "nodes" / node / "rotation.json"))
    saved = json.loads(read(state / "private-state.json"))
    # The owner types the login here. Of the saved settings only the trusted address is used.
    user, password = local_input()
    with psycopg.connect(saved["adminDSN"], user=user, password=password, connect_timeout=5, options="-csearch_path=pg_catalog,pg_temp") as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout='5s'")
        require(conn.execute("SELECT pg_get_userbyid(nspowner)=current_user FROM pg_namespace WHERE nspname='sv_transition'").fetchone() == (True,),
                "the installation login required")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (saved["tenantId"],))
        who = (saved["tenantId"], node)
        row = conn.execute("SELECT version,certificate_sha256,enabled,recovery_epoch::text FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s", who).fetchone()
        require(row == (proposal["targetChannelVersion"], proposal["nextNodeCertificateSHA256"], True, saved["epoch"]), "the server's channel of this node differs")
        closed = conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", who[:1]).fetchone()
        require(closed is not None, "the assignments could not be read")
        count, = conn.execute("SELECT count(*) FROM inv.project_nodes WHERE tenant_id=%s AND node_id=%s AND enabled", who).fetchone()
        require(closed == (True,) or count == 0, "work can still be assigned to this node")
        try:
            check_pending_work(conn, saved["tenantId"], [node])
        except ValueError:
            raise Told("this node still has work") from None
        require(conn.execute("SELECT count(*) FROM sv_transition.closed_node_steps WHERE node_id=%s AND channel_version=%s",
                             (node, proposal["targetChannelVersion"])).fetchone() == (0,), "this node is already closed on the server")
        conn.rollback()
    require(now()[2] == journal, "the renewal changed while it was read")
    print("CUT_STOP_ALLOWED", slot, node, batch, int(time.time()))


def fresh(found):
    require(-5 <= time.time() - int(found[4]) <= FRESH, "the line of PC3 is older than two minutes")


def node(slot, line, root, bundle, manifest, commit, release, signature):
    global asked
    modules()
    import fixed_worker_leaf_rotation as worker
    import fixed_worker_plain_rotation as rotation
    import node_fixed_runtime as runtime
    import peer_policy_phase as phase
    from node_finalization_release import verify_node
    from node_fixed_host import inspect_target
    from node_host_container import require_paused
    from node_transition_approval import digest
    found = LINE.fullmatch(line)
    require(found and found[1] == slot, "the line of PC3 for this slot required")
    root, bundle, manifest, commit, release, signature = map(Path, (root, bundle, manifest, commit, release, signature))
    names = ("node-cert.pem", "peer-policy.json", "ca.pem")

    def seen():
        """Everything that must be true, read anew. Returns what must still be the same right before the stop."""
        fresh(found)
        binding, entry = inspect_target(root)
        require(binding["node"] == found[2] and entry["running"] is True and entry["restarting"] is False and entry["status"] == "running",
                "another node, or it does not run")
        batch_raw, raw = worker._regular(manifest), worker._regular(bundle / "rotation.json")
        proposal, batch = phase.strict(raw), phase.strict(batch_raw)
        rows = [r for r in batch["nodes"] if r["nodeId"] == found[2]]
        require(digest(batch_raw) == found[3] and len(rows) == 1 and rows[0]["proposalDigest"] == digest(raw)
                and batch["batchId"] == proposal["rotationId"] and proposal["nodeId"] == found[2], "another renewal")
        require(not os.path.lexists(root / "first-fixed-finalized.json")
                and not os.path.lexists(root / "leaf-rotation-finalized" / (proposal["rotationId"] + ".json")), "this node is already closed")
        journal_raw = worker._history_bytes(root / "leaf-rotation.json")
        journal = phase.strict(journal_raw)
        require(journal["phase"] == "finalizing" and journal["restartRequired"] is True and journal["peerSchemaVersion"] == 4
                and journal["publicationIntent"] is True and journal["proposalDigest"] == digest(raw), "the closing was not cut at this point")
        files = {n: worker._regular(bundle / n) for n in ("node-cert.pem", "ca.pem", "peer-policy-final.json", "peer-policy-overlap.json", "control-cert.pem")}
        active = {n: worker._regular(root / n) for n in names}
        require(active == {"node-cert.pem": files["node-cert.pem"], "ca.pem": files["ca.pem"], "peer-policy.json": files["peer-policy-final.json"]},
                "the new settings are not completely in place")
        # The process itself still serves the overlap policy. With the final one the product closes it without a stop.
        require(runtime.journal_floor(binding) == runtime.expected_floor(files["peer-policy-overlap.json"]), "the process is not on the overlap policy")
        grant, commit_raw = worker._regular(release), worker._regular(commit)
        scope = dict(operation=json.loads(grant)["operation"], batch=digest(batch_raw), node=binding["node"], tenant=binding["tenant"],
                     epoch=binding["epoch"], generation=binding["generation"])
        verify_node(raw=grant, signature=worker._regular(signature), scope=scope, commit=commit_raw, expected_commit=phase.commit_body(proposal, raw),
                    control_certificate=files["control-cert.pem"], batch_nodes=[r["nodeId"] for r in batch["nodes"]])
        return binding["container"], entry["started"], journal_raw, sorted(active.items())

    require_paused(root)
    runtime.activate(root)
    with runtime.exclusive(root / "recovery-publication.lock"), worker._exclusive(root / "leaf-rotation.lock"):
        first = seen()
        time.sleep(1)
        require(seen() == first, "the node changed while it was read")
        fresh(found)            # the second reading took its time as well
        asked = True
        runtime.docker_action("stop", first[0])
        if inspect_target(root)[1]["running"] is not False:
            raise Unsure
    print("CUT_STOPPED", slot, first[0][:12], flush=True)


def pc5(repo, batch, line):
    sys.path[:0] = [str(Path(repo) / "tools"), str(Path(repo) / "deploy/lan")]
    from pc5_manager import BASE, manager
    from pc5_renewal import fingerprint
    from renewal_relay import decode, protected
    home = Path.home() / "SaintVisionIssuance" if os.name == "nt" else Path("/etc/saintvision")
    return inside(decode(protected(home / "relay.json").read_bytes()), home, batch, line, manager, BASE, fingerprint, Path(__file__).read_bytes())


def inside(cfg, home, batch, line, manager, base, fingerprint, source):
    global asked
    require(re.fullmatch("[0-9a-f]{64}", batch), "batch required")
    folder = home / "renewal-node5" / batch / "finalize"
    key = fingerprint({n: (folder / n).read_bytes() for n in ("commit-receipt.json", "first-release.json", "first-release.sig")})
    rounds = f"{base}/rounds/{batch}"
    *cmd, image = manager(cfg)
    call = [*cmd, "--entrypoint", "/usr/local/bin/python", image, "-B", "-", "node", "node5", line, base + "/worker", rounds + "/inspect-install",
            rounds + "/inspect-install/batch.json", *(f"{rounds}/finalize/{key}/{n}" for n in ("commit-receipt.json", "first-release.json", "first-release.sig"))]
    asked = True
    try:
        code = subprocess.run(call, input=source, timeout=150).returncode
    except BaseException:
        raise Unsure from None          # the manager may go on without us
    if code not in (0, REFUSED):
        raise Unsure
    asked = code == 0
    require(code == 0, "no stop was asked. Read the line above")


def main(what, *args):
    try:
        if what == "pc5":
            pc5(*args)
        else:
            require(os.geteuid() == 0, "root only")
            {"server": server, "node": node}[what](*args)
    except BaseException as error:
        if asked:
            try:
                print("상태 미확인: 이미 꺼졌을 수 있습니다. 다시 하거나 손으로 켜고 끄지 말고, 도는지 읽어 본 뒤 알리세요", file=sys.stderr, flush=True)
            finally:
                os._exit(UNSURE)        # an output that cannot be written must not change the code
        print("중단: " + (str(error) if type(error) is Told else type(error).__name__), file=sys.stderr)
        sys.exit(REFUSED)


if __name__ == "__main__":
    main(*sys.argv[1:])
