"""Read-only Linux custody checks for a WSL-backed node before enrollment."""
import argparse
import json
import os
from pathlib import Path
import stat

from node_fixed_host import object_id
from node_signed_layout import verify_credential_directory
from node_transition_approval import require, secure, unique
from node_transition_succession import device_view


def host(config, state):
    require(os.name=="posix" and os.geteuid()==0,"run as root in the Linux node host namespace")
    require(state==config/"state","expected the approved Linux state bind")
    boot=Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip()
    require(boot,"Linux boot identity unavailable")
    config_id=object_id(config,0)
    state_id=object_id(state,1000)
    verify_credential_directory({"configSource":str(config)})
    journal=state/"journal"
    info=journal.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid==1000 and stat.S_IMODE(info.st_mode)==0o700,
            "private Linux journal ownership or mode differs")
    from node_fixed_files import MARKER
    from node_fixed_host import founding_objects
    if any(os.path.lexists(d/MARKER) for d in (config,state,journal)):
        c,s,j = founding_objects(config)
        return dict(boot=boot,config=c,state=s,journal=j)
    return dict(boot=boot,config=config_id,state=state_id,journal=[info.st_dev,info.st_ino])


def compare(before,after):
    require(set(before)==set(after)=={"boot","config","state","journal"} and before["boot"]!=after["boot"],
            "distinct Linux boots required")
    from node_fixed_host import check_objects
    for record in (before,after):
        objects = [record[k] for k in ("config","state","journal")]
        if any(type(o) is dict for o in objects):
            check_objects(objects)
    require(all(before[k]==after[k] for k in ("config","state","journal")),
            "storage identity changed; use signed relocation before enrollment")


def view(path):
    # This is a transport-independent view check. Authentication of the export
    # belongs to the mount setup and the operator's independently verified remote identity.
    layout=dict(ca="client-ca.pem",leaf="node-cert.pem",policyDirectory="/state",policy="peer-policy.json")
    return device_view(path,layout,False)


def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    commands=parser.add_subparsers(dest="mode",required=True)
    native=commands.add_parser("host")
    native.add_argument("--config",required=True,type=Path)
    native.add_argument("--state",required=True,type=Path)
    native.add_argument("--before",type=Path)
    exported=commands.add_parser("view")
    exported.add_argument("--mount",required=True,type=Path)
    args=parser.parse_args()
    if args.mode=="host":
        measured=host(args.config,args.state)
        if args.before:
            compare(json.loads(secure(args.before).read_bytes(),object_pairs_hook=unique),measured)
    else:
        measured=view(args.mount)
    print(json.dumps(measured,sort_keys=True))


if __name__=="__main__":
    main()
