"""Enroll one fresh disposable host without touching the retired CID, key or journal."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import fleet_child
import sys
import time
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization
import psycopg

from five_fleet_install import docker
from five_fleet_fixed_binding import install
from five_fleet_regular_cycle import checked_json
from five_fleet_replacement_sequence import signed
from five_fleet_survivor_probe import record
from inv.ids import new_id
from inv.node_channels import node_uri
from inv.tooling import NodePrincipal
from lan_pki import csr_public_key, fingerprint, issue, pem
from node_transition_approval import digest
from node_departure_receipt import canonical
from node_replacement_registration import PURPOSE
from node_replacement_key import archived_certificates


def replace(request,cycle,s,archive,withdrawal,keys,person,observer):
    node=new_id("nod")
    account=NodePrincipal(s.tenant,node)
    nonce=secrets.token_hex(32)
    handover=cycle.pilot.with_name("node_fleet_handover.py")
    dest=s.home/"replacement"
    dest.mkdir(mode=0o700)
    keys_dir=dest/"local"
    # Operators cannot start this in the current release. The steps below rehearse the next one.
    refused=fleet_child.run("csr", [sys.executable,handover,"--generate-replacement-csr",keys_dir,"--node-id",node,
                            "--nonce",nonce],expected=1,capture_output=True,stdin=subprocess.DEVNULL,timeout=30)
    assert refused.returncode==1 and b"not supported in this release" in refused.stderr and not keys_dir.exists()
    record("operator-replacement-refused")
    rehearsal=Path(__file__).with_name("replacement_handover_rehearsal.py")
    fleet_child.run("csr", [sys.executable,rehearsal,handover,"--generate-replacement-csr",keys_dir,"--node-id",node,
                    "--nonce",nonce],check=True,stdin=subprocess.DEVNULL,timeout=30)
    csr=(keys_dir/"node.csr").read_bytes()
    ca=s.home/"authority"
    issuer=serialization.load_pem_private_key((ca/"issuer.key").read_bytes(),(ca/"issuer.password").read_bytes().strip())
    chain=(ca/"ca.pem").read_bytes()
    old=request["nodes"]["node2"]
    cert=issue(issuer,x509.load_pem_x509_certificate(chain),csr_public_key(csr,node),
               node_uri(account,request["epoch"]),address=old["address"],valid_for=timedelta(hours=68))
    with psycopg.connect(s.dsn) as db:
        history={r[0] for r in db.execute("SELECT DISTINCT certificate_sha256 FROM inv.node_channel_audit WHERE tenant_id=%s",(s.tenant,))}
    known={fingerprint(x509.load_pem_x509_certificate((cycle.bundle/"nodes"/n/"node-cert.pem").read_bytes()))
           for n in cycle.workers}
    known.update(fingerprint(c) for c in archived_certificates(cycle.state/"historical-certificates",history))
    content=archive.read_bytes()
    decision=json.loads(content)["interruptedWithdrawal"]
    assert decision["removedNodeId"]==s.identity and len(decision["finalized"])==4
    grant=dict(purpose=PURPOSE,id=str(uuid4()),tenant=s.tenant,epoch=request["epoch"],requester=person,
               expires=(datetime.now(timezone.utc)+timedelta(minutes=10)).isoformat(),slot="node2",added=node,
               nonce=nonce,certificate=fingerprint(cert),csr=digest(csr),previousArchive=digest(content),
               disposition=decision,uncheckedFingerprints=len(history-known))
    raw=canonical(grant)
    for name,data in (("leaf.pem",pem(cert)+chain),("grant.json",raw),("grant.sig",canonical(signed(raw,person,keys)))):
        (dest/name).write_bytes(data)
    delivery=dest/"delivery"
    args=[handover,"--state",cycle.state,"--membership",dest/"grant.json","--membership-signature",dest/"grant.sig",
          "--slot","node2","--csr",keys_dir/"node.csr","--leaf",dest/"leaf.pem",
          "--possession",keys_dir/"possession.sig","--delivery",delivery]
    receipt=checked_json(rehearsal,*args,"--until","enrolled")
    assert receipt["nodeId"]==node and receipt["uncheckedFingerprints"]==len(history-known)
    assert checked_json(rehearsal,*args,"--until","enrolled","--resume")==receipt
    replay=fleet_child.run("replay", [sys.executable,rehearsal,*args,"--until","enrolled"],expected=1,capture_output=True,timeout=30)
    assert replay.returncode==1
    record("new-key-and-registered-slot")
    root=s.work
    config=root/"replacement-config"
    config.mkdir(mode=0o755)
    config.chmod(0o755)
    state=config/"state"
    state.mkdir()
    (state/"journal").mkdir(mode=0o700)
    state.chmod(0o755)
    for folder in (state,state/"journal"):
        os.chown(folder,1000,1000)
    prior=Path(old["config"])
    # copytree preserves mode but loses the GID required by the non-root observer.
    from install_node_approval_public import install as install_approval
    trust = s.home / "bootstrap-trust"
    install_approval(config, (trust / "operator.pub").read_bytes(),
                     (trust / "operator.spki-sha256").read_text(encoding="ascii").strip())
    for source,target in ((delivery/"ca.pem",config/"client-ca.pem"),(delivery/"node-cert.pem",config/"node-cert.pem"),
                          (delivery/"peer-policy.json",state/"peer-policy.json"),(prior/"launch-signer.pub",config/"launch-signer.pub")):
        shutil.copyfile(source,target)
        target.chmod(0o444)
    shutil.move(keys_dir/"node-key.pem",config/"node-key.pem")
    os.chown(config/"node-key.pem",1000,1000)
    old_entry=json.loads(docker("inspect",s.name))[0]
    assert not old_entry["State"]["Running"]
    command=list(old_entry["Config"]["Cmd"])
    pos=command.index("--node")+1
    assert command[pos]==s.identity
    command[pos]=node
    name=s.name+"-replacement"
    from five_fleet_install import create_final
    reference = request["images"]["current"]
    cid = create_final(s.home,"replacement",name=name, hostname="replacement-node2", config=str(config), address=old["address"],
                 port=old["hostPort"], reference=reference, image=old_entry["Image"],
                 command=command, previous=old_entry["Id"])
    new=dict(old,nodeId=node,container=name,config=str(config),state=str(state))
    revised=dict(request,nodes=dict(request["nodes"],node2=new))
    try:
        install(dict(request,nodes={"replacement":new}),"replacement",cid)
        docker("start",cid)
        # Floor timestamps have second resolution. Observe only after a whole
        # second has elapsed since the durable enrollment.
        time.sleep(1.1)
        deadline=time.monotonic()+30
        while True:
            try:
                floor=checked_json(cycle.worker,"observe-floor","--worker-root",s.home/"workers/replacement","--nonce",nonce)
                break
            except Exception:
                if time.monotonic()>=deadline:
                    raise
                time.sleep(0.3)
        (dest/"floor.json").write_bytes(canonical(floor))
        command=[sys.executable,rehearsal,*args,"--resume","--until","handed-over"]
        proof=["--floor",dest/"floor.json"]
        def denied(label,*extra):
            refused=fleet_child.run("readiness", [*command,*extra],expected=1,capture_output=True,timeout=30)
            assert refused.returncode==1 and b"Fleet handover failed (ValueError)" in refused.stderr
            with psycopg.connect(s.dsn) as db:
                assert db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",
                                  (s.tenant,)).fetchone()==(True,)
                assert db.execute("SELECT FROM sv_transition.replacement_readiness WHERE grant_id=%s",
                                  (grant["id"],)).fetchone() is None
            record(label)
        denied("missing-authenticated-heartbeat-refused",*proof)
        observer.poll_resources(account)
        denied("missing-signed-floor-refused")
        assert checked_json(rehearsal,*args,"--resume","--until","handed-over",*proof)["phase"]=="handed-over"
        record("new-identity-authenticated-heartbeat")
        from five_fleet_replacement_restore import open_and_execute
        open_and_execute(revised,cycle,s,withdrawal,observer)
        s.verify_preserved()
        assert not json.loads(docker("inspect",s.name))[0]["State"]["Running"]
    finally:
        docker("rm","-f",cid)
