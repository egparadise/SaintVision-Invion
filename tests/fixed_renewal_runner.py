"""Run one destructive interruption on a new disposable Linux fleet; emit only case status.

Invoke under sudo unshare --mount --propagation private on a GitHub-hosted runner,
with TRANSITION_OPERATING_CHECKOUT and both Linux inv-node binaries provisioned.
"""
import argparse
import json
import os
from pathlib import Path
import sys
from first_record_wal_diagnostics import WAL_LINE

from fixed_renewal_interruptions import Scenario
from fixed_renewal_baseline import prove
from five_fleet_regular_cycle import RegularCycle, checked_json, publish_json
from five_fleet_commands import FleetCommands

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from node_five_fleet_harness import Harness, STAGES

JOINED = ("renew-first", "retire-first", "second-loss")
CASES = (*JOINED, "storage-write-before", "storage-write-after", "write-before", "write-after", "stopped", "started", "db-before", "db-after", "response-lost", "issuer-two-hosts","overlap-publication","survivor-release","replacement-sequence","legacy-renewal","expiry-probe","renewal-continuity","renewal-installation","renewal-idle","renewal-work")


def prepare(request):
    home = Path(request["workspace"]) / "operator"
    normal = home / "normal"
    workers = {request["nodes"][s]["nodeId"]: home / "workers" / s for s in ("node2", "node3", "node4")}
    cycle = RegularCycle(pilot=normal / "tools/lan_pilot.py", worker=normal / "deploy/lan/worker_leaf_rotation.py",
                         state=home / "state", worker_roots=workers, output=home / "rounds/interrupt",
                         bundle=home / "batches/three-renew")
    commands = FleetCommands(home.parent, normal / "tools", ROOT / "tools/node_transition.py")
    initial = home / "approvals/initial"
    def observe(slot, nonce):
        node = request["nodes"][slot]["nodeId"]
        return node, checked_json(cycle.worker, "observe-floor", "--worker-root", workers[node], "--nonce", nonce)
    commands.close_three(initial, observe)
    csrs = {request["nodes"][s]["nodeId"]: home / "initial-delivery" / s / "request.pem"
            for s in ("node2", "node3", "node4")}
    authority = {arg: home / "authority" / filename for arg, filename in (
        ("ca-key", "issuer.key"), ("ca-key-password-file", "issuer.password"),
        ("ca-chain", "ca.pem"), ("revocations", "revocations.json"))}
    if request.get("overlapPublicationTest"):
        args = cycle.preparation_args(csrs,authority)
        cycle.cp("prepare-authorized-batch","--bridge-kind","closure","--authorization",initial/"approval.json",
                 "--authorization-signature",initial/"approval.sig",*args,"--overlap-seconds","720")
    else:
        cycle.prepare(csrs, authority, closure=(initial / "approval.json", initial / "approval.sig"))
    cycle.preflight()
    return cycle


def stage(case):
    request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    if case.startswith("storage-"):
        from five_fleet_storage import renew
        renew(request, case.removeprefix("storage-"))
        publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), {"case":case,"result":"PASS"})
        return
    assert request["command"] == "three-renew" and request["stageIndex"] == 2
    if case == "overlap-publication":
        from fixed_overlap_publication import run
        run(request)
        publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), {"case":case,"result":"PASS"})
        return
    cycle = prepare(request)
    scenario = Scenario(request, "node2", cycle.bundle, cycle.output)
    cycle.install_check(scenario.identity)
    assert scenario.channel_version() > 0
    # First observe/verify a real serving node and access the real DB; then
    # demonstrate all five failures with the actual older operator package.
    scenario.floor()
    prove(ROOT, scenario.root, scenario.bundle, cycle.output / "unused-old-commit")
    if case in {"db-before", "db-after"}:
        receipt = scenario.worker_call("install")
        receipt_file = cycle.output / "installed.json"
        publish_json(receipt_file, receipt)
        scenario.stage(case, receipt_file)
    else:
        scenario.install(case)
    scenario.verify_preserved()
    manifest = json.loads((scenario.bundle / "rotation.json").read_bytes())
    floor = scenario.floor()
    assert (floor["peerPolicyVersion"], floor["peerPolicySHA256"], floor["certificateDER_SHA256"]) == (
        manifest["overlapPeerPolicyVersion"], manifest["overlapPeerPolicySHA256"], manifest["nextNodeCertificateSHA256"])
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), {"case": case, "result": "PASS"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, choices=CASES)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--node-binary", required=True, type=Path)
    parser.add_argument("--old-node-binary", required=True, type=Path)
    args = parser.parse_args()
    if (os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() != 0 or
            os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt") or
            not args.work.resolve().is_relative_to("/var/lib") or args.work.exists() or
            Path("/etc/saintvision/node-transition-approval").exists()):
        raise RuntimeError("fresh disposable GitHub fleet in a private mount namespace required")
    args.root, args.output, args.commands, args.socket_gids = ROOT, args.work.parent / "case.json", None, None
    args.scenario = "rollout"
    args.bootstrap_only = False
    fleet = Harness(args)
    fleet.commands = {"three-transition": [sys.executable, str(ROOT / "tests/five_fleet_initial.py")],
                      "three-renew": [sys.executable, str(Path(__file__).resolve()), "_stage", args.case]}
    if args.case=="issuer-two-hosts":
        fleet.commands={"three-transition":[sys.executable,str(ROOT/"tests/created_start_interruption_stage.py")],
                        "three-renew":[sys.executable,str(ROOT/"tests/first_release_two_hosts.py")]}
    if args.case.startswith("storage-") or args.case in (*JOINED, "survivor-release","replacement-sequence","legacy-renewal","expiry-probe","renewal-continuity","renewal-installation","renewal-idle","renewal-work"):
        from node_five_fleet_harness import load_commands
        fleet.commands = load_commands(ROOT/"tools/node_five_fleet_commands.json")
        # The ordinary five-receipt observer cannot process a deliberate missing receipt.
        if args.case in JOINED:
            fleet.commands["five-rerenew"] = ["{python}", "tests/joined_departure_stage.py"]
        elif args.case.startswith("storage-"):
            fleet.commands["five-rerenew"] = [sys.executable, str(Path(__file__).resolve()), "_stage", args.case]
        elif args.case in ("renewal-continuity", "renewal-installation", "renewal-idle", "renewal-work"):
            fleet.commands["five-rerenew"] = ["{python}", "tests/renewal_continuity.py"]
        else:
            fleet.commands["five-renew"] = ["{python}","tests/five_fleet_renew_stage.py"]
    fleet.require_docker()
    os.environ["TRANSITION_ADMISSION_LOG"] = str(args.work.parent / "admission.txt")
    try:
        fleet.setup()
        fleet.verify_bootstrap()
        if args.case.startswith("storage-") or args.case in (*JOINED, "survivor-release","replacement-sequence","legacy-renewal","expiry-probe","renewal-continuity","renewal-installation","renewal-idle","renewal-work"):
            # The synthetic expired v1 channels were seeded directly, without
            # their corresponding audit events. Complete this fixture before
            # taking its first backup. Never repair an operational audit gap.
            import psycopg
            with psycopg.connect(fleet.dsn) as conn:
                conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(fleet.tenant,))
                assert conn.execute("SELECT count(*) FROM inv.node_channel_audit").fetchone()==(0,)
                seeded = conn.execute("""INSERT INTO inv.node_channel_audit
                    (tenant_id,node_id,version,action,certificate_sha256)
                    SELECT tenant_id,node_id,version,'provision',certificate_sha256
                    FROM inv.node_channels WHERE tenant_id=%s AND version=1 AND enabled
                    AND recovery_epoch=%s AND certificate_not_after<clock_timestamp()
                    RETURNING node_id""",(fleet.tenant,fleet.epoch)).fetchall()
                assert {r[0] for r in seeded}=={fleet.node_ids[s] for s in ("node2","node3","node4")}
            if args.case in JOINED:
                for stage in STAGES[:6]:
                    fleet.run_stage(stage)
                # One real hour of probe separation per lost device.
                result = fleet.run_external("five-rerenew", {"joinedOrder": args.case},
                                            timeout=10800 if args.case == "second-loss" else 6600)
                if result != {"case": args.case, "result": "PASS"}:
                    raise AssertionError("missing joined journey evidence")
                print("Joined departure verified", args.case)
                return
            if args.case.startswith("storage-") or args.case in ("renewal-continuity", "renewal-installation", "renewal-idle", "renewal-work"):
                for stage in STAGES[:6]:
                    fleet.run_stage(stage)
                if args.case == "renewal-work":
                    args.scenario = "cpu-idle-restart"
                    fleet.verify_assignment_open("short-cohort")
                result = fleet.run_external("five-rerenew", {"case":args.case}, timeout=3900)
                assert result == {"case":args.case, "result":"PASS"}
                print("Renewal continuity verified")
                return
            full = args.case in ("replacement-sequence","legacy-renewal","expiry-probe")
            if full:
                os.environ["SV_REPLACEMENT_SEQUENCE"]="1"
            for stage in STAGES[:5]:
                fleet.run_stage(stage)
            result = fleet.run_external("five-renew", {"survivorProbe":True,"replacement":full,"legacyRenewal":args.case=="legacy-renewal","expiryProbe":args.case=="expiry-probe"},timeout=6600 if args.case=="legacy-renewal" else 5700 if full else 900)
            assert result == {"case":args.case,"result":"PASS"}
            print(f"{args.case} passed on real PostgreSQL and Docker")
            return
        fleet.run_stage(STAGES[0])
        # This case waits for the real 720s overlap and the 180s successor to expire.
        result = fleet.run_external("three-renew", timeout=1500 if args.case=="overlap-publication" else 900)
        if result != {"case": args.case, "result": "PASS"}:
            raise AssertionError("missing interruption proof")
        print(f"{args.case} passed on real PostgreSQL and Docker")
    except Exception:
        from transition_failure_location import child_location
        command = getattr(fleet, "current_command", None)
        if args.case in JOINED:
            import re
            for log in (args.work / "commands").glob("*/*/stderr.txt"):
                for line in log.read_text(errors="ignore").splitlines():
                    match = re.match(r'^ *File "([^"]+)", line ([0-9]{1,5}), in ', line)
                    if match and Path(match[1]).name in {"joined_departure_stage.py", "five_fleet_joined_departure.py",
                                                         "five_fleet_regular_cycle.py", "five_fleet_assignment.py", "five_fleet_stop.py"}:
                        print("joined-frame", Path(match[1]).name, match[2], file=sys.stderr)
        if command in {stage.name for stage in STAGES}:
            logs = sorted((args.work / "commands" / command).glob("*/stderr.txt"))
            if logs:
                child_location(command, logs[-1], ROOT)
        trace = Path(os.environ["TRANSITION_ADMISSION_LOG"])
        if trace.is_file():
            import re
            for line in trace.read_text(encoding="ascii").splitlines():
                if WAL_LINE.fullmatch(line) or re.fullmatch(r"first-record attempt=[123] outcome=(?:RECORDED|REFUSED_(?:baseline|seal|insert)_[A-Z_]{1,50}) seconds=[0-9]+\.[0-9]{2}", line):
                    print(line, file=sys.stderr)
        raise
    finally:
        fleet.cleanup()


if __name__ == "__main__":
    if sys.argv[1:2] == ["_stage"]:
        stage(sys.argv[2])
    else:
        main()
