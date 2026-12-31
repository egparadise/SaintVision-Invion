"""Run the authorized enrollment and ordinary-batch handover using durable phase receipts."""
import argparse
from pathlib import Path
import subprocess
import sys

REPLACEMENT_REFUSED = ("Replacing a withdrawn device is not supported in this release. "
                       "Keep the slot vacant and continue operating with the remaining nodes. "
                       "Replacement is planned for the next release. Nothing was changed.")


def refuse_replacement():
    if {arg.partition("=")[0] for arg in sys.argv[1:]} & {"--generate-replacement-csr", "--possession"}:
        raise SystemExit(REPLACEMENT_REFUSED)


if __name__ == "__main__":
    refuse_replacement()

import psycopg

from node_membership_approval import verify
from node_preserved_registration import check_inventory, effective_members
from node_transition_approval import TRUST, digest, require, secure


def command(argv):
    subprocess.run([sys.executable,*map(str,argv)], stdin=None,check=True)


def run(args, renewal):
    import lan_pilot as pilot
    secure(TRUST/"operator.pub")
    secure(TRUST/"operator.spki-sha256")
    raw = secure(args.membership).read_bytes()
    state_dir = secure(args.state)
    state = pilot.load(state_dir)
    normal = secure(Path(__file__).resolve().with_name("lan_pilot.py"))
    require(digest(normal.read_bytes()) == "1624309f086f7c64bfbfae747d64c9e20b0ca302d262d1ac0a8567b488d7056c",
            "installed normal pilot differs")
    signature = secure(args.membership_signature).read_bytes()
    if getattr(args, "possession", None):
        import json
        from node_replacement_registration import register
        require(not renewal, "unexpected batch arguments during slot replacement")
        print(json.dumps(register(args, pilot, raw, signature), sort_keys=True))
        return
    grant = verify(raw,signature,TRUST)
    require((state["tenantId"],state["epoch"]) == (grant["tenant"],grant["epoch"]), "enrollment scope differs")
    # Protected deployment manifest pins the separate transition adapter's entry point.
    adapter = secure(args.adapter)
    require(digest(adapter.read_bytes()) == secure(TRUST/"enrollment-adapter.sha256").read_text("ascii").strip(),
            "installed enrollment adapter differs")
    require(args.slot == {1: "node1", 2: "node5"}.get(grant["generation"]),
            "requested slot differs from signed generation")
    with psycopg.connect(state["adminDSN"]) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (grant["tenant"],))
        row = conn.execute("SELECT grant_digest,phase FROM sv_transition.membership_additions WHERE grant_id=%s",
                           (grant["id"],)).fetchone()
        claim = conn.execute("SELECT grant_digest,phase FROM sv_transition.successor_batches "
                             "WHERE authority_id=%s AND kind='membership'",(grant["id"],)).fetchone()
        require(not row or (args.resume and row[0] == digest(raw)), "already claimed or different handover")
        require(not claim or (row and args.resume and claim[0] == digest(raw)), "batch handover receipt differs")
        if row and row[1] == "handed-over":
            require(claim and claim[1] == "accepted", "missing terminal batch receipt")
            members = [item[0] for item in conn.execute(
                "SELECT node_id FROM inv.nodes WHERE tenant_id=%s ORDER BY node_id", (grant["tenant"],))]
            installed = sorted(node["nodeId"] for node in pilot.active_configured_nodes(state))
            preserved = check_inventory(conn,grant["tenant"],grant["epoch"],lock=False)
            require(effective_members(members,preserved) == installed == grant["after"],
                    "completed membership differs from signed handover")
            print("handed-over")
            return
    if args.until == "handed-over":
        # Validate all batch arguments before a claim or enrollment can be written.
        from node_fleet_preflight import before_prepare
        require(renewal, "fresh batch CSR and floor observations required")
        allowed = {"--csr","--output","--peer-floor-observations","--peer-floor-nonce","--ca-key",
                   "--ca-key-password-file","--ca-chain","--revocations","--safety-window-hours",
                   "--overlap-seconds","--leaf-valid-seconds"}
        require(len(renewal) % 2 == 0 and all(flag in allowed and not value.startswith("-")
                for flag,value in zip(renewal[::2],renewal[1::2])), "unexpected batch arguments")
        singleton = [flag for flag in renewal[::2] if flag!="--csr"]
        require(len(singleton)==len(set(singleton)),"duplicate batch arguments")
        options = dict(zip(renewal[::2], renewal[1::2]))
        before_prepare(argparse.Namespace(
            output=Path(options["--output"]),
            leaf_valid_seconds=int(options.get("--leaf-valid-seconds", 518400)),
            overlap_seconds=int(options.get("--overlap-seconds", pilot.DEFAULT_ROTATION_OVERLAP_SECONDS))),
            len(grant["after"]))
    if not claim:
        check = [normal.with_name("node_membership_claim.py"),"--state",state_dir,"--approval",args.membership,
                 "--signature",args.membership_signature]
        if row:
            check.append("--resume")
        command(check)
        command([adapter,"enroll","--state",state_dir,"--bundle",args.bundle,"--slot",args.slot,
                 "--approval",args.approval,"--signature",args.signature,"--csr",args.csr,
                 "--leaf",args.leaf,"--output",args.delivery,"--membership",args.membership,
                 "--membership-signature",args.membership_signature])
    if args.until == "enrolled":
        require(not claim,"handover already started")
        print("enrolled")
        return
    batch = [normal,"--state",state_dir,"prepare-authorized-batch","--bridge-kind","membership",
             "--authorization",args.membership,"--authorization-signature",args.membership_signature]
    if args.resume:
        batch.append("--resume")
    command([*batch,*renewal])
    print("handed-over")


def replacement_steps():
    """The replacement steps, kept for the next release. Only the disposable rehearsal calls them."""
    parser = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    if "--generate-replacement-csr" in sys.argv[1:]:
        from node_replacement_key import generate
        parser.add_argument("--generate-replacement-csr", type=Path, required=True)
        parser.add_argument("--node-id", required=True)
        parser.add_argument("--nonce", required=True)
        args = parser.parse_args()
        generate(args.generate_replacement_csr, args.node_id, args.nonce)
        return
    if "--possession" in sys.argv[1:]:
        for name in ("state","membership","membership-signature","csr","leaf","possession","delivery"):
            parser.add_argument("--"+name,type=Path,required=True)
        parser.add_argument("--slot",required=True)
        parser.add_argument("--floor",type=Path)
        parser.add_argument("--until",required=True,choices=("enrolled","handed-over"))
        parser.add_argument("--resume",action="store_true")
        run(parser.parse_args(), [])
        return
    parser.error("a replacement step is required")


def main():
    refuse_replacement()
    parser = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    for name in ("state","adapter","membership","membership-signature","approval","signature","bundle","csr","leaf","delivery"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--slot",required=True,choices=("node1","node5"))
    parser.add_argument("--until",required=True,choices=("enrolled","handed-over"))
    parser.add_argument("--resume",action="store_true")
    argv = sys.argv[1:]
    index = argv.index("--") if "--" in argv else len(argv)
    run(parser.parse_args(argv[:index]), argv[index+1:])


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Fleet handover failed ({type(error).__name__}).") from None
