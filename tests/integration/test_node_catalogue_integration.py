"""Real PostgreSQL channel binding. TLS transport is separately exercised on Linux."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import uuid4
import psycopg
import pytest
from inv.ids import new_id
from inv.node_channels import node_uri, provision_channel
from inv.observation import NodeObservation
from inv.tooling import NodePrincipal
from pki_support import authority, issue
from test_storage_catalog_api import catalogue, business_login

pytestmark = pytest.mark.postgres


def provision(e, node, version=0):
    cert = issue(authority(), node_uri(node, e.epoch), server=True)
    with psycopg.connect(e.owner) as db:
        provision_channel(db, node, epoch=e.epoch, endpoint="https://127.0.0.1:8443",
                          certificate_der=cert.der, expected_version=version)


def observe(e, node):
    observer = NodeObservation(e.db, None)
    proof, request = observer.begin(node)
    response = dict(nonce=request["nonce"], tenantId=e.tenant, nodeId=node.node_id,
                    recoveryEpoch=e.epoch, profileVersion="a"*64,
                    observedAt=datetime.now(timezone.utc).isoformat())
    snapshot = dict(response, sampleMillis=100, cpuCapacityMillis=2000, cpuBusyMillis=10,
                    memoryCapacityBytes=1024**3, memoryAvailableBytes=1024**3,
                    osType="linux", agentVersion="0.1.0", gpuDevices=[])
    return observer.accept(node, proof, request, response, snapshot=snapshot)


def inventory(e):
    with psycopg.connect(e.owner) as db:
        db.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES (%s,%s,'inventory')",
                   (e.tenant, uuid4().hex))
    n = NodePrincipal(e.tenant, e.node)
    provision(e, n)
    return n


def current(e, n):
    with e.db.transaction(e.tenant) as c:
        return c.execute("SELECT public.business_node_state(%s,%s,NULL,false) AS state",
                         (e.tenant, n.node_id)).fetchone()["state"]


def test_live_binding_and_rotation(env):
    n = inventory(env)
    assert current(env,n)["reason"] == "observation-required"
    assert observe(env,n)["status"] == "online"
    assert current(env,n)["linked"]
    provision(env,n,1)
    assert current(env,n)["reason"] == "observation-required"
    observe(env,n)
    assert current(env,n)["reason"] == "confirmation-required"
    assert current(env,n)["linked"]


def test_five_first_observations_and_retry(env):
    n = inventory(env)
    peers = [n]
    for _ in range(4):
        node = NodePrincipal(env.tenant, new_id("nod"))
        with psycopg.connect(env.owner) as c:
            c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                      (env.tenant, node.node_id, env.epoch))
        provision(env,node)
        peers.append(node)
    with psycopg.connect(env.owner) as c:
        c.execute("LOCK TABLE public.nodes IN ACCESS EXCLUSIVE MODE")
        assert observe(env,n)["status"] == "online"
        assert c.execute("SELECT count(*) FROM inv.business_node_links WHERE tenant_id=%s",
                         (env.tenant,)).fetchone() == (0,)
    with ThreadPoolExecutor(5) as pool:
        assert all(r["status"]=="online" for r in pool.map(lambda p: observe(env,p),peers))
    assert all(current(env,p)["linked"] for p in peers)
    with psycopg.connect(env.owner) as c:
        for status in ("draining","quarantined","offline"):
            c.execute("UPDATE inv.nodes SET status=%s WHERE node_id=%s",(status,n.node_id))
            c.commit()
            assert current(env,n)["reason"] == status
        c.execute("UPDATE inv.control_epoch SET epoch=%s",(uuid4(),))
        c.commit()
        c.execute("SELECT set_config('inv.tenant_id',%s,true)", (env.tenant,))
        assert c.execute("SELECT public.business_node_state(%s,%s,NULL,false)->>'reason'",
                         (env.tenant,peers[1].node_id)).fetchone()==("epoch-changed",)


def test_partial_ledger_and_unrelated_tenant(env):
    n = inventory(env)
    with psycopg.connect(env.owner) as c:
        c.execute("CREATE SCHEMA sv_transition")
    try:
        assert observe(env,n)["status"] == "online"
        assert current(env,n)["reason"] == "ledger-unavailable"
        assert not current(env,n)["linked"]
        with pytest.raises(psycopg.errors.InsufficientPrivilege), env.db.transaction(env.tenant) as c:
            c.execute("SELECT public.business_node_state(%s,%s,NULL,true)",(env.other,n.node_id))
    finally:
        with psycopg.connect(env.owner) as c:
            c.execute("DROP SCHEMA sv_transition")


def test_matching_id_is_not_consent(env):
    from tools.link_business_node import review
    from psycopg.rows import dict_row
    n = inventory(env)
    with psycopg.connect(env.owner) as c:
        c.execute("""INSERT INTO public.nodes(tenant_id,node_id,hostname,os_type,os_version,agent_version,status)
                   VALUES(%s,%s,'legacy','linux','old','old','active')""",(env.tenant,n.node_id))
    observe(env,n)
    assert not current(env,n)["linked"]
    with psycopg.connect(env.owner,row_factory=dict_row) as c:
        proof = review(c,env.tenant,n.node_id)
        assert proof["hostname"] == "legacy" and not proof["linked"]
        with pytest.raises(ValueError):
            review(c,env.tenant,n.node_id,"0"*64)

        review(c,env.tenant,n.node_id,proof["confirmation"])
        assert c.execute("SELECT confirmation FROM inv.business_node_links WHERE node_id=%s",
                         (n.node_id,)).fetchone()["confirmation"] == proof["confirmation"]
    assert current(env,n)["linked"]


def test_readers(env):
    from pathlib import Path
    import json
    policy = json.loads((Path(__file__).resolve().parents[2]/"tools/definer-policy.json").read_bytes())
    with psycopg.connect(env.owner) as c:
        rows = c.execute("""SELECT oid::regprocedure::text,encode(sha256(convert_to(pg_get_functiondef(oid),'UTF8')),'hex')
                FROM pg_proc WHERE proname IN ('business_node_state','link_observed_node')""").fetchall()
        assert len(rows)==2
        for name, digest in rows:
            assert policy["functions"]["public."+name.replace(",",", ")]["definitionSHA256"] == digest


def test_transition_receipt_replacement_and_withdrawal(env):
    n = inventory(env)
    with psycopg.connect(env.owner) as c:
        c.execute("""
          CREATE SCHEMA sv_transition;
          CREATE TABLE sv_transition.operations(operation uuid,scope text,phase text);
          CREATE TABLE sv_transition.closed_node_steps(operation uuid,node_id text,certificate_sha256 text,channel_version bigint);
          CREATE TABLE sv_transition.membership_withdrawals(tenant uuid,epoch uuid,removed_node text,authorization_id uuid);
          CREATE TABLE sv_transition.replacement_enrollments(withdrawal_id uuid,grant_id uuid,node_id text,certificate text);
          CREATE TABLE sv_transition.replacement_readiness(grant_id uuid,authenticated_at timestamptz,floor_sha text);
          GRANT USAGE ON SCHEMA sv_transition TO inv_business_fleet_owner;
          GRANT SELECT ON ALL TABLES IN SCHEMA sv_transition TO inv_business_fleet_owner;
        """)
    try:
        observe(env,n)
        assert current(env,n)["reason"] == "confirmation-required"
        with psycopg.connect(env.owner) as c:
            scope = env.tenant+"/"+env.epoch
            operation,withdrawal,grant = uuid4(),uuid4(),uuid4()
            c.execute("INSERT INTO sv_transition.operations VALUES(%s,%s,'switched')",(operation,scope))
            c.execute("INSERT INTO sv_transition.closed_node_steps SELECT %s,node_id,certificate_sha256,version "
                      "FROM inv.node_channels WHERE tenant_id=%s",(operation,env.tenant))
            c.commit()
            observe(env,n)
            assert current(env,n)["reason"] == "transition-pending"
            assert not current(env,n)["linked"]
            c.execute("UPDATE sv_transition.operations SET phase='complete'")
            c.commit()
            observe(env,n)
            assert current(env,n)["linked"]
            c.execute("INSERT INTO sv_transition.membership_withdrawals VALUES(%s,%s,%s,%s)",
                      (env.tenant,env.epoch,n.node_id,withdrawal))
            new = NodePrincipal(env.tenant,new_id("nod"))
            c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                      (env.tenant,new.node_id,env.epoch))
            c.commit()
            provision(env,new)
            c.execute("INSERT INTO sv_transition.replacement_enrollments SELECT %s,%s,node_id,certificate_sha256 "
                      "FROM inv.node_channels WHERE node_id=%s",(withdrawal,grant,new.node_id))
            c.commit()
            observe(env,new)
            assert current(env,n)["reason"] == "withdrawn"
            assert not current(env,new)["linked"]
            c.execute("INSERT INTO sv_transition.replacement_readiness VALUES(%s,now(),%s)",(grant,"a"*64))
            c.commit()
            observe(env,new)
            assert current(env,new)["linked"] and current(env,new)["reason"] == "ready"
    finally:
        with psycopg.connect(env.owner) as c:
            c.execute("DROP SCHEMA sv_transition CASCADE")


def test_configured_inventory_uses_channel_not_business_status(catalogue,env):
    n = NodePrincipal(env.tenant,env.node)
    provision(env,n)
    observe(env,n)
    c = catalogue
    legacy = c.client.get("/v1/nodes/"+c.records[0]["node"], headers=c.headers)
    assert legacy.json()["node"]["labels"]["availabilityReason"] == "unregistered"
    url = "/v1/nodes/"+n.node_id
    item = c.client.get(url,headers=c.headers)
    assert item.status_code == 200, item.text
    assert item.json()["node"]["status"] == "active"
    assert {r["kind"] for r in item.json()["capabilities"]} == {"cpu","ram"}
    from test_business_journeys import manager, register
    manager(c)
    assert register(c,c.records[0]["node"]).status_code == 404
    assert register(c,n.node_id).status_code == 201
    offers = c.client.get(url+"/offers", headers=c.headers)
    assert offers.status_code==200 and len(offers.json()["capabilities"])==2
    with psycopg.connect(env.owner) as db:
        db.execute("UPDATE inv.nodes SET status='draining' WHERE node_id=%s",(env.node,))
    assert register(c,n.node_id,"/srv/second").status_code==404
    with psycopg.connect(env.owner) as db:
        db.execute("UPDATE inv.nodes SET status='quarantined' WHERE node_id=%s",(env.node,))
    assert c.client.get(url,headers=c.headers).json()["node"]["labels"]["availabilityReason"] == "quarantined"


def test_verified_renewal_allows_new_binding_after_rotation(env):
    from test_regular_renewal_fence import scope, stop_window
    n = inventory(env)
    renewal, proof = scope(env, prior_version=1)
    observe(env,n)
    assert not current(env,n)["linked"]
    assert renewal.publish(lambda *_: None) == "restarting"
    assert current(env,n)["reason"] == "transition-pending"
    stop_window(renewal, proof)
    assert renewal.verify(*proof) == "verified"
    observe(env,n)
    assert current(env,n)["linked"] and current(env,n)["reason"] == "ready"


def test_channel_epoch_renewal_needs_new_observation(env):
    from inv.db import Database
    n = inventory(env)
    observe(env,n)
    env.epoch = str(uuid4())
    with psycopg.connect(env.owner) as c:
        c.execute("UPDATE inv.control_epoch SET epoch=%s", (env.epoch,))
        c.execute("UPDATE inv.nodes SET recovery_epoch=%s WHERE node_id=%s", (env.epoch,env.node))
    env.db = Database(env.runtime,recovery_epoch=env.epoch)
    assert current(env,n)["reason"] == "epoch-changed"
    provision(env,n,1)
    assert current(env,n)["reason"] == "observation-required"
    observe(env,n)
    assert current(env,n)["linked"] and current(env,n)["reason"] == "confirmation-required"
