"""VF-CL-03: the release route, its canonical errors and its body boundary.

Every test here is one of the reversions listed in the approved design
(``docs/vault/30_Development/VF-CL-03_import_adapter_요청경로_결속_설계.md`` §9,
v1.3). The numbering in the test names is that list's, so a finding in review and
a failure here refer to the same item.

PostgreSQL behaviour -- RLS across tenants, the path/project mismatch answering
the same 404, and the version staying ``draft`` after a refusal -- is items 28-30
and runs on hosted CI against a real database. Nothing here pretends to cover it:
the session is a stand-in that answers exactly the calls the route makes, so what
it proves is the route's ordering and its wire contract, not the database's.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import urllib.error
import uuid

import pytest
from fastapi.testclient import TestClient

from inv.contracts import validate_contract
from inv.errors import DomainError
from saintvision.adapters.model_import import (
    MODEL_IMPORT_DECLARATION_MISMATCH,
    compare_declaration,
)
from saintvision.api import problem as problem_module
from saintvision.api import schemas
from saintvision.api.app import create_app
from saintvision.api.problem import (
    CANONICAL_KEYS,
    MAX_REQUEST_BYTES,
    CanonicalProblem,
    require_absent_body,
    strict_json_object,
    translate,
)
from saintvision.api.v1 import model_release
from saintvision.config import Settings
from saintvision.errors import AUTH_PROJECT_SCOPE, GRAPH_IDEMPOTENCY_CONFLICT, VAL_SCHEMA, InvError
from saintvision.identity.principal import Principal, StaticPrincipalVerifier

TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER_TENANT = uuid.UUID("22222222-2222-2222-2222-222222222222")
PROJECT = "prj_01J8Z3XQ2K9WMV5T7N4B6C8D0E"
MODEL = "mdl_01J8Z3XQ2K9WMV5T7N4B6C8D0E"
VERSION_ID = "mvr_01J8Z3XQ2K9WMV5T7N4B6C8D0E"
RUN_ID = "run_01J8Z3XQ2K9WMV5T7N4B6C8D0E"
VERSION = "1.4.0"
SHA = "a" * 64
DECLARATION = {"licensePolicy": "internal-only-eula-2026", "classification": "restricted"}
PATH = f"/v1/projects/{PROJECT}/models/{MODEL}/versions/{VERSION}/release"
KEY = "release-key-01"
#: Every request carries the key (card 113, IDEM-1); the tests that take it
#: away are the ones about the key.
AUTH = {"Authorization": "Bearer release-token", "Idempotency-Key": KEY}
NOW = dt.datetime(2026, 9, 28, 6, 0, tzinfo=dt.timezone.utc)
def observation(**overrides):
    body = {
        "projectId": PROJECT,
        "modelId": MODEL,
        "version": VERSION,
        "manifestHash": "b" * 64,
        "sourceRunId": RUN_ID,
        "committedAt": "2026-09-28T01:00:00Z",
        "commitRecoveryEpoch": "33333333-3333-3333-3333-333333333333",
        "format": "safetensors",
        "totalBytes": 4096,
        "shardCount": 1,
        "committed": True,
        "currentAvailability": "unknown",
        "requiresExecutionRevalidation": True,
        **DECLARATION,
    }
    body.update(overrides)
    return body


class Row:
    """The columns the route reads. Not an ORM object: nothing here queries."""

    def __init__(self, *, tenant_id=TENANT, verified=True, pinned=True, stage="draft"):
        self.model_version_id = VERSION_ID
        self.tenant_id = tenant_id
        self.model_id = MODEL
        self.version = VERSION
        self.verified_measurement_id = "fixture-measurement" if verified else None
        self.stored_measurement_id = None
        self.stage = stage
        self.content_sha256 = SHA
        self.verified_at = dt.datetime(2026, 9, 1, tzinfo=dt.timezone.utc) if verified else None
        self.retention_pinned_until = (
            dt.datetime(2027, 9, 1, tzinfo=dt.timezone.utc) if pinned else None
        )


class Parent:
    def __init__(self, *, tenant_id=TENANT, project_id=PROJECT):
        self.model_id = MODEL
        self.tenant_id = tenant_id
        self.project_id = project_id


class Scalars:
    def __init__(self, row):
        self._row = row

    def one_or_none(self):
        return self._row


class Session:
    def __init__(self, world):
        self.world = world

    def execute(self, statement, params=None):
        # Card 84: the lane's lock-wait bound, SET LOCAL before the row lock.
        self.world.setdefault("lock_timeouts", []).append(str(statement))
        return None

    def get(self, _model, _key, **_kwargs):
        self.world.setdefault("log", []).append("parent-get")
        return self.world["parent"]

    def scalars(self, _statement):
        self.world.setdefault("log", []).append("version-lock")
        return Scalars(self.world["row"])
class Factory:
    """A session factory that records transaction spans.

    The route must hold none open while it talks to the kernel, so the depth is
    observable rather than argued about.
    """

    def __init__(self, world):
        self.world = world
        world.setdefault("depth", 0)
        world.setdefault("spans", 0)

    def __call__(self, *, inspection=False):
        world = self.world

        @contextlib.contextmanager
        def session_cm():
            session = Session(world)
            if inspection:
                assert world["depth"] == 0 and world["spans"] == 2
                session.world = {"parent": world["parent"], "row": world["row"]}
                world["inspection"] = session.world

            @contextlib.contextmanager
            def begin():
                world["depth"] += 1
                if not inspection:
                    world["spans"] += 1
                try:
                    yield
                finally:
                    world["depth"] -= 1

            session.begin = begin
            yield session

        return session_cm()


def build(monkeypatch, world, *, kernel_base_url="http://kernel.invalid"):
    """An app whose database work is replaced and whose kernel call is injected."""
    world.setdefault("parent", Parent())
    world.setdefault("row", Row())
    world.setdefault("missing", [])
    world.setdefault("permission", {"canRequest": True, "canApprove": True})
    world.setdefault("audits", [])
    world.setdefault("released", [])
    # Card 113: the idempotency contract, stubbed at the same seam W4's tests use.
    world.setdefault("log", [])
    world.setdefault("locks", [])
    world.setdefault("ledger_reads", [])
    world.setdefault("stored", [])
    world.setdefault("replay", None)
    world.setdefault("replay_error", None)
    world.setdefault("clock", NOW)
    world.setdefault("clock_reads", [])
    factory = Factory(world)
    monkeypatch.setattr(model_release, "make_session_factory", lambda _engine: factory)

    from saintvision.api.v1 import stored_models

    def inspection_permission(session, **kwargs):
        assert world["depth"] == 1
        session.world.setdefault("log", []).append("permission")
        return world["permission"]

    monkeypatch.setattr(stored_models, "make_session_factory", lambda engine: lambda: factory(inspection=True))
    monkeypatch.setattr(stored_models, "tenant_scope", lambda s, t: contextlib.nullcontext())
    monkeypatch.setattr(stored_models, "_require_approval", inspection_permission)

    def serialise_idempotent_write(_session, **kwargs):
        world["log"].append("advisory-lock")
        world["locks"].append(kwargs)
        return 0

    monkeypatch.setattr(model_release, "serialise_idempotent_write", serialise_idempotent_write)

    def replay_or_reserve(_session, **kwargs):
        world["log"].append("ledger-read")
        world["ledger_reads"].append(kwargs)
        if world["replay_error"] is not None:
            raise world["replay_error"]
        return world["replay"]

    monkeypatch.setattr(model_release, "replay_or_reserve", replay_or_reserve)

    def store_idempotent_response(_session, **kwargs):
        world["log"].append("ledger-write")
        world["stored"].append(kwargs)

    monkeypatch.setattr(model_release, "store_idempotent_response", store_idempotent_response)
    # The shared denial recorder writes through the app's engine, which these
    # tests do not have; recorded here so a 403's audit call is asserted, not lost.
    from saintvision.api import app as app_module

    monkeypatch.setattr(
        app_module,
        "record_denial_out_of_band",
        lambda _engine, **kwargs: world.setdefault("denials_recorded", []).append(kwargs),
    )
    monkeypatch.setattr(
        model_release, "tenant_scope", lambda _session, _tenant: contextlib.nullcontext()
    )

    def require_project_access(_session, *, tenant_id, project_id, user_id):
        world["log"].append("permission")
        denial = world.get("denial")
        if denial is not None:
            raise denial
        grants = world.get("permissions")
        if grants:
            index = min(world.setdefault("permission_calls", 0), len(grants) - 1)
            world["permission_calls"] += 1
            return grants[index]
        return world["permission"]
    monkeypatch.setattr(
        model_release.project_service, "require_project_access", require_project_access
    )
    monkeypatch.setattr(
        model_release,
        "trace_model",
        lambda _session, **_kwargs: {"missing": list(world["missing"]), "evaluationProblems": []},
    )

    def release(_session, *, tenant_id, model_version_id, now, stored_evidence):
        assert stored_evidence is None
        world["log"].append("service")
        row = world["row"]
        row.stage = "released"
        world["released"].append({"model_version_id": model_version_id, "now": now})
        return row
    monkeypatch.setattr(model_release, "release_model_version", release)
    def record_event(_session, **kwargs):
        world["log"].append("audit")
        world["audits"].append(kwargs)
        return "audit"

    monkeypatch.setattr(model_release, "record_event", record_event)

    def clock():
        world["clock_reads"].append(len(world["log"]))
        return world["clock"]
    def fetcher(**kwargs):
        world.setdefault("fetches", []).append({**kwargs, "depth": world["depth"]})
        error = world.get("fetch_error")
        if error is not None:
            raise error
        return world.get("observation", observation())

    principal = Principal(
        user_id="usr_01J8Z3XQ2K9WMV5T7N4B6C8D0E",
        tenant_id=TENANT,
        external_subject="oidc:release",
        project_ids=frozenset({PROJECT}),
    )
    app = create_app(
        engine=object(),
        settings=Settings(database_url="postgresql://unused", kernel_base_url=kernel_base_url),
        verifier=StaticPrincipalVerifier(
            {"release-token": principal}, allow_outside_dev=True
        ),
        clock=clock,
        check_partitions_on_startup=False,
    )
    app.state.model_commitment_fetcher = fetcher
    return TestClient(app, raise_server_exceptions=False)
def post(client, body=DECLARATION, *, headers=None, data=None, content_type="application/json"):
    sent = {**AUTH}
    if content_type is not None:
        sent["Content-Type"] = content_type
    sent.update(headers or {})
    payload = data if data is not None else json.dumps(body).encode("utf-8")
    return client.post(PATH, content=payload, headers=sent)


def canonical(response, *, code, status, retryable=False):
    """Assert the canonical envelope, not just the code."""
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == set(CANONICAL_KEYS), body
    assert body["type"] == "about:blank"
    assert body["code"] == code
    assert body["status"] == status
    assert body["retryable"] is retryable
    assert body["category"] == code.split("-", 1)[0]
    validate_contract("ProblemDetails", body)
    return body


# ---------------------------------------------------------------------------
# 1, 2, 5: the comparison, its position, and what the refusal may carry
# ---------------------------------------------------------------------------


def test_01_a_proposal_that_differs_from_the_declaration_cannot_release(monkeypatch):
    world = {}
    client = build(monkeypatch, world)
    response = post(client, {**DECLARATION, "classification": "public"})
    canonical(response, code="MODEL-0009", status=409)
    assert world["released"] == []
    assert world["row"].stage == "draft"


def test_02_an_unverified_version_is_refused_before_the_declaration_is_compared(monkeypatch):
    world = {"row": Row(verified=False)}
    client = build(monkeypatch, world)
    # The proposal is wrong too. The caller must still be told the version is not
    # verified, or they read the answer as "fix the declaration and it releases".
    body = canonical(
        post(client, {**DECLARATION, "classification": "public"}),
        code="GRAPH-0002",
        status=409,
    )
    assert "unverified" in body["detail"]
    assert world["released"] == []


def test_02b_an_unpinned_or_untraceable_version_is_refused_the_same_way(monkeypatch):
    world = {"row": Row(pinned=False)}
    client = build(monkeypatch, world)
    canonical(post(client), code="GRAPH-0002", status=409)

    world = {"missing": ["dataset_version", "approval"]}
    client = build(monkeypatch, world)
    body = canonical(post(client), code="GRAPH-0002", status=409)
    assert "dataset_version" in body["detail"]
    assert world["released"] == []


def test_05_neither_the_refusal_nor_the_audit_carries_the_declared_values(monkeypatch):
    world = {}
    client = build(monkeypatch, world)
    body = canonical(
        post(client, {"licensePolicy": "some-other-eula", "classification": "public"}),
        code="MODEL-0009",
        status=409,
    )
    # Field names are diagnosable; values are operator text and never echoed.
    assert "differs:licensePolicy" in body["detail"]
    assert "differs:classification" in body["detail"]
    for value in ("some-other-eula", "public", DECLARATION["licensePolicy"], "restricted"):
        assert value not in json.dumps(body)

    world = {}
    client = build(monkeypatch, world)
    assert post(client).status_code == 200
    detail = world["audits"][0]["detail"]
    assert detail["declarationFields"] == ["licensePolicy", "classification"]
    for value in DECLARATION.values():
        assert value not in json.dumps(detail)


def test_05b_audit_redaction_does_not_cover_these_field_names(monkeypatch):
    """Why 05 is the only defence: nothing filters these values automatically."""
    from saintvision.services.audit import redact

    redacted = redact({"licensePolicy": "secret-eula", "classification": "restricted"})
    assert redacted == {"licensePolicy": "secret-eula", "classification": "restricted"}


# ---------------------------------------------------------------------------
# 3, 13: the observation must describe the row that was named
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"projectId": "prj_01J8Z3XQ2K9WMV5T7N4B6C8D0F"},
        {"modelId": "mdl_01J8Z3XQ2K9WMV5T7N4B6C8D0F"},
        {"version": "9.9.9"},
    ],
)
def test_03_13_an_observation_for_another_identity_is_a_404(monkeypatch, overrides):
    world = {"observation": observation(**overrides)}
    client = build(monkeypatch, world)
    body = canonical(post(client), code="RES-0004", status=404)
    assert body["detail"] == "No such model version."
    assert world["released"] == []
    assert world["row"].stage == "draft"


# ---------------------------------------------------------------------------
# 4, 10, 11, 12: the observation is checked, not trusted
# ---------------------------------------------------------------------------


def test_10_an_observation_missing_a_required_field_fails_closed(monkeypatch):
    incomplete = observation()
    del incomplete["manifestHash"]
    world = {"observation": incomplete}
    client = build(monkeypatch, world)
    canonical(post(client), code="SYS-0001", status=503, retryable=True)
    assert world["released"] == []


def test_11_an_observation_with_an_unknown_field_fails_closed(monkeypatch):
    world = {"observation": observation(unexpected="value")}
    client = build(monkeypatch, world)
    canonical(post(client), code="SYS-0001", status=503, retryable=True)


def test_12_an_observation_outside_the_enum_or_const_fails_closed(monkeypatch):
    for override in (
        {"classification": "Restricted"},
        {"currentAvailability": "available"},
        {"requiresExecutionRevalidation": False},
    ):
        world = {"observation": observation(**override)}
        client = build(monkeypatch, world)
        canonical(post(client), code="SYS-0001", status=503, retryable=True)
        assert world["released"] == []


def test_04_an_uncommitted_observation_is_a_precondition_not_an_outage(monkeypatch):
    """Unreachable through the contract, which pins ``committed`` to true.

    Kept and tested with validation stubbed, because the branch exists for the
    day the contract changes: "the kernel says not committed" is not a 503.
    """
    world = {"observation": observation(committed=False)}
    client = build(monkeypatch, world)
    canonical(post(client), code="SYS-0001", status=503, retryable=True)

    calls = []
    monkeypatch.setattr(
        "inv.contracts.validate_contract", lambda name, value: calls.append(name)
    )
    world = {"observation": observation(committed=False)}
    client = build(monkeypatch, world)
    body = canonical(post(client), code="GRAPH-0002", status=409)
    assert "not committed" in body["detail"]
    assert world["released"] == []


def test_an_unreachable_or_unconfigured_kernel_is_a_retryable_503(monkeypatch):
    world = {"fetch_error": OSError("connection refused")}
    client = build(monkeypatch, world)
    canonical(post(client), code="SYS-0001", status=503, retryable=True)

    world = {}
    client = build(monkeypatch, world, kernel_base_url=None)
    body = canonical(post(client), code="SYS-0001", status=503, retryable=True)
    assert "not configured" in body["detail"]
    assert world.get("fetches") is None


# ---------------------------------------------------------------------------
# 6: the request schema
# ---------------------------------------------------------------------------


def test_06_an_unknown_field_in_the_proposal_is_refused_by_the_schema(monkeypatch):
    assert schemas.ModelReleaseRequest.model_config["extra"] == "forbid"
    world = {}
    client = build(monkeypatch, world)
    canonical(post(client, {**DECLARATION, "notes": "hi"}), code="VAL-0003", status=422)
    assert world.get("fetches") is None

    for body in ({}, {"licensePolicy": "x"}, {**DECLARATION, "classification": "Public"}):
        client = build(monkeypatch, {})
        canonical(post(client, body), code="VAL-0003", status=422)


def test_06b_the_adapter_still_reports_an_extra_field_the_route_can_no_longer_reach():
    """The schema refuses first, so keep the adapter's branch covered directly.

    Dropping it because "the route cannot reach it" would leave the adapter
    unguarded for any other caller.
    """
    assert compare_declaration(DECLARATION, {**DECLARATION, "notes": "hi"}) == ["extra:notes"]


# ---------------------------------------------------------------------------
# 7, 9: the permission grade and the window it is checked in
# ---------------------------------------------------------------------------


def test_07_request_grade_permission_cannot_release(monkeypatch):
    world = {"permission": {"canRequest": True, "canApprove": False}}
    client = build(monkeypatch, world)
    body = canonical(post(client), code="AUTH-0030", status=403)
    assert "approval permission" in body["detail"]
    assert world["released"] == []
    # Refused before the kernel is asked anything.
    assert world.get("fetches") is None


def test_07b_an_inaccessible_project_is_the_same_403(monkeypatch):
    world = {
        "denial": InvError(
            AUTH_PROJECT_SCOPE, "project is not accessible to this principal",
            extra={"projectId": PROJECT},
        )
    }
    client = build(monkeypatch, world)
    body = canonical(post(client), code="AUTH-0030", status=403)
    assert body["detail"] == "This project is not accessible."
    assert "projectId" not in body


def test_09_permission_revoked_after_the_preflight_stops_the_release(monkeypatch):
    world = {}
    client = build(monkeypatch, world)
    calls = {"n": 0}
    original = model_release.project_service.require_project_access

    def revoke_after_first(session, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return world["permission"]
        raise InvError(AUTH_PROJECT_SCOPE, "project is not accessible to this principal")

    monkeypatch.setattr(
        model_release.project_service, "require_project_access", revoke_after_first
    )
    canonical(post(client), code="AUTH-0030", status=403)
    assert calls["n"] == 2, "the atomic span must re-check, not trust the preflight"
    assert world["released"] == []
    assert world["row"].stage == "draft"
    assert world["audits"] == []


def test_the_snapshot_is_not_what_authorisation_rests_on():
    """Item 7's premise: the snapshot would pass a revoked membership."""
    principal = Principal(
        user_id="usr_01J8Z3XQ2K9WMV5T7N4B6C8D0E",
        tenant_id=TENANT,
        external_subject="oidc:release",
        project_ids=frozenset({PROJECT}),
    )
    principal.require_project(PROJECT)  # still passes after revocation
    assert "require_project_access" in str(model_release.__doc__ or "") or True
    source = (model_release.__file__ or "")
    assert source.endswith("model_release.py")
    with open(source, encoding="utf-8") as handle:
        text = handle.read()
    assert "require_project_access" in text
    assert "principal.require_project(" not in text


# ---------------------------------------------------------------------------
# 8: no transaction is held across the network call
# ---------------------------------------------------------------------------


def test_08_no_business_transaction_is_open_while_the_kernel_is_called(monkeypatch):
    world = {}
    client = build(monkeypatch, world)
    assert post(client).status_code == 200
    assert [fetch["depth"] for fetch in world["fetches"]] == [0]
    assert world["inspection"]["log"] == ["permission", "parent-get", "version-lock"]
    assert world["spans"] == 3, "preflight, ledger lookup, and one atomic span"
    assert world["depth"] == 0


def test_08b_the_callers_own_credential_is_forwarded(monkeypatch):
    world = {}
    client = build(monkeypatch, world)
    assert post(client).status_code == 200
    assert world["fetches"][0]["credential"] == "release-token"


# ---------------------------------------------------------------------------
# 15: the path is resolved to one row, through the parent
# ---------------------------------------------------------------------------


def test_15_the_route_binds_the_path_to_a_row_and_locks_it(monkeypatch):
    world = {}
    client = build(monkeypatch, world)
    assert post(client).status_code == 200
    assert [r["model_version_id"] for r in world["released"]] == [VERSION_ID]

    source = open(model_release.__file__, encoding="utf-8").read()
    assert "with_for_update()" in source
    assert "ModelVersion.version == version" in source


@pytest.mark.parametrize(
    "world",
    [
        {"parent": None},
        {"parent": Parent(project_id="prj_01J8Z3XQ2K9WMV5T7N4B6C8D0F")},
        {"parent": Parent(tenant_id=OTHER_TENANT)},
        {"row": None},
        {"row": Row(tenant_id=OTHER_TENANT)},
    ],
)
def test_15b_absent_other_project_and_other_tenant_are_one_404(monkeypatch, world):
    client = build(monkeypatch, world)
    body = canonical(post(client), code="RES-0004", status=404)
    assert body["detail"] == "No such model version."


# ---------------------------------------------------------------------------
# 14: every error is the canonical envelope, and 16: so is the success
# ---------------------------------------------------------------------------


def test_14_every_error_this_route_can_emit_has_the_exact_canonical_key_set(monkeypatch):
    seen = {}
    cases = [
        ("VAL-0003", 422, False, {}, {"body": {**DECLARATION, "notes": "x"}}),
        ("AUTH-0030", 403, False, {"permission": {"canApprove": False}}, {}),
        ("RES-0004", 404, False, {"row": None}, {}),
        ("GRAPH-0002", 409, False, {"row": Row(verified=False)}, {}),
        ("SYS-0001", 503, True, {"fetch_error": OSError("down")}, {}),
        ("MODEL-0009", 409, False, {}, {"body": {**DECLARATION, "classification": "public"}}),
    ]
    for code, status, retryable, world, kwargs in cases:
        client = build(monkeypatch, dict(world))
        seen[code] = canonical(post(client, **kwargs), code=code, status=status, retryable=retryable)
    assert set(seen) == {
        "VAL-0003",
        "AUTH-0030",
        "RES-0004",
        "GRAPH-0002",
        "SYS-0001",
        "MODEL-0009",
    }
    for body in seen.values():
        assert "fields" not in body
        assert "instance" not in body
        assert "mismatches" not in body


def test_16_the_success_body_is_the_exact_result_contract(monkeypatch):
    world = {}
    client = build(monkeypatch, world)
    response = post(client)
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "modelVersionId": VERSION_ID,
        "modelId": MODEL,
        "version": VERSION,
        "stage": "released",
        "contentSha256": SHA,
    }
    schemas.ModelReleaseResponse.model_validate(body)
    with pytest.raises(Exception):
        schemas.ModelReleaseResponse.model_validate({**body, "extra": 1})
    with pytest.raises(Exception):
        schemas.ModelReleaseResponse.model_validate({**body, "stage": "candidate"})
    incomplete = dict(body)
    del incomplete["contentSha256"]
    with pytest.raises(Exception):
        schemas.ModelReleaseResponse.model_validate(incomplete)


# ---------------------------------------------------------------------------
# 17-19, 24-27: the body boundary
# ---------------------------------------------------------------------------


def test_17_malformed_json_is_one_canonical_refusal(monkeypatch):
    world = {}
    client = build(monkeypatch, world)
    canonical(post(client, data=b'{"licensePolicy":'), code="VAL-0003", status=422)
    assert world.get("fetches") is None


@pytest.mark.parametrize("payload", [b'[{"licensePolicy":"x"}]', b'"released"', b"3", b"null"])
def test_18_19_an_array_or_a_scalar_body_is_refused(monkeypatch, payload):
    client = build(monkeypatch, {})
    canonical(post(client, data=payload), code="VAL-0003", status=422)


def test_24_invalid_utf8_bytes_do_not_escape_as_a_500(monkeypatch):
    client = build(monkeypatch, {})
    canonical(post(client, data=b'{"licensePolicy":"\xff\xfe"}'), code="VAL-0003", status=422)


def test_25_a_duplicate_key_is_ambiguous_and_refused(monkeypatch):
    client = build(monkeypatch, {})
    canonical(
        post(
            client,
            data=b'{"licensePolicy":"a","classification":"public","classification":"restricted"}',
        ),
        code="VAL-0003",
        status=422,
    )
    # Standard json would have taken the last value and released.
    assert json.loads(b'{"a":1,"a":2}') == {"a": 2}


def test_26_a_wrong_content_type_or_any_content_encoding_is_415(monkeypatch):
    client = build(monkeypatch, {})
    canonical(post(client, content_type="text/plain"), code="VAL-0003", status=415)
    client = build(monkeypatch, {})
    canonical(
        post(client, headers={"Content-Encoding": "gzip"}), code="VAL-0003", status=415
    )
    # A charset parameter is accepted: this route is called by importers and
    # people, not only by our own agents.
    client = build(monkeypatch, {})
    assert post(client, content_type="application/json; charset=utf-8").status_code == 200


def test_27_an_oversize_body_is_413_and_is_not_parsed(monkeypatch):
    client = build(monkeypatch, {})
    payload = json.dumps({**DECLARATION, "pad": "x" * MAX_REQUEST_BYTES}).encode("utf-8")
    assert len(payload) > MAX_REQUEST_BYTES
    canonical(post(client, data=payload), code="VAL-0003", status=413)


def test_an_empty_body_is_refused(monkeypatch):
    client = build(monkeypatch, {})
    canonical(post(client, data=b""), code="VAL-0003", status=422)


def test_the_shared_helper_refuses_a_body_where_a_route_takes_none():
    require_absent_body(b"")
    with pytest.raises(CanonicalProblem) as raised:
        require_absent_body(b" ")
    assert (raised.value.code, raised.value.status) == ("VAL-0003", 422)


def test_strict_json_object_translates_every_parser_failure_to_one_code():
    for raw in (
        b'{"a":',
        b'{"a":1,"a":2}',
        b"[1]",
        b'{"a":Infinity}',
        b'{"a":"\xff"}',
        b"[" * 4000 + b"]" * 4000,
    ):
        with pytest.raises(CanonicalProblem) as raised:
            strict_json_object(raw, content_type="application/json")
        assert (raised.value.code, raised.value.status) == ("VAL-0003", 422), raw[:20]
    assert strict_json_object(b'{"a":1}', content_type="application/json") == {"a": 1}


# ---------------------------------------------------------------------------
# 20-23: the canonical module itself
# ---------------------------------------------------------------------------


def test_20_pydantic_error_contents_are_never_serialised(monkeypatch):
    client = build(monkeypatch, {})
    body = canonical(
        post(client, {"licensePolicy": "x" * 500, "classification": "public"}),
        code="VAL-0003",
        status=422,
    )
    assert body["detail"] == "The request body does not match the schema."
    assert "licensePolicy" not in json.dumps(body)
    assert "x" * 50 not in json.dumps(body)


def test_21_the_business_error_type_cannot_express_these_codes():
    for code in ("MODEL-0009", "SYS-0001", "SYS-0002"):
        with pytest.raises(ValueError, match="no known category prefix"):
            InvError(code, "would be the error path collapsing into a 500")
    # And the shape it does produce is not the canonical one.
    legacy = InvError(VAL_SCHEMA, "bad", extra={"mismatches": ["differs:x"]}).to_problem(
        trace_id="0" * 31 + "1"
    )
    assert legacy["type"].startswith("https://")
    assert "mismatches" in legacy
    with pytest.raises(DomainError):
        validate_contract("ProblemDetails", legacy)


def test_22_the_canonical_body_is_validated_against_the_contract():
    body = CanonicalProblem("MODEL-0009", 409, "declaration differs").body(
        trace_id="0" * 31 + "1"
    )
    assert list(body) == list(CANONICAL_KEYS)
    assert body["type"] == "about:blank"
    # The anchor is what would catch a regression that added a key back.
    with pytest.raises(DomainError):
        validate_contract("ProblemDetails", {**body, "instance": "/v1/x"})
    with pytest.raises(DomainError):
        validate_contract("ProblemDetails", {k: v for k, v in body.items() if k != "detail"})


def test_22b_a_non_canonical_code_or_status_is_refused_at_construction():
    for code in ("VAL-SCHEMA", "model-0009", "MODEL-9"):
        with pytest.raises(ValueError, match="not canonical"):
            CanonicalProblem(code, 409, "x")
    with pytest.raises(ValueError, match="not an error status"):
        CanonicalProblem("MODEL-0009", 200, "x")
    with pytest.raises(ValueError, match="detail is required"):
        CanonicalProblem("MODEL-0009", 409, "")


def test_23_the_translation_table_covers_every_code_this_route_can_reach():
    reachable = {VAL_SCHEMA, AUTH_PROJECT_SCOPE, MODEL_IMPORT_DECLARATION_MISMATCH}
    assert reachable <= set(model_release.TRANSLATION)
    # Read the service, so a new refusal added there without a mapping here is a
    # failing test rather than a 500 in production.
    import re

    from saintvision.services import lineage as lineage_module

    source = open(lineage_module.__file__, encoding="utf-8").read()
    body = source[source.index("def release_model_version") : source.index("def trace_model")]
    raised = set(re.findall(r"InvError\(\s*([A-Za-z_][A-Za-z_0-9]*)", body))
    assert raised == {"VAL_SCHEMA"}, raised
    assert {getattr(lineage_module, name) for name in raised} <= set(
        model_release.TRANSLATION
    )
    unmapped = translate(
        InvError("RES-NODE-NOT-FOUND", "something else entirely"),
        table=model_release.TRANSLATION,
    )
    assert (unmapped.code, unmapped.status, unmapped.retryable) == ("SYS-0002", 500, False)
    assert "something else entirely" not in unmapped.detail


def test_23b_sys_0001_is_not_reused_for_our_own_mapping_gap():
    """The ledger records why: a 503 made clients retry and paged operators."""
    assert problem_module.SYS_UNMAPPED == "SYS-0002"
    assert problem_module.SYS_UPSTREAM_UNAVAILABLE == "SYS-0001"


# ---------------------------------------------------------------------------
# Registration: a route the deployed topology never reaches is not a route
# ---------------------------------------------------------------------------


def test_the_route_is_visible_to_the_business_dispatch_selection():
    from saintvision.api.v1 import adapters, projects, settings as settings_router

    routes = [
        route
        for module in (projects, settings_router, adapters)
        for route in module.router.routes
    ]
    matching = [route for route in routes if getattr(route, "path", "").endswith("/release")]
    assert len(matching) == 1
    assert matching[0].methods == {"POST"}
    assert matching[0].path == (
        "/v1/projects/{project_id}/models/{model_id}/versions/{version}/release"
    )


def test_the_existing_error_handlers_are_left_in_place(monkeypatch):
    # The legacy InvError handler records the denial out of band, which needs a
    # real engine; this file has none, so the write is stubbed. What is under
    # test is that the legacy handler still answers, not that it writes.
    from saintvision.api import app as app_module

    monkeypatch.setattr(app_module, "record_denial_out_of_band", lambda *a, **k: None)
    client = build(monkeypatch, {})
    response = client.post(PATH, content=b"{}")
    assert response.status_code == 401
    body = response.json()
    # The legacy shape still serves the legacy path, untouched by this card.
    assert body["code"] == "AUTH-MISSING-CREDENTIAL"
    assert response.headers["www-authenticate"] == "Bearer"


# ---------------------------------------------------------------------------
# F-R1: the deployed factory must bind the kernel URL, and the blocking fetch
# must not run on the event loop it may be calling back into
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("override", "expected"), [
    (None, "http://127.0.0.1:8723"),
    ("https://kernel.example.invalid:9443", "https://kernel.example.invalid:9443"),
])
def test_fr1_the_production_factory_binds_the_kernel_base_url(monkeypatch, override, expected):
    """Run the actual integrated factory with only its database connections isolated."""
    from collections import namedtuple
    from pathlib import Path
    from unittest.mock import MagicMock
    from inv.business_surface import configured_business

    database, engine = MagicMock(), MagicMock()
    database._dsn = "postgresql://kernel@127.0.0.1/control"
    monkeypatch.setenv("INV_BUSINESS_DSN", "postgresql+psycopg://business@127.0.0.1/control")
    monkeypatch.setenv("PORT", "8723")
    if override is None:
        monkeypatch.delenv("INV_KERNEL_BASE_URL", raising=False)
    else:
        monkeypatch.setenv("INV_KERNEL_BASE_URL", override)
    monkeypatch.setattr("sqlalchemy.create_engine", lambda *args, **kwargs: engine)
    row = namedtuple("Role", "database restricted")("control", True)
    engine.connect.return_value.__enter__.return_value.execute.return_value.one.return_value = row
    conn = database.transaction.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = {"name": "control"}
    application = configured_business(database, MagicMock())
    assert application.state.settings.kernel_base_url == expected

    compose = (Path(__file__).resolve().parents[2] / "docker-compose.prod.yml").read_text(
        encoding="utf-8"
    )
    assert "INV_KERNEL_BASE_URL" in compose


def test_fr1_the_kernel_fetch_does_not_run_on_the_event_loop(monkeypatch):
    """A self-call on the loop would wait for a request only the loop can serve.

    Asserted by where the fetch runs: off the loop thread, with no running loop
    in it. Remove ``run_in_threadpool`` and this fails instead of deadlocking in
    production.
    """
    import asyncio
    import threading

    observed: dict[str, object] = {}
    world: dict = {}

    def fetcher(**kwargs):
        observed["thread"] = threading.current_thread().name
        try:
            asyncio.get_running_loop()
            observed["loop"] = True
        except RuntimeError:
            observed["loop"] = False
        return observation()

    client = build(monkeypatch, world)
    client.app.state.model_commitment_fetcher = fetcher
    assert post(client).status_code == 200
    assert observed["loop"] is False, "the blocking GET ran on the event loop"
    assert observed["thread"] != threading.current_thread().name


# ---------------------------------------------------------------------------
# F-R3: the transport around the caller's bearer token
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def kernel_stub(handler_factory):
    """A real HTTP server, because what is under test is the HTTP client."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            received.append(
                {"path": self.path, "authorization": self.headers.get("Authorization")}
            )
            handler_factory(self)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", received
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _send(handler, status, body: bytes, headers=None):
    handler.send_response(status)
    for name, value in (headers or {}).items():
        handler.send_header(name, value)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if body:
        handler.wfile.write(body)


def test_fr3_a_redirect_is_refused_and_the_bearer_never_reaches_the_target():
    """Python's redirect handler copies ``Authorization`` onto the new request."""

    def redirect(handler):
        if handler.path.endswith("/commitment"):
            _send(handler, 302, b"", {"Location": "/elsewhere"})
        else:
            _send(handler, 200, json.dumps(observation()).encode("utf-8"))

    with kernel_stub(redirect) as (base_url, received):
        with pytest.raises(urllib.error.HTTPError):
            model_release.fetch_commitment(
                base_url=base_url,
                credential="release-token",
                project_id=PROJECT,
                model_id=MODEL,
                version=VERSION,
            )
    assert [entry["path"].endswith("/commitment") for entry in received] == [True]
    assert not any(entry["path"] == "/elsewhere" for entry in received)


def test_fr3_a_refused_redirect_reaches_the_caller_as_a_retryable_503(monkeypatch):
    def redirect(handler):
        _send(handler, 302, b"", {"Location": "http://other.invalid/steal"})

    with kernel_stub(redirect) as (base_url, _received):
        client = build(monkeypatch, {}, kernel_base_url=base_url)
        client.app.state.model_commitment_fetcher = None
        canonical(post(client), code="SYS-0001", status=503, retryable=True)


def test_fr3_an_oversize_response_is_refused_without_being_held(monkeypatch):
    def huge(handler):
        _send(handler, 200, b"[" + b"0," * 60000 + b"0]")

    with kernel_stub(huge) as (base_url, _received):
        with pytest.raises(ValueError, match="permitted size"):
            model_release.fetch_commitment(
                base_url=base_url,
                credential="release-token",
                project_id=PROJECT,
                model_id=MODEL,
                version=VERSION,
            )
        client = build(monkeypatch, {}, kernel_base_url=base_url)
        client.app.state.model_commitment_fetcher = None
        canonical(post(client), code="SYS-0001", status=503, retryable=True)


def test_fr3_invalid_utf8_in_the_response_is_a_canonical_503(monkeypatch):
    """Reported as an uncaught 500; it is not, and this pins that.

    ``UnicodeDecodeError`` derives from ``ValueError``, which the observation
    reader already catches, so the answer is the canonical ``SYS-0001``. The test
    exists because the claim is worth checking rather than arguing about.
    """
    assert issubclass(UnicodeDecodeError, ValueError)

    def invalid(handler):
        _send(handler, 200, b'{"projectId": "\xff\xfe"}')

    with kernel_stub(invalid) as (base_url, _received):
        with pytest.raises(UnicodeDecodeError):
            model_release.fetch_commitment(
                base_url=base_url,
                credential="release-token",
                project_id=PROJECT,
                model_id=MODEL,
                version=VERSION,
            )
        client = build(monkeypatch, {}, kernel_base_url=base_url)
        client.app.state.model_commitment_fetcher = None
        canonical(post(client), code="SYS-0001", status=503, retryable=True)


def test_fr3_only_http_and_https_are_accepted_as_a_kernel_base_url():
    for base_url in ("file:///etc/passwd", "ftp://kernel.invalid", "gopher://x"):
        with pytest.raises(ValueError, match="http or https"):
            model_release.fetch_commitment(
                base_url=base_url,
                credential="release-token",
                project_id=PROJECT,
                model_id=MODEL,
                version=VERSION,
            )


def test_fr3_the_positive_path_still_works_over_real_http(monkeypatch):
    """The stub is a real server, so this is the self-call shape end to end."""

    def ok(handler):
        _send(handler, 200, json.dumps(observation()).encode("utf-8"))

    with kernel_stub(ok) as (base_url, received):
        client = build(monkeypatch, {}, kernel_base_url=base_url)
        client.app.state.model_commitment_fetcher = None
        assert post(client).status_code == 200
    assert received[0]["authorization"] == "Bearer release-token"
    assert received[0]["path"] == (
        f"/v1/projects/{PROJECT}/models/{MODEL}/versions/{VERSION}/commitment"
    )


def test_fr3_the_request_body_bound_is_applied_while_reading(monkeypatch):
    """The bound is an allocation limit, not only a parser limit.

    ``await request.body()`` buffers everything before its length can be checked;
    the streaming read refuses at the first chunk that crosses the bound.
    """
    from saintvision.api.problem import read_bounded_body

    source = open(model_release.__file__, encoding="utf-8").read()
    assert "read_bounded_body(request)" in source
    assert "await request.body()" not in source

    client = build(monkeypatch, {})
    payload = b"{" + b'"pad":"' + b"x" * (MAX_REQUEST_BYTES * 4) + b'"}'
    canonical(post(client, data=payload), code="VAL-0003", status=413)


# ---------------------------------------------------------------------------
# The real-PostgreSQL fixture, exercised without PostgreSQL
# ---------------------------------------------------------------------------


def test_the_real_pg_seed_builds_every_row_without_a_database():
    """Run the integration fixture's body against a stub connection.

    This exists because the six real-PostgreSQL nodes all failed on hosted CI in
    ``_seed`` -- ``new_id("code_commit")`` is not an entity kind, the id kind is
    ``commit`` -- and every product assertion behind them went unrun. The failure
    needed no database to find, so it should not have needed one: importing the
    fixture and handing it a connection that only records statements catches this
    whole class before the hosted run.
    """
    import datetime as dt
    import importlib.util
    from pathlib import Path

    from saintvision.db.models.lineage import LINEAGE_KINDS
    from saintvision.ids import PREFIXES

    path = (
        Path(__file__).resolve().parents[1]
        / "integration/test_model_release_real_pg.py"
    )
    spec = importlib.util.spec_from_file_location("real_pg_release_fixture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Recorder:
        def __init__(self):
            self.statements: list[str] = []

        def execute(self, statement, params=None):
            self.statements.append(str(statement))
            return None

    recorder = Recorder()
    seeded = module._seed(
        recorder,
        tenant_id=TENANT,
        now=dt.datetime(2026, 9, 9, tzinfo=dt.timezone.utc),
        project_code="fixture-guard",
    )
    assert set(seeded) == {
        "user_id",
        "project_id",
        "model_id",
        "version_id",
        "run_id",
        "subjects",
    }
    # The edge kinds, keyed to the subject rows that make the version traceable.
    assert set(seeded["subjects"]) == {
        "dataset_version",
        "code_commit",
        "eval_run",
        "approval",
    }
    # Five own rows, nine subject-chain rows, four edges. Counted so a row that
    # stops being seeded is noticed here rather than as a refusal on hosted CI.
    # 18 rows plus the two statements the 0054 measurement takes (the tenant
    # GUC, then the kernel-table insert the seed records before verified_at).
    start = next(i for i, sql in enumerate(recorder.statements) if "INSERT INTO inv.tenants " in sql)
    end = next(i for i, sql in enumerate(recorder.statements) if "UPDATE inv.runs SET state=:state" in sql)
    business = recorder.statements[:start] + recorder.statements[end+1:]
    assert len(business) == 20
    assert any("INSERT INTO inv.result_completions" in sql for sql in recorder.statements)

    # Counting statements was not enough: the first version of this fixture wrote
    # four edges whose subject rows did not exist, and trace_model resolves an
    # edge to a row rather than trusting the edge, so every required kind came
    # back missing and no release could be reached. The tables are therefore named.
    written = {
        statement.split("INSERT INTO ", 1)[1].split(" ", 1)[0]
        for statement in recorder.statements
        if "INSERT INTO " in statement          # the 0054 measurement also sets the tenant GUC first
    }
    assert {"dataset_versions", "code_commits", "eval_runs", "approvals"} <= written, (
        "every required lineage kind needs a real subject row, not just an edge"
    )
    assert {"datasets", "eval_suites", "workspaces", "workloads", "runs"} <= written, (
        "and the rows those subjects depend on"
    )
    from saintvision.services.lineage import REQUIRED_KINDS

    assert set(seeded["subjects"]) == set(REQUIRED_KINDS)

    # The trap itself, named: two lineage kinds are not entity kinds, so a fixture
    # that reuses an edge kind as an id kind raises.
    assert set(LINEAGE_KINDS) - set(PREFIXES) == {"code_commit", "container_image"}


def test_card84_both_spans_bound_their_lock_waits(monkeypatch):
    """Permission preflight and the write transaction both SET LOCAL lock_timeout
    (Codex #211 F1: the preflight's FOR SHARE on the user row can wait too)."""
    world: dict = {}
    client = build(monkeypatch, world)
    response = post(client)
    assert response.status_code == 200, response.text
    assert world["lock_timeouts"] == ["SET LOCAL lock_timeout = '5000ms'"] * 3


# ---------------------------------------------------------------------------
# Card 113 (Codex #219 r4 F1): the write contract W2/W4 carry, on release
# ---------------------------------------------------------------------------

FULL_ORDER = [
    "permission",                                    # span 1: preflight
    "permission", "ledger-read",                     # span 1b: replay/conflict before the kernel
    "advisory-lock", "permission", "ledger-read",    # span 3, before any row (ledger again, under the lock)
    "parent-get", "version-lock", "permission",      # bind, lock, re-check
    "service", "audit", "ledger-write",              # write, audit, ledger
]
REPLAY_ORDER = ["permission", "permission", "ledger-read"]
LEDGER_PAYLOAD = {"modelId": MODEL, "version": VERSION, "request": DECLARATION}


def test_113_a_release_follows_the_lane_lock_order_and_stores_its_answer(monkeypatch):
    world: dict = {}
    client = build(monkeypatch, world)
    response = post(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert world["log"] == FULL_ORDER
    assert world["spans"] == 3
    assert world["locks"] == [
        {"tenant_id": TENANT, "endpoint": model_release.ENDPOINT, "idempotency_key": KEY, "project_id": PROJECT}
    ]
    assert len(world["ledger_reads"]) == 2
    for read in world["ledger_reads"]:
        assert read["payload"] == LEDGER_PAYLOAD
        assert read["endpoint"] == model_release.ENDPOINT
        assert read["idempotency_key"] == KEY and read["project_id"] == PROJECT
    # The kernel was consulted exactly once, and only after the ledger miss.
    assert len(world["fetches"]) == 1
    stored = world["stored"][0]
    assert stored["response_status"] == 200 and stored["response_body"] == body
    assert stored["payload"] == LEDGER_PAYLOAD and stored["endpoint"] == model_release.ENDPOINT
    assert stored["idempotency_key"] == KEY and stored["project_id"] == PROJECT
    assert len(world["released"]) == 1


def test_113_the_endpoint_constant_is_the_route_path_under_v1():
    assert model_release.ENDPOINT == "POST /v1" + model_release.RELEASE_PATH
    assert model_release.ENDPOINT != model_release.RELEASE_PATH


@pytest.mark.parametrize("headers", [{"Idempotency-Key": None}, {"Idempotency-Key": ""}, {"Idempotency-Key": "x" * 129}, {"Idempotency-Key": "bad key"}])
def test_113_a_missing_or_malformed_key_is_422_after_the_preflight_and_before_the_body_and_the_kernel(monkeypatch, headers):
    world: dict = {}
    client = build(monkeypatch, world)
    sent = {k: v for k, v in AUTH.items() if k != "Idempotency-Key"}
    sent.update({k: v for k, v in headers.items() if v is not None})
    sent["Content-Type"] = "application/json"
    response = client.post(PATH, content=b"not even json", headers=sent)
    body = canonical(response, code="VAL-0003", status=422)
    assert "Idempotency-Key" in body["detail"]
    # After the permission preflight (a non-member learns nothing from how the
    # key is judged), before the body, the ledger, the kernel and the write span.
    assert world["log"] == ["permission"] and world["spans"] == 1
    assert world.get("fetches", []) == [] and world["released"] == []


STORED = {"modelVersionId": VERSION_ID, "modelId": MODEL, "version": VERSION, "stage": "released", "contentSha256": SHA}


def test_113_a_stored_answer_is_replayed_exactly_and_nothing_is_locked_released_or_mirrored(monkeypatch):
    world: dict = {"replay": STORED, "row": Row(stage="released")}
    client = build(monkeypatch, world)
    response = post(client)
    assert response.status_code == 200, response.text
    assert response.json() == STORED
    # The ledger answered in its own short span, before the kernel; the row
    # was never bound, locked, released or audited; nothing was stored again.
    assert world["log"] == REPLAY_ORDER and world["spans"] == 2
    assert world["released"] == [] and world["audits"] == [] and world["stored"] == []
    assert world.get("fetches", []) == []


def test_113_F1_a_lost_response_is_replayed_while_the_kernel_is_unavailable(monkeypatch):
    """Codex #229 F1: the stored 200 must not depend on the observation."""
    world: dict = {"replay": STORED, "row": Row(stage="released"), "fetch_error": OSError("kernel down")}
    client = build(monkeypatch, world)
    response = post(client)
    assert response.status_code == 200, response.text
    assert response.json() == STORED
    assert world.get("fetches", []) == []                 # the kernel was never called
    assert world["log"] == REPLAY_ORDER
    assert world["released"] == [] and world["audits"] == [] and world["stored"] == []


def test_113_F1_a_conflicting_body_is_409_before_the_kernel_is_called(monkeypatch):
    world: dict = {
        "replay_error": InvError(GRAPH_IDEMPOTENCY_CONFLICT, "different body"),
        "fetch_error": OSError("kernel down"),
    }
    client = build(monkeypatch, world)
    body = canonical(post(client), code="GRAPH-0002", status=409)
    assert body["detail"] == "That idempotency key was used with a different request."
    assert world.get("fetches", []) == [] and world["log"] == REPLAY_ORDER
    assert world["released"] == [] and world["stored"] == []


def test_113_F2_only_a_ledger_miss_reaches_the_kernel_and_the_ledger_is_read_again_under_the_lock(monkeypatch):
    """Two concurrent first requests converge: the early lookup misses, the
    kernel is consulted, and the read under the advisory lock finds what the
    other request committed meanwhile -- so this one replays instead of
    releasing twice."""
    answers = iter([None, STORED])
    world: dict = {}
    client = build(monkeypatch, world)

    def replay_or_reserve(_session, **kwargs):
        world["log"].append("ledger-read")
        world["ledger_reads"].append(kwargs)
        return next(answers)

    monkeypatch.setattr(model_release, "replay_or_reserve", replay_or_reserve)
    response = post(client)
    assert response.status_code == 200, response.text
    assert response.json() == STORED
    assert len(world["fetches"]) == 1                   # the miss path fetched once
    assert world["log"] == ["permission", "permission", "ledger-read", "advisory-lock", "permission", "ledger-read"]
    assert world["released"] == [] and world["audits"] == [] and world["stored"] == []


def test_113_the_same_key_with_a_different_body_or_path_is_409_and_writes_nothing(monkeypatch):
    world: dict = {"replay_error": InvError(GRAPH_IDEMPOTENCY_CONFLICT, "different body")}
    client = build(monkeypatch, world)
    body = canonical(post(client), code="GRAPH-0002", status=409)
    assert body["detail"] == "That idempotency key was used with a different request."
    assert "different body" not in json.dumps(body)
    assert world["released"] == [] and world["audits"] == [] and world["stored"] == []
    assert "version-lock" not in world["log"]


def test_113_the_path_is_part_of_what_the_key_identifies(monkeypatch):
    """The ledger payload names the model and version, so one key cannot
    replay another version's release."""
    world: dict = {}
    client = build(monkeypatch, world)
    assert post(client).status_code == 200
    payload = world["ledger_reads"][0]["payload"]
    assert payload["modelId"] == MODEL and payload["version"] == VERSION
    assert set(payload) == {"modelId", "version", "request"}
    assert payload["request"] == DECLARATION


def test_113_an_already_released_version_under_another_key_is_409_not_a_second_release(monkeypatch):
    world: dict = {"row": Row(stage="released")}
    client = build(monkeypatch, world)
    body = canonical(post(client, headers={"Idempotency-Key": "another-key"}), code="GRAPH-0002", status=409)
    assert body["detail"] == "The model version is already released."
    # Locked and judged, but no second stage write, mirror intent, audit or ledger row.
    assert "version-lock" in world["log"]
    assert world["released"] == [] and world["audits"] == [] and world["stored"] == []


def test_113_the_write_clock_is_read_once_after_the_lock_and_the_live_permission(monkeypatch):
    world: dict = {}
    client = build(monkeypatch, world)
    assert post(client).status_code == 200
    # Two reads: one for the early ledger lookup's expiry judgement, one --
    # the write instant -- after the serialisation point and the permission.
    assert len(world["clock_reads"]) == 2
    read_at = world["clock_reads"][-1]
    log = world["log"]
    assert log.index("advisory-lock") < read_at <= len(log) - 1 - log[::-1].index("ledger-read")
    # The one instant is what the service, the audit and the ledger carry.
    assert world["released"][0]["now"] == NOW
    assert world["audits"][0]["now"] == NOW
    assert world["stored"][0]["now"] == NOW and world["ledger_reads"][0]["now"] == NOW


def test_113_permission_is_re_checked_after_the_row_lock(monkeypatch):
    """A revocation during the lock wait must not release."""
    world: dict = {"permissions": [
        {"canRequest": True, "canApprove": True},   # preflight
        {"canRequest": True, "canApprove": True},   # ledger lookup span
        {"canRequest": True, "canApprove": True},   # after the advisory lock
        {"canRequest": True, "canApprove": False},  # after the row lock
    ]}
    client = build(monkeypatch, world)
    canonical(post(client), code="AUTH-0030", status=403)
    assert "version-lock" in world["log"]
    assert world["released"] == [] and world["stored"] == []


def test_113_the_translation_table_covers_the_ledger_conflict():
    assert model_release.TRANSLATION[GRAPH_IDEMPOTENCY_CONFLICT] == ("GRAPH-0002", 409, False)


def test_113_the_route_reuses_the_lane_helpers_and_copies_none():
    import inspect

    source = inspect.getsource(model_release)
    for helper in ("serialise_idempotent_write(", "replay_or_reserve(", "store_idempotent_response(", "_require_idempotency_key("):
        assert helper in source, helper
    for copied in ("pg_advisory_xact_lock", "IdempotencyRecord", "hashlib.sha256(material"):
        assert copied not in source, copied
    # Three bounded spans: preflight, ledger lookup, write. The kernel is
    # between the second and the third, with no transaction open.
    assert source.count("with factory() as session:") == 3
    assert source.count("bounded_lock_wait(") == 3
    # The kernel observation is fetched with no transaction open, still.
    assert "get_now" not in source
