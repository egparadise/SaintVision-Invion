"""Offline fleet fixture: real old/new serving PIDs and authenticated policy floors."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import time
import sys
import tarfile
from urllib.parse import urlsplit

import psycopg
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest


def run_cycle(tmp, pilot, old_binary, binary, tenant, epoch, identity, signer, node_key, cp_key, issuer, chain):
    from inv.node_channels import ChannelProof, NodePrincipal, provision_channel
    from inv.errors import DomainError
    from rehearse import authority

    state=tmp/"runtime-cycle"
    state.mkdir(mode=0o700)
    cp=tmp/"cycle-client"
    cp.mkdir(mode=0o700)
    name="node-fixture-"+uuid4().hex
    # Use an isolated tenant so the earlier five-channel transition remains intact.
    tenant=str(uuid4())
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
    executables = tmp/"runtime-executables"
    executables.mkdir(mode=0o700)
    def launch(exe,port=""):
        # The legacy observer binds UID(journal) == UID(PID 1) == UID(executable).
        # go build ran in the runner account; stage its exact bytes as the serving UID.
        owned = executables/exe.name
        if not owned.exists():
            with exe.open("rb") as src, owned.open("xb") as dst:
                shutil.copyfileobj(src,dst)
            owned.chmod(0o500)
        info = owned.stat()
        assert info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o500
        assert hashlib.sha256(owned.read_bytes()).digest() == hashlib.sha256(exe.read_bytes()).digest()
        docker("run","-d","--name",name,"--user",f"{os.getuid()}:{os.getgid()}","--read-only",
               "-p",f"127.0.0.1:{port}:8443","-v",str(owned)+":/inv-node:ro","-v",str(state)+":/state",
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
        from node_plain_floor import observe
        cid = docker("inspect", "-f", "{{.Id}}", name)
        result = json.loads(observe(cid, tenant, identity, epoch, nonce))
        signature=bytes.fromhex(result.pop("nodeSignature"))
        node_key.public_key().verify(signature,(b"saintvision/node-peer-policy-floor/v2\0" if exe==old_binary else b"saintvision/node-peer-policy-floor/v3\0")+
                                     json.dumps(result,sort_keys=True,separators=(",",":")).encode())
        assert (result["nonce"],result["certificateDER_SHA256"],result["peerPolicyVersion"],
                result["servingExecutableSHA256"])==(nonce,pilot.fingerprint(leaf),version,
                                                      hashlib.sha256(exe.read_bytes()).hexdigest())
        result["nodeSignature"]=signature.hex()
        return result
    former=authority("previous-runtime",90)
    try:
        before=credentials(former,pilot.pem(former[1]),1,timedelta(days=5))
        previous_endpoint=endpoint=launch(old_binary)
        heartbeat(pilot.NodeTLSClient(**pilot.tls(cp)),channel(endpoint,before,1))
        floor(old_binary,before,1)
        docker("rm","-f",name)
        switched=credentials(issuer,chain,2,timedelta(hours=71))
        # The same credentials on the old Node first: the old tool must work with what it was made for.
        endpoint=launch(old_binary)
        legacy_observation=floor(old_binary,switched,2)
        remaining=switched.not_valid_after_utc-datetime.now(timezone.utc)
        assert timedelta(0)<remaining<=timedelta(hours=72)
        from node_transition import register_offline_pilot_node
        dsn=os.environ["TRANSITION_FIXTURE_DSN"]
        node=dict(nodeId=identity,nodeIP="127.0.0.1",nodePort=urlsplit(endpoint).port)
        config=dict(tenantId=tenant,epoch=epoch,adminDSN=dsn,nodes=[node],
                    caMode="external-intermediate",caBundleSHA256=hashlib.sha256(chain).hexdigest())
        pilot.save(cp,config)
        with psycopg.connect(dsn) as conn:
            conn.execute("INSERT INTO inv.tenants VALUES (%s,'normal-renewal-fixture')",(tenant,))
            register_offline_pilot_node(conn,dict(tenantId=tenant,epoch=epoch,nodeId=identity))
            principal = NodePrincipal(tenant, identity)
            for expected, address, leaf in ((0, previous_endpoint, before), (1, endpoint, switched)):
                assert provision_channel(conn, principal, epoch=epoch, endpoint=address,
                                         certificate_der=leaf.public_bytes(serialization.Encoding.DER),
                                         expected_version=expected) == expected + 1
        (cp/"public").mkdir()
        put(cp/"public/node-cert.pem",(state/"node-cert.pem").read_bytes())
        put(cp/"peer-policy.json",(state/"peer-policy.json").read_bytes())
        put(cp/"registry",b"[]")
        password=secrets.token_hex(24).encode()
        put(cp/"issuer-pass",password)
        put(cp/"issuer-key",issuer[0].private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                                    serialization.BestAvailableEncryption(password)))
        csr=x509.CertificateSigningRequestBuilder().subject_name(x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME,identity)])).sign(node_key,None)
        put(cp/"request",csr.public_bytes(serialization.Encoding.PEM))
        root=Path(__file__).resolve().parents[1]
        operating=root/"previous-node"
        # After the transition only the assembled normal-renewal package prepares a renewal.
        from package_normal_renewal import package
        installed=tmp/"normal-package"
        package(operating,tmp/"normal-package.tar")
        with tarfile.open(tmp/"normal-package.tar") as archive:
            archive.extractall(installed,filter="data")
        def prepare(tool,value,output):
            put(cp/"observation",json.dumps(value).encode())
            return subprocess.run([sys.executable,tool/"tools/lan_pilot.py","--state",cp,"prepare-leaf-rotation","--csr",cp/"request",
                                   "--peer-floor-observation",cp/"observation","--peer-floor-nonce",value["nonce"],
                                   "--ca-key",cp/"issuer-key","--ca-key-password-file",cp/"issuer-pass","--ca-chain",cp/"ca.pem",
                                   "--revocations",cp/"registry","--safety-window-hours","72","--overlap-seconds","3600",
                                   "--leaf-valid-seconds","518100","--output",output],capture_output=True,text=True)
        def verdict(tool,value):
            """What the verifier in that tool says about this observation alone."""
            probe=("import json,sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); import peer_policy_phase as phase; "
                   "value=json.loads(Path(sys.argv[2]).read_bytes()); "
                   "phase.verify_floor(value,Path(sys.argv[3]).read_bytes(),value,nonce=value['nonce'])")
            put(tmp/"verdict-observation",json.dumps(value).encode())
            done=subprocess.run([sys.executable,"-c",probe,tool/"deploy/lan",tmp/"verdict-observation",state/"node-cert.pem"],
                                capture_output=True,text=True)
            return done.returncode,done.stderr.strip().splitlines()[-1:]
        def everything():
            """All files of both sides and all channel rows. The observation is this test's own input."""
            files={str(path):path.read_bytes() for folder in (cp,state) for path in folder.rglob("*")
                   if path.is_file() and path!=cp/"observation"}
            with psycopg.connect(dsn) as conn:
                return files,[conn.execute(f"SELECT * FROM inv.{table} WHERE tenant_id=%s ORDER BY 1,2,3",(tenant,)).fetchall()
                              for table in ("node_channels","node_channel_audit")]
        legacy=tmp/"legacy-proposal"
        assert legacy_observation["schemaVersion"]=="saintvision-node-peer-policy-floor:2"
        assert verdict(operating,legacy_observation)==(0,[])
        done=prepare(operating,legacy_observation,legacy)
        assert done.returncode==0,done.stderr
        assert (legacy/"node-cert.pem").is_file()
        # Now the Node itself is replaced. Credentials, endpoint and policy stay the same.
        docker("rm","-f",name)
        assert launch(binary,urlsplit(endpoint).port)==endpoint
        prior_client=pilot.NodeTLSClient(**pilot.tls(cp))
        heartbeat(prior_client,channel(endpoint,switched,2))
        observation=floor(binary,switched,2)
        assert observation["schemaVersion"]=="saintvision-node-peer-policy-floor:3"
        output=tmp/"normal-proposal"
        before_refusal=everything()
        done=prepare(operating,observation,output)
        assert done.returncode!=0 and "prepare-leaf-rotation failed (ValueError)" in done.stdout+done.stderr
        assert verdict(operating,observation)==(1,["ValueError: Actual Node floor observation shape differs"])
        assert not list(tmp.glob(output.name+"*")) and everything()==before_refusal
        # The same observation and nonce.
        assert verdict(installed,observation)==(0,[])
        done=prepare(installed,observation,output)
        assert done.returncode==0,done.stderr
        renewed=x509.load_pem_x509_certificate((output/"node-cert.pem").read_bytes())
        docker("rm","-f",name)
        put(state/"node-cert.pem",(output/"node-cert.pem").read_bytes())
        put(state/"peer-policy.json",(output/"peer-policy-overlap.json").read_bytes())
        put(cp/"control-cert.pem",(output/"control-cert.pem").read_bytes())
        endpoint=launch(binary)
        heartbeat(prior_client,channel(endpoint,renewed,3))
        heartbeat(pilot.NodeTLSClient(**pilot.tls(cp)),channel(endpoint,renewed,3))
        floor(binary,renewed,3)
        docker("rm","-f",name)
        put(state/"peer-policy.json",(output/"peer-policy-final.json").read_bytes())
        endpoint=launch(binary)
        current=pilot.NodeTLSClient(**pilot.tls(cp))
        heartbeat(current,channel(endpoint,renewed,3))
        floor(binary,renewed,4)
        with pytest.raises(DomainError):
            heartbeat(prior_client,channel(endpoint,renewed,3))
        with pytest.raises(DomainError):
            heartbeat(current,channel(endpoint,switched,2))
    finally:
        subprocess.run(["docker","rm","-f",name],capture_output=True)
