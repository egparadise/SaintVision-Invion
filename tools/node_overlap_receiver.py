"""Forced SSH command on one fixed worker. Paths come only from protected installed configuration."""
import os
import secrets
from pathlib import Path
import subprocess
import sys
from uuid import UUID

import peer_policy_phase as phase
from node_overlap_recovery import canonical
from node_overlap_authorization import OverlapGrantExpired
from node_overlap_command import LIMIT, publish, read
from node_transition_approval import HEX, TRUST, digest, require, secure


def receive(site, req):
    worker = secure(Path(site["worker"]))
    require(digest(read(worker)) == site["workerSha256"], "unexpected installed worker")
    root, bundle = secure(Path(site["workerRoot"])), secure(Path(site["bundle"]))
    def call(action, *args):
        result=subprocess.run([sys.executable,"-B",str(worker),action,"--worker-root",str(root),*map(str,args)],
            check=False,stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.DEVNULL,timeout=100)
        if result.returncode==1 and b"(OverlapGrantExpired)" in result.stderr:
            raise OverlapGrantExpired("recovery authorization expired")
        result.check_returncode()
        require(len(result.stdout)<=LIMIT, "oversized worker response")
        return phase.strict(result.stdout)
    if req["action"]=="observe":
        require(set(req)=={"action","nonce"} and HEX.fullmatch(req["nonce"]), "invalid observation")
        journal=root/"leaf-rotation.json"
        before=read(journal)
        try:
            floor=call("observe-floor","--nonce",req["nonce"])
        except subprocess.CalledProcessError:
            from node_fixed_host import missing_recovery_floor
            code = missing_recovery_floor(root)
            if code:
                raise SystemExit(code)
            raise
        require(read(journal)==before,"worker journal changed during observation")
        return dict(floor=floor,journal=phase.strict(before))
    if req["action"]=="settle":
        require(set(req)=={"action","attemptId","grantSha256","nonce"}
                and str(UUID(req["attemptId"]))==req["attemptId"] and HEX.fullmatch(req["grantSha256"])
                and HEX.fullmatch(req["nonce"]),"invalid settlement request")
        return call("inspect-recovery-settlement","--bundle",bundle,"--attempt-id",req["attemptId"],
                    "--grant-sha256",req["grantSha256"],"--nonce",req["nonce"])
    expected = {"action","grant","signature"}
    if req["action"] != "fence":
        expected.add("idle")
    require(set(req)==expected and req["action"] in ("apply","resume","fence"),
            "unknown node operation")
    raw,sig=bytes.fromhex(req["grant"]),bytes.fromhex(req["signature"])
    from node_overlap_authorization import verify_host
    nonce = secrets.token_hex(32)
    journal_path = root / "leaf-rotation.json"
    before = read(journal_path)
    floor = call("observe-floor", "--nonce", nonce)
    require(floor.get("nonce") == nonce and read(journal_path) == before, "unstable device evidence")
    grant = verify_host(raw, sig, manifest_raw=read(bundle/"rotation.json"),
                        commit_raw=read(secure(Path(site["commit"]))), journal=phase.strict(before),
                        floor=floor, node_certificate=read(bundle/"node-cert.pem"),
                        control_certificate=read(bundle/"control-cert.pem"))
    folder=secure(Path(site["inbox"])) / grant["attemptId"]
    folder.mkdir(mode=0o700,exist_ok=True)
    secure(folder)
    files=[]
    for name,body in (("grant.json",raw),("signature.json",sig)):
        path=folder/name
        try:publish(path,body)
        except FileExistsError:pass
        require(read(path)==body,"immutable grant input differs")
        files.append(path)
    args=["--bundle",bundle,"--commit-receipt",secure(Path(site["commit"])),
          "--recovery-grant",files[0],"--recovery-signature",files[1]]
    for option,name in (("--first-operation","operation"),("--first-batch-manifest","batch"),
                        ("--first-release","release"),("--first-release-signature","signature")):
        if name in site.get("first",{}):args.extend([option,site["first"][name]])
    if req["action"] == "fence":
        args.append("--fence-only")
    else:
        idle=folder/("idle-"+secrets.token_hex(16)+".json")
        publish(idle,canonical(req["idle"]))
        args.extend(["--idle-proof",idle])
    return call("recover-final-publication",*args)


if __name__=="__main__":
    try:
        require(os.environ.get("SSH_ORIGINAL_COMMAND")=="overlap-fixed","restricted SSH command required")
        os.umask(0o077)
        request=sys.stdin.buffer.read(LIMIT+1)
        require(len(request)<=LIMIT,"oversized recovery request")
        sys.stdout.buffer.write(canonical(receive(phase.strict(read(TRUST/"overlap-worker.json")),phase.strict(request))))
    except OverlapGrantExpired:
        sys.exit(44)
    except Exception as exc:
        sys.exit("Worker recovery refused ("+type(exc).__name__+").")
