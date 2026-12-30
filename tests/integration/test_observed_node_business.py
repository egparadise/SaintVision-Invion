"""Business work on a Node that only its own authenticated first observation put in the inventory.

No test here writes a public.nodes row: 0087 does, from ``NodeObservation``, and leaves it at
``enrolling``.  The TLS exchange with the real Go Node is in test_node_storage_transport.py.
"""

import psycopg
import pytest

import on_site_evidence
import operational_readiness
from inv.business_auth import catalogued
from inv.errors import DomainError
from test_model_commit import count, model  # noqa: F401 -- fixture
from test_model_locality import locality, observe as locate, reserve  # noqa: F401 -- fixture
from test_node_catalogue_integration import observe, provision
from test_storage_commit import accept, counts, prepare, sample, storage_subject  # noqa: F401 -- fixture

pytestmark = pytest.mark.postgres


def BIND_NODE(e, node):
    """Used by the ``sample`` fixture in place of an inserted inventory row."""
    assert observe(e, node)["status"] == "online"
    with psycopg.connect(e.owner) as c:
        assert c.execute("SELECT n.status,l.node_id IS NOT NULL FROM public.nodes n LEFT JOIN inv.business_node_links l"
                         " USING(tenant_id,node_id) WHERE n.tenant_id=%s", (e.tenant,)).fetchall() == [("enrolling", True)]


def registered(e, tenant=None):
    with psycopg.connect(e.owner) as c:
        return next(row["count"] for row in operational_readiness.inputs(c, tenant or e.tenant)["inputs"]
                    if row["input"] == "registered nodes")


def usable(e, tenant=None):
    with e.db.transaction(tenant or e.tenant) as conn:
        return catalogued(conn, tenant or e.tenant, e.node)


def test_folder_check_and_readiness_accept_the_observed_node(sample):  # noqa: F811
    assert registered(sample.e) == 1 and usable(sample.e)
    accept(sample, prepare(sample)[1])
    assert counts(sample) == (1, 1, 1)


def test_model_commit_and_placement_accept_the_observed_node(locality):  # noqa: F811
    assert count(locality) == 1  # the fixture committed through ModelManifestStore
    assert locate(locality).verified_nodes == (locality.e.node,)
    assert reserve(locality)["placement"]["nodeId"] == locality.e.node


@pytest.mark.parametrize("change", [
    "UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s",
    "UPDATE inv.nodes SET status='draining' WHERE tenant_id=%s",
    "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '16 seconds' WHERE tenant_id=%s",
    "UPDATE inv.node_channels SET enabled=false,version=version+1 WHERE tenant_id=%s",
    "UPDATE inv.nodes SET recovery_epoch=gen_random_uuid() WHERE tenant_id=%s",
    "UPDATE public.nodes SET status='retired' WHERE tenant_id=%s",
    "UPDATE public.nodes SET status='lost' WHERE tenant_id=%s",
])
def test_a_link_that_is_no_longer_current_is_refused(sample, change):  # noqa: F811
    _, envelope = prepare(sample)
    with psycopg.connect(sample.e.owner) as c:
        c.execute(change, (sample.e.tenant,))
    assert not usable(sample.e) and registered(sample.e) == 0
    with pytest.raises(DomainError):
        accept(sample, envelope)
    assert counts(sample) == (0, 0, 0)


def test_a_withdrawn_node_keeps_no_right_from_its_old_link(sample):  # noqa: F811
    """The transition ledger withdraws a device; its immutable link row stays behind."""
    from inv.tooling import NodePrincipal

    e = sample.e
    ledger = """CREATE SCHEMA sv_transition;
        CREATE TABLE sv_transition.membership_withdrawals(tenant uuid,epoch uuid,removed_node text,authorization_id text);
        CREATE TABLE sv_transition.operations(operation text,scope text,phase text);
        CREATE TABLE sv_transition.closed_node_steps(operation text,node_id text,certificate_sha256 text,channel_version bigint);
        CREATE TABLE sv_transition.replacement_enrollments(withdrawal_id text,grant_id text,node_id text,certificate text);
        CREATE TABLE sv_transition.replacement_readiness(grant_id text,authenticated_at timestamptz,floor_sha text);
        GRANT USAGE ON SCHEMA sv_transition TO inv_business_fleet_owner;
        GRANT SELECT ON ALL TABLES IN SCHEMA sv_transition TO inv_business_fleet_owner"""
    try:
        with psycopg.connect(e.owner) as c:
            c.execute(ledger)
            c.execute("INSERT INTO sv_transition.membership_withdrawals VALUES(%s,%s,%s,'withdrawal')",
                      (e.tenant, e.epoch, e.node))
        with e.db.transaction(e.tenant) as conn:
            state = conn.execute("SELECT public.business_node_state(%s,%s,NULL,false) AS s", (e.tenant, e.node)).fetchone()["s"]
        assert (state["linked"], state["reason"]) == (True, "withdrawn")
        assert not usable(e) and registered(e) == 0
        # A later observation of the same device does not bring the old link back.
        observe(e, NodePrincipal(e.tenant, e.node))
        assert not usable(e) and registered(e) == 0
    finally:
        with psycopg.connect(e.owner) as c:
            c.execute("DROP SCHEMA IF EXISTS sv_transition CASCADE")


def test_a_replaced_certificate_needs_more_than_the_old_link(sample):  # noqa: F811
    from inv.tooling import NodePrincipal

    node = NodePrincipal(sample.e.tenant, sample.e.node)
    provision(sample.e, node, 1)
    assert not usable(sample.e)
    # Observed again, but nobody confirmed the replacement: the first link does not carry over.
    observe(sample.e, node)
    assert not usable(sample.e) and registered(sample.e) == 0


def test_another_tenant_never_sees_the_link(sample):  # noqa: F811
    assert not usable(sample.e, sample.e.other) and registered(sample.e, sample.e.other) == 0


SILENT = {
    "as it is": None,
    "quarantined": "UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s",
    "draining": "UPDATE inv.nodes SET status='draining' WHERE tenant_id=%s",
    "silent": "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '16 seconds' WHERE tenant_id=%s",
    "channel off": "UPDATE inv.node_channels SET enabled=false,version=version+1 WHERE tenant_id=%s",
    "another epoch": "UPDATE inv.nodes SET recovery_epoch=gen_random_uuid() WHERE tenant_id=%s",
    "another certificate": "UPDATE inv.nodes SET observed_certificate=repeat('0',64) WHERE tenant_id=%s",
    "retired": "UPDATE public.nodes SET status='retired' WHERE tenant_id=%s",
}


@pytest.mark.parametrize("linked", [True, False], ids=["linked", "enrolled before links"])
@pytest.mark.parametrize("change", SILENT.values(), ids=SILENT)
def test_on_site_evidence_counts_only_a_node_whose_current_certificate_answers(sample, linked, change):  # noqa: F811
    """An inventory row that is ``active`` without a link is not taken on its stored status."""
    e = sample.e
    with psycopg.connect(e.owner) as c:
        if not linked:  # what a Node enrolled by its bootstrap token looks like; the link table is append-only
            c.execute("SET LOCAL session_replication_role=replica")
            assert c.execute("DELETE FROM inv.business_node_links WHERE tenant_id=%s", (e.tenant,)).rowcount == 1
            c.execute("UPDATE public.nodes SET status='active' WHERE tenant_id=%s", (e.tenant,))
            c.execute("SET LOCAL session_replication_role=origin")
        if change:
            c.execute(change, (e.tenant,))
    assert on_site_evidence.Site(e.owner, str(e.tenant)).nodes() == (set() if change else {e.node})
    assert on_site_evidence.Site(e.owner, str(e.other)).nodes() == set()
