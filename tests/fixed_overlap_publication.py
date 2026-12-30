"""Run the packaged recovery worker on a disposable fleet using real clocks and node signatures."""
from datetime import datetime, timedelta, timezone
import secrets
import time
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from first_release_two_hosts import committed, issuance_hosts, issue_for_node
from fixed_renewal_interruptions import Scenario, inspect
from node_overlap_authorization import PURPOSE,VOTE,attempt_record_sha256,host_state_sha256
from node_overlap_recovery import canonical
from node_requester_identity import request_message
from node_transition_approval import TRUST,digest
import peer_policy_phase as phase


def voters():
    person = str(uuid4())
    signers = {}
    for directory in ("requesters","overlap-approvers","overlap-approvers"):
        identity = person if directory=="requesters" else str(uuid4())
        folder = TRUST/directory/identity
        folder.mkdir(mode=0o700,parents=True)
        key = Ed25519PrivateKey.generate()
        kind = "requester" if directory=="requesters" else "approver"
        public = key.public_key()
        fmt=serialization.PublicFormat.SubjectPublicKeyInfo
        (folder/(kind+".pub")).write_bytes(public.public_bytes(serialization.Encoding.PEM,fmt))
        (folder/(kind+".spki-sha256")).write_text(digest(public.public_bytes(serialization.Encoding.DER,fmt)))
        if kind=="approver":
            (folder/"custody").write_text("offline-independent")
        signers[identity]=key
    with (TRUST/"operator.person-id").open("x") as f:
        f.write(str(uuid4()))
    return person,signers


def signed_attempt(s, issuer, person, signers, origin, commits, *, ttl=180, previous=None):
    grant_id = str(uuid4())
    raw_m = (s.bundle/"rotation.json").read_bytes()
    m = phase.strict(raw_m)
    journal = phase.strict((s.root/"leaf-rotation.json").read_bytes())
    floor = s.floor()
    observed = host_state_sha256(journal,floor)
    now = datetime.now(timezone.utc)
    predecessor = None
    if previous:
        old, sig = (file.read_bytes() for file in previous)
        predecessor = dict(attemptId=phase.strict(old)["attemptId"],recordSha256=attempt_record_sha256(old,sig),
                           hostStateSha256=observed)
    grant = dict(purpose=PURPOSE, attemptId=grant_id, supersedes=predecessor,tenant=s.tenant,nodeId=s.identity,
                 epoch=m["recoveryEpoch"],requester=person, originalCommitSha256=origin,withdrawalTip=None,
                 proposalSha256=digest(raw_m),commitSha256=digest((commits/(s.identity+".json")).read_bytes()),
                 installationSha256=digest(phase.canonical(journal["receipt"])),finalPolicySha256=m["finalPeerPolicySHA256"],
                 channelVersion=m["targetChannelVersion"],certificateSha256=m["nextNodeCertificateSHA256"],
                 certificateNotAfter=m["certificateNotAfter"],hostContextSha256=digest(phase.canonical(journal["targetContext"])),
                 approvalStateSha256=observed,issuedAt=now.isoformat(),expiresAt=(now+timedelta(seconds=ttl)).isoformat(),
                 approvalFloor=floor)
    raw = canonical(grant)
    signatures = canonical(dict(issuer=issuer.sign(PURPOSE.encode()+b"\0"+raw).hex(),
                           requester=signers[person].sign(request_message(PURPOSE,raw)).hex(),
                           approvals={p:k.sign(VOTE.encode()+b"\0"+raw).hex() for p,k in signers.items() if p!=person}))
    files = (s.output/(grant_id+".json"),s.output/(grant_id+".sig"))
    for file,data in zip(files,(raw,signatures)):
        with file.open("xb") as stream:
            stream.write(data)
    return files


def run(request):
    request = dict(request,overlapPublicationTest=True)
    cycle,commits = committed(request)
    s = Scenario(request,"node2",cycle.bundle,cycle.output)
    m = phase.strict((s.bundle/"rotation.json").read_bytes())
    until = datetime.fromisoformat(m["overlapExpiresAt"])
    person,signers = voters()
    issuer = serialization.load_pem_private_key((s.home/"offline/approval.key").read_bytes(),
                                                 (s.home/"offline/approval.password").read_bytes().strip())
    batch = (cycle.bundle/"batch.json").read_bytes()
    origin = digest(canonical(dict(purpose="saintvision/committed-fleet/v1",tenant=s.tenant,epoch=m["recoveryEpoch"],
                    batchSha256=digest(batch),commits=[dict(nodeId=n,receiptSha256=digest((commits/(n+".json")).read_bytes()))
                                                       for n in sorted(cycle.workers)])))
    with issuance_hosts(request,cycle,commits) as hosts:
        time.sleep(max(0,(until-datetime.now(timezone.utc)).total_seconds())+0.2)
        assert datetime.now(timezone.utc)>=until
        def call(target,files,*extra,**opts):
            return target.worker_call("recover-final-publication","--commit-receipt",commits/(target.identity+".json"),
                                      "--recovery-grant",files[0],"--recovery-signature",files[1],*extra,**opts)
        first = signed_attempt(s,issuer,person,signers,origin,commits,ttl=20)
        call(s,first,"--fence-only")
        expires = datetime.fromisoformat(phase.strict(first[0].read_bytes())["expiresAt"])
        time.sleep(max(0,(expires-datetime.now(timezone.utc)).total_seconds())+0.2)
        child = signed_attempt(s,issuer,person,signers,origin,commits,previous=first)
        call(s,child,"--fence-only")
        call(s,first,reject=True)
        flags = issue_for_node(hosts,cycle,"node2")
        call(s,child,*flags,case="archive-before-completed")
        child_raw = child[0].read_bytes()
        result = dict(attemptId=phase.strict(child_raw)["attemptId"], grantSha256=digest(child_raw))
        marker = s.root/"overlap-recovery"/("ATTEMPT-"+result["attemptId"])/"completed.json"
        assert not marker.exists()
        journal = (s.root/"leaf-rotation.json").read_bytes()
        assert phase.strict(journal)["phase"] == "finalized"
        end = datetime.fromisoformat(phase.strict(child_raw)["expiresAt"])
        time.sleep(max(0,(end-datetime.now(timezone.utc)).total_seconds())+0.2)
        nonce = secrets.token_hex(32)
        status = s.worker_call("inspect-recovery-settlement","--attempt-id",result["attemptId"],
                               "--grant-sha256",result["grantSha256"],"--nonce",nonce)
        assert status["archiveSHA256"]==phase.strict(marker.read_bytes())["archiveSHA256"] and status["floor"]["nonce"]==nonce
        assert (s.root/"leaf-rotation.json").read_bytes() == journal
        assert s.floor()["peerPolicyVersion"]==m["finalPeerPolicyVersion"]
        s.verify_preserved()

        stopped = Scenario(request,"node3",cycle.bundle,cycle.output)
        old = signed_attempt(stopped,issuer,person,signers,origin,commits)
        call(stopped,old,"--fence-only")
        flags = issue_for_node(hosts,cycle,"node3")
        call(stopped,old,*flags,case="stopped")
        assert not inspect(stopped.name)["State"]["Running"]
        call(stopped,old,*flags,reject=True)
        stopped.worker_call("resume-publication","--commit-receipt",commits/(stopped.identity+".json"),*flags,reject=True)
        stopped.verify_preserved()
        assert not inspect(stopped.name)["State"]["Running"]
