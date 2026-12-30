from test_business_start_node import *
@pytest.mark.parametrize("env", ["empty_resources"], indirect=True)
def test_admission(operated,monkeypatch):
    import json
    import subprocess
    import time
    from dataclasses import replace
    import psycopg
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from inv.long_runs import RenewalWorker
    from inv.node_channels import provision_channel
    from inv.node_transport import NodeDelivery
    from inv.sessions import RenewalAuthority
    from test_node_delivery import start

    a, f = operated, operated.node
    f.daemon.terminate()
    f.daemon.communicate(timeout=12)
    key = Ed25519PrivateKey.generate()
    f.runtime.profile = replace(f.profile, renewable=True, max_timeout_seconds=90)
    limits = f.path / "limits.json"
    limits.write_text(json.dumps(dict(
        protocols=[1, 2], maxConcurrent=1, totalCpuMillis=1000,
        maxCpuMillisPerExecution=500, totalMemoryBytes=1024**3,
        maxMemoryBytesPerExecution=64*1024**2, maxWallSeconds=600,
        maxLeaseWindowSeconds=50, renewalPublicKeys=[dict(
            state="active", publicKey=base64.b64encode(key.public_key().public_bytes_raw()).decode())])))
    subprocess.run(["sudo", "chown", "root:root", str(limits)], check=True)
    f.args.extend(["--limits", str(limits)])
    start(f)
    with psycopg.connect(a.e.owner) as conn:
        provision_channel(conn, f.node, epoch=a.e.epoch, endpoint=f.endpoint,
                          certificate_der=f.server_cert.der, expected_version=2)
    f.runtime.observe()
    assert "long_runs_unsupported" in readiness(a)["blockedBy"]
    from node_provision_support import operate
    operate(f, "--limits", str(limits))
    view = readiness(a)
    assert view["canPrepare"] and view["profile"]["renewable"]
    authority = RenewalAuthority((key,), frozenset({f.runtime.policy_version}), frozenset({f.profile.version}))
    delivery = NodeDelivery(a.e.db, f.client, authority=authority)
    worker = DeliveryWorker(a.e.db, delivery, output_provider=f.storage.provider)
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from uuid import uuid4
    from inv.observation import NodeObservation
    from fastapi.testclient import TestClient
    from collections import Counter
    stats = Counter()
    obs = NodeObservation(a.e.db, f.client)
    original = type(f.client).probe
    snapshot = type(f.client).resource_snapshot
    def snap(self,*args):
        started.set()
        return snapshot(self,*args)
    def probe(self,*args,**kwargs):
        ready.set()
        assert started.wait(5)
        time.sleep(.012)
        try:
            return original(self,*args,**kwargs)
        except Exception as e:
            stats["heartbeat:"+str(getattr(e,'code',type(e).__name__))+":"+str(getattr(e,'status',0))]+=1
            raise
    monkeypatch.setattr(type(f.client),"probe",probe)
    monkeypatch.setattr(type(f.client),"resource_snapshot",snap)
    def background():
        if ready.wait(5):
            try:
                obs.poll_resources(f.node)
                stats['snapshot_ok']+=1
            except Exception as e:
                stats['snapshot:'+str(getattr(e,'code',type(e).__name__))]+=1
        else:
            started.set()
    with ThreadPoolExecutor(4) as pool:
      for i in range(40):
        ready,started=Event(),Event()
        program=b"print('accepted')\n"
        run, body = new_request(a, files={"src/app.py": program})
        body["workload"]["command"].append("src/app.py")
        body["workload"]["resources"] = f.workload["resources"]
        prepared = prepare(a, run, body, status=201).json()
        request = {"startId": body["startId"], "approvalId": prepared["approval"]["approvalId"],
                   "expectedVersion": prepared["run"]["version"]}
        approve(a, prepared["approval"])
        url=f"{a.base}/runs/{run}/start/enqueue"
        headers={"Authorization":"Bearer "+a.jwt.token("requester"),"Idempotency-Key":uuid4().hex}
        def submit():
            with_client=TestClient(a.app,raise_server_exceptions=False)
            return with_client.post(url,json=request,headers=headers)
        bg=pool.submit(background)
        results=[pool.submit(submit) for _ in range(2)]
        responses=[future.result() for future in results]
        bg.result()
        for r in responses:
            stats[str(r.status_code)+":"+str(r.json().get("code"))+":"+str(r.json().get("retryable"))]+=1
        print("ADMISSION",i,dict(stats),flush=True)
        answer=submit()
        assert answer.status_code==202,answer.json().get("code")
        cid=answer.json()["commandId"]
        assert all(r.json()["commandId"]==cid for r in responses if r.status_code==202)
        for _ in range(80):
            if worker.once(a.e.tenant, command_id=cid)=="stopped":
                break
            time.sleep(.25)
        else:
            pytest.fail("delivery timeout")
        assert own(a,"SELECT count(*) FROM inv.execution_attempts WHERE run_id=%s",(run,))==[(1,)]
    assert stats["202:None:None"]==80
