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
    from copy import copy
    from business_start_support import provision_account, business_id
    from inv import workspace_api
    other=copy(a)
    other.jwt=copy(a.jwt)
    other.jwt.token=lambda name:a.jwt.token("other" if name=="requester" else name)
    uid=business_id("user")
    with psycopg.connect(a.e.owner,autocommit=True) as conn:
        for scope,grant in [(None,"account-only"),(a.project,"request")]:
            if scope:
                call(a,"PUT",f"{a.base}/members/{uid}",{"roleCode":"operator"},status=200)
            assert provision_account.apply(conn,reason="parallel admission",tenant=str(a.e.tenant),
                project=scope,user=uid,subject=a.jwt.subject("other"),grant=grant)["linked"]
    other.workspace=call(a,"POST",a.base+"/workspaces",{"name":"second"},status=201).json()["workspaceId"]
    def make(person):
        program=b"print('accepted')\n"
        run, body = new_request(person, files={"src/app.py": program})
        body["workload"]["command"].append("src/app.py")
        body["workload"]["resources"] = f.workload["resources"]
        prepared = prepare(person, run, body, status=201).json()
        request = {"startId": body["startId"], "approvalId": prepared["approval"]["approvalId"],
                   "expectedVersion": prepared["run"]["version"]}
        approve(a, prepared["approval"])
        url=f"{a.base}/runs/{run}/start/enqueue"
        headers={"Authorization":"Bearer "+person.jwt.token("requester"),"Idempotency-Key":uuid4().hex}
        def submit():
            return TestClient(a.app,raise_server_exceptions=False).post(url,json=request,headers=headers)
        return run,submit
    with monkeypatch.context() as check:
        ready,started=Event(),Event()
        started.set()
        observed=[]
        def wait_unlocked(delay):
            with psycopg.connect(a.e.owner) as conn:
                for table in ("nodes","node_channels","node_probes","runs","resource_leases"):
                    conn.execute("SELECT 1 FROM inv."+table+" FOR UPDATE NOWAIT")
            observed.append(delay)
        def busy(*args,**kwargs):
            from inv.errors import DomainError
            raise DomainError("NODE-0050","Node observation capacity reached",503,retryable=True)
        check.setattr(workspace_api,"sleep",wait_unlocked)
        check.setattr(type(f.client),"probe",busy)
        run,submit=make(a)
        response=submit()
        assert response.status_code==503 and response.json()["retryable"]
        assert observed==[.05,.10,.20,.40]
        print("PERSISTENT_BUSY_LOCK_CHECK",observed)
    with ThreadPoolExecutor(4) as pool:
      for i in range(40):
        ready,started=Event(),Event()
        pending=[make(a),make(other)]
        bg=pool.submit(background)
        results=[pool.submit(submit) for run,submit in pending]
        responses=[future.result() for future in results]
        bg.result()
        for r in responses:
            if r.status_code != 202:
                print("REFUSAL", r.status_code, r.json().get("code"), r.json().get("detail","")[:120], r.json().get("retryable"))
            stats[str(r.status_code)+":"+str(r.json().get("code"))+":"+str(r.json().get("retryable"))]+=1
        print("ADMISSION",i,dict(stats),flush=True)
        commands=set()
        for (run,submit),response in zip(pending,responses):
            assert response.status_code==202,response.json().get("code")
            cid=response.json()["commandId"]
            assert submit().json()["commandId"]==cid
            commands.add(cid)
            for _ in range(80):
                if worker.once(a.e.tenant,command_id=cid)=="stopped":
                    break
                time.sleep(.25)
            else:
                pytest.fail("delivery timeout")
            assert own(a,"SELECT count(*) FROM inv.execution_attempts WHERE run_id=%s",(run,))==[(1,)]
        assert len(commands)==2
    assert stats["202:None:None"]==80
    assert stats["snapshot_ok"]>0 and stats["heartbeat:NODE-0050:503"]>0
