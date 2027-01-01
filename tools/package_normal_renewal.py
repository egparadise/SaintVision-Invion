"""Assemble the normal-renewal CLI from tracked code in its pinned operating revision."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
from io import BytesIO
from tempfile import TemporaryDirectory

from build_normal_renewal_pilot import RESULT, build

REVISION = "1efea494f026e932360c35ae811b6423d874a2e7"
BASE_FILES = ("tools/lan_pilot.py","tools/lan_pki.py","deploy/lan/peer_policy_phase.py",
              "deploy/lan/worker_config.py","deploy/lan/worker_leaf_rotation.py",
              "deploy/lan/worker_peer_floor.py","deploy/lan/worker_plain_rotation.py")
HELPERS = ("node_offline_renewal.py", "node_renewal_exchange.py", "node_issuance_authority.py",
           "node_bootstrap_windows.py", "node_bootstrap_issuance.py", "node_authority.py","node_founding_legacy.py","node_departure_session.py","node_renewal_unknown.py","node_withdrawal_command.py","node_withdrawal_lineage.py","node_withdrawal_release.py","install_renewal_departures.py","node_renewal_survivors.py","node_fleet_preflight.py","node_replacement_registration.py","node_replacement_key.py","node_transition_ledger.py","node_first_record_command.py","node_first_record.py","node_restore_guard.py","node_work_preflight.py", "node_batch_bridge.py","node_fleet_handover.py", "node_membership_claim.py","node_membership_cancel.py","node_membership_approval.py",
           "node_transition_approval.py","node_transition_closure.py","node_preserved_registration.py")


FIXED_HELPERS = ("node_authority.py", "node_contribution_control.py", "node_contribution_receiver.py", "node_contribution_wire.py",
                 "node_contribution_history.py", "node_contribution_enrollment.py", "node_contribution_approval.py", "provision_node_execution.py", "node_work_preflight.py",
                 "node_host_container.py", "node_host_boot.py", "node_fleet_preflight.py","node_renewal_stop.py","node_overlap_worker.py","node_overlap_recovery.py","node_overlap_authorization.py",
                 "node_requester_identity.py","node_overlap_command.py","node_overlap_receiver.py","node_overlap_attempt.py",
                 "node_departure_receipt.py","node_withdrawal_membership.py","node_device_withdrawal.py","node_fixed_relocation.py","node_created_start.py","node_fixed_host.py", "node_fixed_backup.py", "node_signed_layout.py",
                 "node_transition_approval.py", "node_fixed_files.py", "node_fixed_runtime.py",
                 "node_finalization_release.py", "node_first_release_cli.py", "node_first_release_lineage.py",
                 "node_first_release_signing.py", "node_first_release_founding.py", "node_founding_approval.py")
FIXED_MODULES = ("worker_leaf_rotation.py", "worker_plain_rotation.py")


def fixed_variant(name, source):
    if name == "worker_leaf_rotation.py":
        # Shared validators end here. Legacy CLI mutation paths are not exported by this module.
        source = source[:source.index(b"def _supersede_expired_journal(")]
    patch = Path(__file__).with_name(Path(name).stem+"_fixed.patch").resolve()
    with TemporaryDirectory() as folder:
        target = Path(folder)/name
        target.write_bytes(source)
        subprocess.run(["git","-c","core.autocrlf=false","apply","--no-index","--whitespace=nowarn",str(patch)],
                       check=True,cwd=folder)
        return target.read_bytes()


def package(repository, output):
    contents = {}
    for name in BASE_FILES:
        blob = subprocess.check_output(["git", "-C", str(repository), "show", REVISION+":"+name])
        if name == "deploy/lan/peer_policy_phase.py":
            blob=(Path(__file__).resolve().parents[1]/name).read_bytes().replace(b"\r\n",b"\n")
        if Path(name).name in FIXED_MODULES:
            contents["deploy/lan/fixed_" + Path(name).name] = fixed_variant(Path(name).name, blob)
        if name == "deploy/lan/worker_leaf_rotation.py":
            parser_marker = b'    args = parser.parse_args()'
            if blob.count(parser_marker) != 1:
                raise ValueError("pinned worker argument parser differs")
            blob = blob.replace(parser_marker,b'    finalize_parser.add_argument("--first-release", type=Path)\n'
                                b'    finalize_parser.add_argument("--first-release-signature", type=Path)\n'
                                b'    for child in (finalize_parser,resume_parser):\n'
                                b'        child.add_argument("--first-operation")\n'
                                b'        child.add_argument("--first-batch-manifest",type=Path)\n'
                                b'    resume_parser.add_argument("--first-release", type=Path)\n'
                                b'    resume_parser.add_argument("--first-release-signature", type=Path)\n' 
                                b'    check = commands.add_parser("inspect-recovery-settlement")\n'
                                b'    check.add_argument("--worker-root", required=True, type=Path)\n'
                                b'    check.add_argument("--bundle", required=True, type=Path)\n'
                                b'    for name in ("attempt-id", "grant-sha256", "nonce"):\n'
                                b'        check.add_argument("--" + name, required=True)\n'
                                b'    recover = commands.add_parser("recover-final-publication")\n'
                                b'    for name in ("worker-root","bundle","commit-receipt","recovery-grant","recovery-signature"):\n'
                                b'        recover.add_argument("--"+name,type=Path,required=True)\n'
                                b'    for name in ("first-batch-manifest","first-release","first-release-signature"):\n'
                                b'        recover.add_argument("--"+name,type=Path)\n'
                                b'    recover.add_argument("--idle-proof",type=Path)\n'
                                b'    recover.add_argument("--first-operation")\n'
                                b'    recover.add_argument("--fence-only",action="store_true")\n'
                                b'    for child in (install_parser,finalize_parser):\n'
                                b'        child.add_argument("--renewal-attempt")\n'
                                b'        child.add_argument("--renewal-batch",type=Path)\n'
                                b'        child.add_argument("--stop-exchange",type=Path)\n'
                                b'    install_parser.add_argument("--fleet-check",type=Path,required=True)\n'
                                b'    source = commands.add_parser("inspect-source")\n'
                                b'    source.add_argument("--worker-root",type=Path,required=True)\n'
                                b'    source.add_argument("--nonce",required=True)\n'
                                b'    fleet = commands.add_parser("inspect-install")\n'
                                b'    fleet.add_argument("--worker-root",type=Path,required=True)\n'
                                b'    fleet.add_argument("--bundle",type=Path,required=True)\n'
                                b'    fleet.add_argument("--nonce",required=True)\n'
                                + parser_marker)

            marker = b'        if args.command == "runtime-preflight":'
            if blob.count(marker) != 1:
                raise ValueError("pinned worker dispatch entry differs")
            blob = blob.replace(marker, b'        import node_fixed_host\n'
                                b'        if getattr(args, "worker_root", None) and node_fixed_host.marked(args.worker_root):\n'
                                b'            result = node_fixed_host.dispatch(args)\n'
                                b'        elif args.command in ("install","finalize","rollback","resume-publication","inspect-recovery-settlement","recover-final-publication"):\n'
                                b'            raise ValueError("signed fixed recovery target required")\n'
                                b'        elif args.command == "runtime-preflight":')
        contents[name] = build(blob) if name == "tools/lan_pilot.py" else blob
    for name in HELPERS:
        contents["tools/"+name] = Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
    for name in FIXED_HELPERS:
        helper = Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
        if name == "node_first_release_cli.py":
            source_pin = b'REVIEWED_PILOT = "9fb0fc1f1b705612d75b993cca42b374cb1a971e3e3d0665310c8ffbd4dd6a56"'
            if helper.count(source_pin) != 1:
                raise ValueError("unexpected source issuer pilot pin")
            helper = helper.replace(source_pin, f'REVIEWED_PILOT = "{RESULT}"'.encode("ascii"))
        contents["deploy/lan/"+name] = helper
    inventory = {"operatingRevision": REVISION, "files":{
        name: hashlib.sha256(blob).hexdigest() for name,blob in sorted(contents.items())}}
    contents["manifest.json"] = json.dumps(inventory,sort_keys=True,indent=2).encode()+b"\n"
    # No workspace discovery, machine configuration, private approval, data or Git metadata.
    with output.open("xb") as dest, tarfile.open(fileobj=dest, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name,blob in sorted(contents.items()):
            info = tarfile.TarInfo(name)
            info.size = len(blob)
            info.mode = 0o644
            tar.addfile(info, BytesIO(blob))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    package(args.repository, args.output)
