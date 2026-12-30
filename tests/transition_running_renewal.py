"""Offline fleet fixture: real old/new serving PIDs and authenticated policy floors."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
from datetime import timedelta,datetime,timezone
from uuid import uuid4

import pytest


def run_cycle(tmp, pilot, old_binary, binary, tenant, epoch, identity, signer, node_key, cp_key, issuer, chain):
    from inv.node_channels import ChannelProof
    from inv.errors import DomainError
    from rehearse import authority

    state=tmp/"runtime-cycle"
    state.mkdir(mode=0o700)
    cp=tmp/"cycle-client"
    cp.mkdir(mode=0o700)
    name="node-fixture-"+uuid4().hex
    role=["--tenant",tenant,"--node",identity,"--epoch",epoch]
    paths=["--state","/state/journal","--peer-policy","/state/peer-policy.json",
           "--tls-cert","/state/node-cert.pem","--tls-key","/state/node-key.pem"]
    def put(path,data):
        pilot.atomic_write(path,data)
        path.chmod(0o600)
    def docker(*args):
        return subprocess.check_output(["docker",*args],text=True).strip()
    def cert(ca,key,part,period):
        return pilot.issue(*ca,key.public_key(),f"spiffe://saintvision.ai/tenant/{tenant}/{part}/epoch/{epoch}",
                           address="127.0.0.1" if part.startswith("node/") else None,valid_for=period)
    def credentials(ca,trust,version,period):
        server=cert(ca,node_key,"node/"+identity,period)
        control=cert(ca,cp_key,"control-plane",period)
        for directory in (cp,state):
            put(directory/"ca.pem",trust)
        put(state/"node-cert.pem",pilot.pem(server)+pilot.pem(ca[1]))
        put(cp/"control-cert.pem",pilot.pem(control)+pilot.pem(ca[1]))
        policy=dict(tenantId=tenant,nodeId=identity,recoveryEpoch=epoch,version=version,
                    expiresAt=pilot._utc_z(min(server.not_valid_after_utc,control.not_valid_after_utc)),
                    clientFingerprints=[pilot.fingerprint(control)])
        put(state/"peer-policy.json",pilot._canonical_json(policy))
        return server
    put(state/"signer.pub",signer.public_bytes_raw())
    put(state/"node-key.pem",pilot.private_pem(node_key))
    put(cp/"control-key.pem",pilot.private_pem(cp_key))
    def launch(exe):
        docker("run","-d","--name",name,"--user",f"{os.getuid()}:{os.getgid()}","--read-only",
               "-p","127.0.0.1::8443","-v",str(exe)+":/inv-node:ro","-v",str(state)+":/state",
               "alpine:3.21","/inv-node","--serve",*role,*paths,"--public-key","/state/signer.pub",
               "--client-ca","/state/ca.pem","--profile","lan-observe-v1","--image","sha256:"+"a"*64,
               "--executable","/fixture","--listen","0.0.0.0:8443")
        for _ in range(80):
            log=subprocess.run(["docker","logs",name],capture_output=True,text=True,check=True)
            if '"listening"' in log.stdout: break
            if docker("inspect","-f","{{.State.Running}}",name)!="true":
                raise AssertionError(log.stderr)
            time.sleep(.1)
        return "https://127.0.0.1:"+docker("port",name,"8443/tcp").split(":")[-1]
    def channel(endpoint,leaf,version):
        return ChannelProof(tenant,identity,epoch,version,endpoint,pilot.fingerprint(leaf))
    def heartbeat(client,proof):
        nonce=secrets.token_hex(32)
        value=client.probe(proof,{"nonce":nonce})
        assert (value["nonce"],value["nodeId"],value["recoveryEpoch"])==(nonce,identity,epoch)
    def floor(exe,leaf,version):
        nonce=secrets.token_hex(32)
        result=json.loads(docker("exec",name,"/inv-node","--observe-peer-policy-floor",*role,*paths,
                                 "--peer-floor-nonce",nonce))
        signature=bytes.fromhex(result.pop("nodeSignature"))
        node_key.public_key().verify(signature,b"saintvision/node-peer-policy-floor/v2\0"+
                                     json.dumps(result,sort_keys=True,separators=(",",":")).encode())
        assert (result["nonce"],result["certificateDER_SHA256"],result["peerPolicyVersion"],
                result["servingExecutableSHA256"])==(nonce,pilot.fingerprint(leaf),version,
                                                      hashlib.sha256(exe.read_bytes()).hexdigest())
    former=authority("previous-runtime",90)
    try:
        before=credentials(former,pilot.pem(former[1]),1,timedelta(days=5))
        endpoint=launch(old_binary)
        heartbeat(pilot.NodeTLSClient(**pilot.tls(cp)),channel(endpoint,before,1))
        floor(old_binary,before,1)
        docker("rm","-f",name)
        switched=credentials(issuer,chain,2,timedelta(hours=71))
        endpoint=launch(binary)
        prior_client=pilot.NodeTLSClient(**pilot.tls(cp))
        heartbeat(prior_client,channel(endpoint,switched,2))
        floor(binary,switched,2)
        remaining=switched.not_valid_after_utc-datetime.now(timezone.utc)
        assert timedelta(0)<remaining<=timedelta(hours=72)
        docker("rm","-f",name)
        renewed=credentials(issuer,chain,3,timedelta(days=6))
        endpoint=launch(binary)
        current=pilot.NodeTLSClient(**pilot.tls(cp))
        heartbeat(current,channel(endpoint,renewed,3))
        floor(binary,renewed,3)
        with pytest.raises(DomainError):
            heartbeat(prior_client,channel(endpoint,renewed,3))
        with pytest.raises(DomainError):
            heartbeat(current,channel(endpoint,switched,2))
    finally:
        subprocess.run(["docker","rm","-f",name],capture_output=True)
