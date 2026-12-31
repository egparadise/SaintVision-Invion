"""Model version registry and lineage (VF-CL-03, existing S10 substrate).

This exercises the model *version* registry and its lineage graph -- the S10-ST
Model / ModelVersion / ModelLineage substrate and services/lineage.py -- which had
no direct test coverage. It is separate from the VF-CX-02 ModelManifest/Shard
contract (still to land) and does not touch it.

Each assertion guards a way a model could be treated as trustworthy without being
so:

* a version is ``draft`` until verified, and ``released`` demands verification,
  a retention pin and full traceability -- the database enforces the first two,
  the service the third (AC-10);
* two names for identical weights is a mistake the unique checksum catches;
* a traceback reports what is *missing*, so a model nobody recorded anything
  about does not read as fully traceable;
* a non-owner scoped to one tenant cannot see another tenant's versions.

The fully-traceable *success* path additionally needs eval_run and approval
fixtures (FK chains into evaluation/execution); it is left to a follow-up, and
the refusal that a missing eval_run/approval produces is asserted here instead.
"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from saintvision.db.session import tenant_scope
from saintvision.errors import InvError
from saintvision.ids import new_id
from saintvision.services import lineage as lineage_service
from measurement_support import record_measurement
from saintvision.services.lineage import LineageEdge

pytestmark = pytest.mark.postgres

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 9, 15, 7, 0, 0, tzinfo=UTC)
LATER = dt.datetime(2027, 1, 1, tzinfo=UTC)
SHA = "e" * 64
OTHER_SHA = "f" * 64


@pytest.fixture
def registry(owner_engine, two_tenants):
    """Tenant A: a project, a model, and a dataset to hang versions and lineage off."""
    tenant_a, tenant_b = two_tenants
    ids = {
        "tenant_a": tenant_a,
        "tenant_b": tenant_b,
        "project_id": new_id("project"),
        "model_id": new_id("model"),
        "dataset_id": new_id("dataset"),
    }
    with owner_engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO projects (project_id, tenant_id, code, display_name, status, "
                "created_at, version) VALUES (:p, :t, 'a', 'A', 'active', now(), 1)"
            ),
            {"p": ids["project_id"], "t": tenant_a},
        )
        c.execute(
            text(
                "INSERT INTO models (model_id, tenant_id, project_id, name, created_at) "
                "VALUES (:m, :t, :p, 'classifier', now())"
            ),
            {"m": ids["model_id"], "t": tenant_a, "p": ids["project_id"]},
        )
        c.execute(
            text(
                "INSERT INTO datasets (dataset_id, tenant_id, project_id, name, created_at) "
                "VALUES (:d, :t, :p, 'corpus', now())"
            ),
            {"d": ids["dataset_id"], "t": tenant_a, "p": ids["project_id"]},
        )
    ids["owner_engine"] = owner_engine       # the tests stand in for the kernel's measurement writer (0054)
    return ids


def _verify(session, registry, mv, *, content_sha256=SHA, measured_sha256=None):
    """Verify through the seam (0054): record a measurement of ``mv`` as the
    kernel would, then bind it."""
    measurement_id = record_measurement(
        registry["owner_engine"], tenant_id=registry["tenant_a"],
        model_version_id=mv.model_version_id, sha256=measured_sha256 or content_sha256,
    )
    return lineage_service.verify_model_version(
        session, tenant_id=registry["tenant_a"], model_version_id=mv.model_version_id,
        measurement_id=measurement_id, content_sha256=content_sha256, now=NOW,
    )


def _draft(session, registry, *, version="1", sha=SHA, producer=None):
    return lineage_service.register_model_version(
        session,
        tenant_id=registry["tenant_a"],
        model_id=registry["model_id"],
        version=version,
        produced_by_run_id=producer,
        content_sha256=sha,
        uri=f"inv://models/classifier@{version}/w.safetensors",
        now=NOW,
    )


def test_a_registered_version_starts_as_draft(app_sessionmaker, registry):
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry)
                assert mv.stage == "draft"
                assert mv.verified_at is None
                assert mv.retention_pinned_until is None


def test_registering_requires_a_hex_sha256_and_an_existing_model(app_sessionmaker, registry):
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                with pytest.raises(InvError, match="SHA-256"):
                    _draft(session, registry, sha="NOTAHEX")
                with pytest.raises(InvError, match="model not found"):
                    lineage_service.register_model_version(
                        session, tenant_id=registry["tenant_a"], model_id=new_id("model"),
                        version="1", content_sha256=SHA, uri="inv://models/x@1/w", now=NOW,
                    )


def test_identical_weights_under_two_names_is_refused(owner_engine, app_sessionmaker, registry):
    """content_sha256 is unique per tenant: the same bytes are one build."""
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                _draft(session, registry, version="1", sha=SHA)
    with pytest.raises(IntegrityError):
        with app_sessionmaker() as session:
            with session.begin():
                with tenant_scope(session, registry["tenant_a"]):
                    _draft(session, registry, version="2", sha=SHA)


def test_verify_sets_the_timestamp_and_rejects_a_mismatch(app_sessionmaker, registry):
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry)
                with pytest.raises(InvError, match="does not match"):
                    _verify(session, registry, mv, content_sha256=OTHER_SHA, measured_sha256=SHA)
                verified = _verify(session, registry, mv)
                assert verified.verified_at is not None
                assert verified.verified_measurement_id is not None


def test_a_retention_pin_only_extends(app_sessionmaker, registry):
    earlier = dt.datetime(2026, 6, 1, tzinfo=UTC)
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry)
                lineage_service.pin_retention(
                    session, tenant_id=registry["tenant_a"],
                    model_version_id=mv.model_version_id, until=LATER,
                )
                lineage_service.pin_retention(
                    session, tenant_id=registry["tenant_a"],
                    model_version_id=mv.model_version_id, until=earlier,
                )
                assert mv.retention_pinned_until == LATER


def test_release_is_refused_until_verified_then_pinned_then_traceable(app_sessionmaker, registry):
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry)
                # 1. unverified
                with pytest.raises(InvError, match="unverified"):
                    lineage_service.release_model_version(
                        session, tenant_id=registry["tenant_a"],
                        model_version_id=mv.model_version_id, now=NOW,
                    )
                _verify(session, registry, mv)
                # 2. verified but unpinned
                with pytest.raises(InvError, match="retention pinned"):
                    lineage_service.release_model_version(
                        session, tenant_id=registry["tenant_a"],
                        model_version_id=mv.model_version_id, now=NOW,
                    )
                lineage_service.pin_retention(
                    session, tenant_id=registry["tenant_a"],
                    model_version_id=mv.model_version_id, until=LATER,
                )
                # 3. verified and pinned but no lineage -> not fully traceable
                with pytest.raises(InvError, match="not fully traceable"):
                    lineage_service.release_model_version(
                        session, tenant_id=registry["tenant_a"],
                        model_version_id=mv.model_version_id, now=NOW,
                    )


def test_the_database_refuses_released_without_verification_and_pin(owner_engine, app_sessionmaker, registry):
    """The stage guard is a CHECK constraint, not only service logic."""
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry)
                version_id = mv.model_version_id
    with pytest.raises(IntegrityError):
        with owner_engine.begin() as c:
            c.execute(
                text("UPDATE model_versions SET stage = 'released' WHERE model_version_id = :v"),
                {"v": version_id},
            )


def test_record_lineage_rejects_unknown_kinds_and_is_idempotent(app_sessionmaker, registry):
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry)
                with pytest.raises(InvError, match="unknown lineage kind"):
                    lineage_service.record_lineage(
                        session, tenant_id=registry["tenant_a"],
                        model_version_id=mv.model_version_id,
                        edge=LineageEdge(kind="astrology", subject_id="x"), now=NOW,
                    )
                # Card 261: a subject that does not exist is refused here rather
                # than reported as ``dangling`` by every later trace. The refusal
                # is the one absence answer, so a fabricated id cannot be used to
                # probe for a real one.
                with pytest.raises(InvError, match="lineage subject not found"):
                    lineage_service.record_lineage(
                        session, tenant_id=registry["tenant_a"],
                        model_version_id=mv.model_version_id,
                        edge=LineageEdge(kind="approval", subject_id=new_id("approval")),
                        now=NOW,
                    )
                # Idempotence needs a subject that is really there.
                dataset_version = lineage_service.register_dataset_version(
                    session, tenant_id=registry["tenant_a"],
                    dataset_id=registry["dataset_id"], version="1.0.0",
                    content_sha256="c" * 64, uri="inv://datasets/corpus@1.0.0", now=NOW,
                )
                edge = LineageEdge(
                    kind="dataset_version", subject_id=dataset_version.dataset_version_id
                )
                first = lineage_service.record_lineage(
                    session, tenant_id=registry["tenant_a"],
                    model_version_id=mv.model_version_id, edge=edge, now=NOW,
                )
                again = lineage_service.record_lineage(
                    session, tenant_id=registry["tenant_a"],
                    model_version_id=mv.model_version_id, edge=edge, now=NOW,
                )
                assert (first.model_version_id, first.subject_id) == (
                    again.model_version_id, again.subject_id
                )
                # Another tenant's subject is the same refusal as an absent one.
                with pytest.raises(InvError, match="lineage subject not found"):
                    lineage_service.record_lineage(
                        session, tenant_id=registry["tenant_b"],
                        model_version_id=mv.model_version_id, edge=edge, now=NOW,
                    )


def test_trace_reports_missing_required_kinds_and_shrinks_as_they_are_recorded(
    app_sessionmaker, registry
):
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry)
                trace = lineage_service.trace_model(
                    session, tenant_id=registry["tenant_a"], model_version_id=mv.model_version_id
                )
                assert set(trace["missing"]) == {
                    "dataset_version", "code_commit", "eval_run", "approval",
                }
                assert trace["fullyTraceable"] is False

                # Record two subjects that actually exist, via their services.
                dsv = lineage_service.register_dataset_version(
                    session, tenant_id=registry["tenant_a"], dataset_id=registry["dataset_id"],
                    version="1", content_sha256=SHA, uri="inv://datasets/corpus@1", now=NOW,
                )
                commit = lineage_service.register_commit(
                    session, tenant_id=registry["tenant_a"],
                    repository="git@x/repo", commit_sha="a" * 40, now=NOW,
                )
                lineage_service.record_lineage(
                    session, tenant_id=registry["tenant_a"], model_version_id=mv.model_version_id,
                    edge=LineageEdge(kind="dataset_version", subject_id=dsv.dataset_version_id), now=NOW,
                )
                lineage_service.record_lineage(
                    session, tenant_id=registry["tenant_a"], model_version_id=mv.model_version_id,
                    edge=LineageEdge(kind="code_commit", subject_id=commit.commit_id), now=NOW,
                )
                trace = lineage_service.trace_model(
                    session, tenant_id=registry["tenant_a"], model_version_id=mv.model_version_id
                )
                assert set(trace["missing"]) == {"eval_run", "approval"}
                assert len(trace["datasets"]) == 1
                assert len(trace["commits"]) == 1
                assert trace["dangling"] == []


def _seed_traceable_subjects(owner_engine, registry, user_id):
    """A run, an eval run and an approval for tenant A, so a model version can be
    made fully traceable. Returns the eval_run_id and approval_id."""
    ids = {
        "workspace_id": new_id("workspace"),
        "workload_id": new_id("workload"),
        "run_id": new_id("run"),
        "suite_id": new_id("eval_suite"),
        "eval_run_id": new_id("eval_run"),
        "approval_id": new_id("approval"),
    }
    t = registry["tenant_a"]
    with owner_engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO workspaces (workspace_id, tenant_id, project_id, name, "
                "created_by_user_id) VALUES (:w, :t, :p, 'ws', :u)"
            ),
            {"w": ids["workspace_id"], "t": t, "p": registry["project_id"], "u": user_id},
        )
        c.execute(
            text(
                "INSERT INTO workloads (workload_id, tenant_id, project_id, objective, spec, "
                "spec_sha256, contract_version, created_by_user_id) "
                "VALUES (:wl, :t, :p, 'obj', '{}'::jsonb, :sh, 'v1', :u)"
            ),
            {"wl": ids["workload_id"], "t": t, "p": registry["project_id"],
             "sh": "a" * 64, "u": user_id},
        )
        c.execute(
            text(
                "INSERT INTO runs (run_id, tenant_id, workload_id, workspace_id, "
                "requested_by_user_id) VALUES (:r, :t, :wl, :w, :u)"
            ),
            {"r": ids["run_id"], "t": t, "wl": ids["workload_id"],
             "w": ids["workspace_id"], "u": user_id},
        )
        c.execute(
            text(
                "INSERT INTO eval_suites (suite_id, tenant_id, project_id, name, version, definition_sha256) "
                "VALUES (:s, :t, :p, 'suite', '1', :sh)"
            ),
            {"s": ids["suite_id"], "t": t, "p": registry["project_id"], "sh": "b" * 64},
        )
        c.execute(
            text(
                "INSERT INTO eval_runs (eval_run_id, tenant_id, suite_id, status, total_cases, "
                "passed_cases, violations, passed_gate, ended_at) "
                "VALUES (:e, :t, :s, 'completed', 10, 10, 0, true, now())"
            ),
            {"e": ids["eval_run_id"], "t": t, "s": ids["suite_id"]},
        )
        c.execute(
            text(
                "INSERT INTO approvals (approval_id, tenant_id, run_id, subject_sha256, decision, "
                "risk_level, decided_by_user_id, decided_at, expires_at) "
                "VALUES (:a, :t, :r, :sh, 'approved', 1, :u, :decided, :expires)"
            ),
            {"a": ids["approval_id"], "t": t, "r": ids["run_id"], "sh": "c" * 64, "u": user_id,
             "decided": NOW - dt.timedelta(minutes=1), "expires": NOW + dt.timedelta(days=1)},
        )
        from model_execution_support import seed_execution
        seed_execution(c, t, registry["project_id"], ids["run_id"])
    return ids


def test_release_succeeds_when_verified_pinned_and_fully_traceable(owner_engine, app_sessionmaker, registry):
    """The positive path: the gate opens, it is not permanently closed."""
    # A user to attribute the run/approval to.
    user_id = new_id("user")
    with owner_engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO users (user_id, tenant_id, external_subject, display_name, "
                "status, created_at, updated_at, version) "
                "VALUES (:u, :t, 'sub', 'U', 'active', now(), now(), 1)"
            ),
            {"u": user_id, "t": registry["tenant_a"]},
        )
    subjects = _seed_traceable_subjects(owner_engine, registry, user_id)
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry, producer=subjects["run_id"])
                dsv = lineage_service.register_dataset_version(
                    session, tenant_id=registry["tenant_a"], dataset_id=registry["dataset_id"],
                    version="1", content_sha256=SHA, uri="inv://datasets/corpus@1", now=NOW,
                )
                commit = lineage_service.register_commit(
                    session, tenant_id=registry["tenant_a"],
                    repository="git@x/repo", commit_sha="a" * 40, now=NOW,
                )
                for kind, sid in (
                    ("dataset_version", dsv.dataset_version_id),
                    ("code_commit", commit.commit_id),
                    ("eval_run", subjects["eval_run_id"]),
                    ("approval", subjects["approval_id"]),
                ):
                    lineage_service.record_lineage(
                        session, tenant_id=registry["tenant_a"],
                        model_version_id=mv.model_version_id,
                        edge=LineageEdge(kind=kind, subject_id=sid), now=NOW,
                    )
                _verify(session, registry, mv)
                lineage_service.pin_retention(
                    session, tenant_id=registry["tenant_a"],
                    model_version_id=mv.model_version_id, until=LATER,
                )
                trace = lineage_service.trace_model(
                    session, tenant_id=registry["tenant_a"], model_version_id=mv.model_version_id
                )
                assert trace["fullyTraceable"] is True
                released = lineage_service.release_model_version(
                    session, tenant_id=registry["tenant_a"],
                    model_version_id=mv.model_version_id, now=NOW,
                )
                assert released.stage == "released"


def _release_with_subjects(session, owner_engine, registry, user_id, subjects):
    """Register, fully trace, verify, pin and release one model version. Returns it."""
    mv = _draft(session, registry, producer=subjects["run_id"])
    dsv = lineage_service.register_dataset_version(
        session, tenant_id=registry["tenant_a"], dataset_id=registry["dataset_id"],
        version="1", content_sha256=SHA, uri="inv://datasets/corpus@1", now=NOW,
    )
    commit = lineage_service.register_commit(
        session, tenant_id=registry["tenant_a"], repository="git@x/repo",
        commit_sha="a" * 40, now=NOW,
    )
    for kind, sid in (
        ("dataset_version", dsv.dataset_version_id),
        ("code_commit", commit.commit_id),
        ("eval_run", subjects["eval_run_id"]),
        ("approval", subjects["approval_id"]),
    ):
        lineage_service.record_lineage(
            session, tenant_id=registry["tenant_a"], model_version_id=mv.model_version_id,
            edge=LineageEdge(kind=kind, subject_id=sid), now=NOW,
        )
    _verify(session, registry, mv)
    lineage_service.pin_retention(
        session, tenant_id=registry["tenant_a"],
        model_version_id=mv.model_version_id, until=LATER,
    )
    lineage_service.release_model_version(
        session, tenant_id=registry["tenant_a"],
        model_version_id=mv.model_version_id, now=NOW,
    )
    return mv


def _deployment_approval(owner_engine, registry, subjects, user_id, *, digest, approval_id):
    """An approval bound to a specific content digest, for deployment tests."""
    with owner_engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO approvals (approval_id, tenant_id, run_id, subject_sha256, decision, "
                "risk_level, decided_by_user_id, decided_at, expires_at) "
                "VALUES (:a, :t, :r, :sh, 'approved', 1, :u, :decided, :expires)"
            ),
            {"a": approval_id, "t": registry["tenant_a"], "r": subjects["run_id"],
             "sh": digest, "u": user_id,
             "decided": NOW - dt.timedelta(minutes=1), "expires": NOW + dt.timedelta(days=1)},
        )


def test_deploying_a_released_version_pins_the_shipped_digest_and_supersedes(
    owner_engine, app_sessionmaker, registry
):
    from saintvision.services.lineage import record_deployment

    user_id = new_id("user")
    with owner_engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO users (user_id, tenant_id, external_subject, display_name, "
                "status, created_at, updated_at, version) "
                "VALUES (:u, :t, 'sub', 'U', 'active', now(), now(), 1)"
            ),
            {"u": user_id, "t": registry["tenant_a"]},
        )
    subjects = _seed_traceable_subjects(owner_engine, registry, user_id)
    match_id, mismatch_id, second_id = (new_id("approval") for _ in range(3))
    _deployment_approval(owner_engine, registry, subjects, user_id, digest=SHA, approval_id=match_id)
    _deployment_approval(owner_engine, registry, subjects, user_id, digest=OTHER_SHA, approval_id=mismatch_id)
    _deployment_approval(owner_engine, registry, subjects, user_id, digest=SHA, approval_id=second_id)

    from deployment_support import deployment_session, seed_decisions
    with deployment_session(owner_engine) as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _release_with_subjects(session, owner_engine, registry, user_id, subjects)

                session.flush()
                conn = session.connection()
                conn.execute(text("RESET ROLE"))
                seed_decisions(conn, registry["tenant_a"], user_id, mv.model_version_id, "pilot",
                               [match_id, second_id, mismatch_id])
                conn.execute(text("UPDATE deployment_approvals SET content_sha256=:sha WHERE approval_id=:a"),
                             dict(sha=OTHER_SHA, a=mismatch_id))
                conn.execute(text("SET LOCAL ROLE inv_app"))
                # An approval for different content cannot ship this version.
                with pytest.raises(InvError, match="deployment approval unavailable"):
                    record_deployment(
                        session, tenant_id=registry["tenant_a"],
                        model_version_id=mv.model_version_id, environment="pilot",
                        approval_id=mismatch_id, deployed_by_user_id=user_id, now=NOW,
                    )
                # An unknown environment is rejected.
                with pytest.raises(InvError, match="unknown environment"):
                    record_deployment(
                        session, tenant_id=registry["tenant_a"],
                        model_version_id=mv.model_version_id, environment="production",
                        approval_id=match_id, deployed_by_user_id=user_id, now=NOW,
                    )
                # The matching approval ships it; the digest comes from the version.
                dep = record_deployment(
                    session, tenant_id=registry["tenant_a"],
                    model_version_id=mv.model_version_id, environment="pilot",
                    approval_id=match_id, deployed_by_user_id=user_id, now=NOW,
                )
                assert dep.status == "active"
                assert dep.deployed_digest == SHA
                # Deploying again to the same environment supersedes the first.
                dep2 = record_deployment(
                    session, tenant_id=registry["tenant_a"],
                    model_version_id=mv.model_version_id, environment="pilot",
                    approval_id=second_id, deployed_by_user_id=user_id, now=NOW,
                )
                assert dep2.status == "active"
                session.refresh(dep)
                assert dep.status == "superseded"


def test_a_draft_version_cannot_be_deployed(owner_engine, app_sessionmaker, registry):
    from saintvision.services.lineage import record_deployment

    user_id = new_id("user")
    with owner_engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO users (user_id, tenant_id, external_subject, display_name, "
                "status, created_at, updated_at, version) "
                "VALUES (:u, :t, 'sub', 'U', 'active', now(), now(), 1)"
            ),
            {"u": user_id, "t": registry["tenant_a"]},
        )
    subjects = _seed_traceable_subjects(owner_engine, registry, user_id)
    approval_id = new_id("approval")
    _deployment_approval(owner_engine, registry, subjects, user_id, digest=SHA, approval_id=approval_id)
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry)  # never released
                with pytest.raises(InvError, match="only a released"):
                    record_deployment(
                        session, tenant_id=registry["tenant_a"],
                        model_version_id=mv.model_version_id, environment="pilot",
                        approval_id=approval_id, deployed_by_user_id=user_id, now=NOW,
                    )


def test_a_version_carries_the_join_key_the_kernel_manifest_is_addressed_by(app_sessionmaker, registry):
    """Finding #2, option A (Claude's side): the registry relates to the kernel
    manifest by (model_id, version), and license/classification stay kernel-owned.

    So the app side carries a stable (model_id, version) and a uri whose version
    segment agrees with it -- the address the kernel's ModelManifestStore.get is
    keyed by. No license column is added here; that value lives in the manifest,
    which deployment admission enforces. This test pins the join key the
    read-through depends on; the kernel-served license itself is exercised where
    the kernel runs, not on this base.
    """
    from saintvision.storage.pathsafe import parse_uri

    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry, version="7")
                assert mv.model_id == registry["model_id"]
                assert mv.version == "7"
                # The uri's version segment is the same join dimension.
                assert parse_uri(mv.uri).version == mv.version


def test_a_non_owner_scoped_to_one_tenant_cannot_see_another_tenants_version(
    owner_engine, app_sessionmaker, registry
):
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_a"]):
                mv = _draft(session, registry)
                version_id = mv.model_version_id
    with app_sessionmaker() as session:
        with session.begin():
            with tenant_scope(session, registry["tenant_b"]):
                found = session.execute(
                    text("SELECT count(*) FROM model_versions WHERE model_version_id = :v"),
                    {"v": version_id},
                ).scalar_one()
                assert found == 0
