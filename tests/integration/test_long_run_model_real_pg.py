"""A registry-approved model execution renews until the registry withdraws the model (ADR-101)."""

from dataclasses import replace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import psycopg
import pytest

from inv.dispatch import DeliveryWorker
from inv.long_runs import RenewalWorker
from inv.model_registry_binding import RegistryBindingPolicy
from inv.node_transport import NodeDelivery
from inv.sessions import RenewalAuthority
from inv.tooling import ToolGateway
from test_approvals import approval  # noqa: F401
from test_long_run_sessions_real_pg import forget_sessions
from test_long_runs_real_pg import Node, age, evidence, own, poll, session, state, sweep
from test_model_registry_runtime import authorize, registered_runtime  # noqa: F401
from test_model_remote_runtime import remote_runtime  # noqa: F401
from test_model_runtime import claim, locality, model, runtime, sample, storage_subject  # noqa: F401

pytestmark = pytest.mark.postgres


@pytest.fixture
def model_run(registered_runtime):  # noqa: F811
    a = registered_runtime
    g = authorize(a)
    g.profile = replace(g.profile, renewable=True, max_timeout_seconds=90)
    g.gateway = ToolGateway(a.e.db, g.profile)
    own(a, "INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,"
           "certificate_sha256,certificate_not_after,enabled) VALUES(%s,%s,%s,1,'https://127.0.0.1:9443',%s,"
           "clock_timestamp()+interval '1 hour',true) ON CONFLICT DO NOTHING",
        (a.e.tenant, a.e.node, a.e.epoch, "b" * 64))
    own(a, "INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by) "
           "VALUES(%s,%s,2,1,'operator')", (a.e.tenant, a.e.node))
    authority = RenewalAuthority((Ed25519PrivateKey.generate(),), frozenset({"roof:test:1"}), frozenset({g.profile.version}))
    g.e, g.registry_version, g.binding_policy = a.e, a.registry_version, a.policy
    g.fake = Node()
    delivery = NodeDelivery(a.e.db, g.fake, authority=authority)
    g.worker = DeliveryWorker(a.e.db, delivery)
    g.renewer = RenewalWorker(a.e.db, g.fake, delivery.channels, authority)
    assert not claim(g, queue_signing_key=Ed25519PrivateKey.generate()).may_start
    assert g.worker.once(a.e.tenant) == "progress" and poll(g) == "progress"
    assert session(g)["acked_sequence"] == 1
    yield g
    g.renewer.close()
    forget_sessions(a.e)


def registry(g, assignment):
    with psycopg.connect(g.e.owner) as conn:
        conn.execute(f"UPDATE public.model_versions SET {assignment} WHERE model_version_id=%s", (g.registry_version,))


def test_a_withdrawn_model_ends_its_running_execution(model_run):
    g = model_run
    # The bytes are frozen: the end of the retention pin withdraws nothing.
    registry(g, "retention_pinned_until=clock_timestamp()-interval '1 second'")
    age(g, 11)
    assert sweep(g) == [1]
    registry(g, "stage='retired'")
    age(g, 11)
    assert sweep(g) == [] and state(g) == "failed"
    assert session(g)["ended_reason"] == "authority_lost" and session(g)["last_sequence"] == 2
    assert evidence(g)["decision"] == "during-execution.renewal-authority-lost"


@pytest.mark.parametrize("policy", [None, RegistryBindingPolicy("other:1", frozenset({("other", "other")}))])
def test_a_worker_that_does_not_allow_the_model_leaves_it_to_one_that_does(model_run, policy):
    g = model_run
    age(g, 11)
    g.e.db.registry_binding_policy = policy
    assert sweep(g) == [] and state(g) == "running" and session(g)["ended_reason"] is None
    g.e.db.registry_binding_policy = g.binding_policy
    assert sweep(g) == [1]
