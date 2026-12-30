"""The extraction that produced two wrong numbers by hand.

Each case here is a form the ad-hoc version missed or would have missed. The
point of the file is that the measurement stops depending on whoever typed the
regex that day.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from route_coverage import client_paths, normalise, served_routes  # noqa: E402


def test_registered_surface_ignores_unmounted_router_and_keeps_prefix_and_websocket():
    from fastapi import FastAPI, APIRouter
    from route_coverage import registered_routes

    app = FastAPI()
    mounted, unmounted = APIRouter(prefix="/v1/projects"), APIRouter()
    mounted.add_api_route("/{project}/approvals", lambda: {}, methods=["GET"])
    mounted.add_api_websocket_route("/{project}/socket", lambda: None)
    unmounted.add_api_route("/v1/fixture-only", lambda: {}, methods=["GET"])
    app.include_router(mounted)

    @app.websocket("/v1/workspaces/{workspace}/terminals/{session}")
    async def terminal(socket):
        pass

    assert registered_routes(app) == {
        "/v1/projects/{}/approvals",
        "/v1/workspaces/{}/terminals/{}",
        "/v1/projects/{}/socket",
    }


def test_business_dispatch_does_not_expose_its_unselected_routes():
    from fastapi import FastAPI
    from inv.business_surface import BusinessDispatch
    from route_coverage import registered_routes

    app, business = FastAPI(), FastAPI()
    for route in [
        "/v1/projects",
        "/v1/projects/{project}/approvals",
        "/v1/projects/{project}/members",
    ]:
        app.add_api_route(route, lambda: {})
    business.add_api_route("/v1/projects", lambda: {})
    business.add_api_route("/v1/fixture-only", lambda: {})
    app.add_middleware(BusinessDispatch, business=business)
    # Member listing is shadowed by dispatch but absent from this business app.
    assert registered_routes(app) == {"/v1/projects", "/v1/projects/{}/approvals"}


def test_configured_failure_is_sanitized_and_never_falls_back(tmp_path, monkeypatch, capsys):
    import route_coverage

    monkeypatch.setattr(
        sys, "argv", ["route_coverage.py", "--configured-surface", "--client", str(tmp_path)]
    )

    def broken():
        raise RuntimeError("private-dsn-and-key-path")

    monkeypatch.setattr(route_coverage, "configured_routes", broken)
    with pytest.raises(SystemExit) as error:
        route_coverage.main()
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert "no source fallback" in captured.err
    assert "private-dsn" not in captured.err


def test_empty_source_measurement_never_claims_operating_acceptance(tmp_path, monkeypatch, capsys):
    import json
    import route_coverage

    monkeypatch.setattr(
        sys,
        "argv",
        ["route_coverage.py", "--served", str(tmp_path), "--client", str(tmp_path), "--json"],
    )
    assert route_coverage.main() == 2
    output = json.loads(capsys.readouterr().out)
    assert output["assessment"] == "inconclusive-no-client-paths"
    assert output["measurement"] == "source-declarations"
    assert output["operationalAcceptanceAssessed"] is False
    assert "dynamic prefixes" in output["limitations"]


def test_missing_input_directory_is_not_zero_unserved(tmp_path, monkeypatch):
    import route_coverage

    monkeypatch.setattr(
        sys,
        "argv",
        ["route_coverage.py", "--served", str(tmp_path), "--client", str(tmp_path / "missing")],
    )
    with pytest.raises(SystemExit) as error:
        route_coverage.main()
    assert error.value.code == 2


def test_the_kernel_decorator_form_is_found() -> None:
    """The miss that made a 54-route service look like a 10-route one.

    The kernel builds its application inside a factory and calls it ``api``, so
    a pattern anchored on ``@app.`` or ``@router.`` finds almost nothing.
    """
    source = """
    def create_app():
        api = FastAPI()

        @api.get("/v1/projects/{project}/runs")
        def runs(): ...

        @api.post("/v1/projects/{project}/runs/{run_id}/cancel")
        def cancel(): ...
    """
    assert served_routes(source) == {
        "/v1/projects/{}/runs",
        "/v1/projects/{}/runs/{}/cancel",
    }


def test_model_retry_product_route_is_present_and_model_specific() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "services/control-plane/src/inv/app.py"
    ).read_text("utf-8")
    routes = served_routes(source)
    assert "/v1/projects/{}/runs/{}/model-retries" in routes
    assert "/v1/projects/{}/runs/{}/retry" not in routes


def test_operational_configuration_readiness_route_is_registered_separately_from_readyz() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "services/control-plane/src/inv/app.py"
    ).read_text("utf-8")
    routes = served_routes(source)
    assert "/v1/operations/configuration-readiness" in routes
    assert "/v1/operations/execution-queue" in routes
    assert "/readyz" in routes  # operational input observation does not replace process readiness


def test_model_execution_manifest_route_is_project_scoped_and_separate_from_commitment() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "services/control-plane/src/inv/app.py"
    ).read_text("utf-8")
    routes = served_routes(source)
    assert "/v1/projects/{}/models/{}/versions/{}/execution-manifest" in routes
    assert "/v1/models/{}/versions/{}/execution-manifest" not in routes
    assert "/v1/projects/{}/models/{}/versions/{}/commitment" in routes
    assert "/v1/projects/{}/models/resolve" in routes
    assert "/v1/models/resolve" not in routes


def test_workspace_snapshot_reader_routes_are_project_and_run_scoped() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "services/control-plane/src/inv/app.py"
    ).read_text("utf-8")
    routes = served_routes(source)
    assert "/v1/projects/{}/runs/{}/restores/{}" in routes
    assert "/v1/projects/{}/runs/{}/restores/{}/checkouts/{}" in routes
    assert "/v1/runs/{}/restores/{}" not in routes


@pytest.mark.parametrize("holder", ["app", "api", "router", "business", "control"])
def test_any_holder_name_works(holder: str) -> None:
    """The application object's variable name is not part of the contract."""
    assert served_routes(f'@{holder}.get("/v1/health")\ndef h(): ...') == {"/v1/health"}


def test_websocket_routes_count() -> None:
    """A terminal is reached over a websocket, and the screen still calls it."""
    source = '@api.websocket("/v1/workspaces/{workspace_id}/terminals/{session_id}")'
    assert served_routes(source) == {"/v1/workspaces/{}/terminals/{}"}


def test_a_router_prefix_is_applied() -> None:
    source = """
    router = APIRouter(prefix="/v1", tags=["nodes"])

    @router.get("/nodes/{node_id}")
    def one(): ...
    """
    assert served_routes(source) == {"/v1/nodes/{}"}


def test_an_f_string_path_is_found() -> None:
    assert served_routes('@api.get(f"/v1/runs/{run_id}/result")') == {"/v1/runs/{}/result"}


def test_parameter_spellings_collapse_to_one() -> None:
    """Three languages name the same route three ways."""
    assert (
        normalise("/v1/runs/{run_id}")
        == normalise("/v1/runs/${runId}")
        == normalise("/v1/runs/{id}")
        == "/v1/runs/{}"
    )


def test_a_client_interpolation_is_captured() -> None:
    source = "await get(`/v1/runs/${activeRunId}/result`)"
    assert "/v1/runs/{}/result" in client_paths(source)


def test_a_plain_client_literal_is_captured() -> None:
    assert client_paths("""fetch('/v1/approvals')""") == {"/v1/approvals"}


def test_non_v1_paths_are_ignored() -> None:
    """Static assets and health checks outside the API are not the question."""
    assert client_paths("""fetch('/assets/app.css'); fetch('/v1/runs')""") == {"/v1/runs"}


def test_a_hardcoded_fixture_id_is_reported_as_its_own_path() -> None:
    """It is not a parameter, and flattening it would hide it.

    The SPA carries /v1/projects/prj_01JABCDE/runs as a literal, where
    prj_01JABCDE is the demo server's project id. That is worth seeing in the
    output rather than normalising away.
    """
    found = client_paths("""fetch('/v1/projects/prj_01JABCDE/runs')""")
    assert found == {"/v1/projects/prj_01JABCDE/runs"}


def test_a_served_tree_and_a_client_tree_can_disagree_completely() -> None:
    """The shape mismatch, in miniature: same capability, different names."""
    served = served_routes('@api.post("/v1/projects/{p}/approvals/{a}/decision")')
    wanted = client_paths("""fetch(`/v1/approvals/${id}/approve`)""")
    assert not (wanted & served)


def test_a_bare_v1_base_constant_is_not_a_call() -> None:
    """A base-URL literal like `${API}/v1` is configuration, not a request."""
    assert client_paths('const API_BASE = "/v1";') == set()


def test_a_hole_fused_to_a_segment_is_dropped_as_an_artefact() -> None:
    """/v1/${prj}runs, where prj already ends in projects/<id>/, must not be
    reported as the malformed /v1/{}runs -- that is the tool's artefact, not a
    path the SPA asks for."""
    source = "apiClient(`/v1/${prj}runs/${run.id}/result`)"
    got = client_paths(source)
    assert "/v1/{}runs/{}/result" not in got
    # It is dropped entirely rather than half-corrected; the well-formed sibling
    # (with a slash before the hole) is what the same screen also calls and what
    # the coverage should credit.
    assert all("{}runs" not in p for p in got)


def test_a_properly_separated_interpolation_still_counts() -> None:
    """The fix must not suppress a legitimate leading-parameter path."""
    source = "apiClient(`/v1/projects/${prj}/runs`)"
    assert "/v1/projects/{}/runs" in client_paths(source)


def test_interpolated_path_head_is_not_a_separate_endpoint_but_query_head_is() -> None:
    """A variable path segment must not invent its parent route; query assembly may keep a complete route head."""
    workspace_call = "apiClient(`/v1/workspaces/${workspaceId}/terminal-tickets`)"
    assert client_paths(workspace_call) == {"/v1/workspaces/{}/terminal-tickets"}

    query_call = "get(`/v1/storage/resolve${qs ? '?' + qs : ''}`)"
    assert client_paths(query_call) == {"/v1/storage/resolve"}


def test_nginx_location_declarations_are_not_client_calls() -> None:
    """Deployment route metadata may resemble a path but is not an API request."""
    source = """
    const rules = [{ location: '/v1/workspaces/{id}/terminals/{sessionId}' }];
    const nginx = `
      location ~ ^/v1/workspaces/[^/]+/terminals/ {
        proxy_pass http://pacs-backend:8080;
      }
    `;
    """
    assert client_paths(source) == set()

    # A real request to the same route family remains visible.
    actual_call = source + "\nfetch('/v1/workspaces')"
    assert "/v1/workspaces" in client_paths(actual_call)


@pytest.mark.parametrize("served,expected", [(False, 1), (True, 0)])
def test_nonempty_route_comparison_can_pass_or_fail(
    tmp_path, monkeypatch, capsys, served, expected
):
    import json
    import route_coverage

    (tmp_path / "client.ts").write_text("fetch('/v1/projects')")
    if served:
        (tmp_path / "api.py").write_text('@api.get("/v1/projects")')
    monkeypatch.setattr(
        sys,
        "argv",
        ["route_coverage.py", "--served", str(tmp_path), "--client", str(tmp_path), "--json"],
    )
    assert route_coverage.main() == expected
    report = json.loads(capsys.readouterr().out)
    assert report["assessment"] == "compared"
    assert report["clientPaths"] == ["/v1/projects"]
    assert report["unserved"] == ([] if served else ["/v1/projects"])


def test_client_source_does_not_request_unserved_evidence_or_bare_events_endpoints() -> None:
    """Regression test: client source must never probe non-existent /evidence or bare /v1/events."""
    from pathlib import Path
    from route_coverage import scan_client

    client_root = Path(__file__).resolve().parents[1] / "apps" / "web" / "src"
    paths = scan_client(client_root)
    assert not any("evidence" in p for p in paths), f"Unserved /evidence path detected: {paths}"
    assert "/v1/events" not in paths, f"Bare /v1/events detected: {paths}"


def test_evidence_viewer_integrity_contract_invariants() -> None:
    """Bidirectional regression: EvidenceViewer must never synthesize fake PASS, mock digests, or tool calls."""
    from pathlib import Path

    viewer_path = (
        Path(__file__).resolve().parents[1]
        / "apps"
        / "web"
        / "src"
        / "features"
        / "evidence"
        / "EvidenceViewer.tsx"
    )
    content = viewer_path.read_text(encoding="utf-8")

    # 1. No mock 'sha256:verified' digests
    assert (
        "sha256:verified" not in content
    ), "Mock digest 'sha256:verified' found in EvidenceViewer.tsx"

    # 2. No fabricated tool calls or wall times
    for fake in ["git.checkout", "test.run", "artifact.write", "wallTimeMs"]:
        assert fake not in content, f"Fabricated telemetry '{fake}' found in EvidenceViewer.tsx"

    # 3. Execution success must NOT be equated to cryptographic integrity PASS
    # Integrity PASS must be strictly gated on res.output?.verified === true
    assert "res.output?.verified === true" in content
    assert "integrityStatus = 'UNVERIFIED'" in content

    # 4. Static policy specifications must be labeled distinctly from per-run dynamic verdicts
    assert "[시스템 정책 사양]" in content
    assert "출력 무결성 미검증 (UNVERIFIED)" in content


def test_ui_priority_6_fallback_boundary_invariants() -> None:
    """UI Priority 6 regression: zero mock data fallbacks in ResourceExplorer, PlacementSimulator, and DeveloperStudio."""
    from pathlib import Path

    web_src = Path(__file__).resolve().parents[1] / "apps" / "web" / "src"

    # 1. UI-FB-01 ResourceExplorer: No synthetic candidate in initial state, no fake capacity/capabilities fallback
    re_path = web_src / "features" / "desktop" / "ResourceExplorer.tsx"
    re_content = re_path.read_text(encoding="utf-8")
    assert (
        "ann_node06_unverified" not in re_content
    ), "Synthetic candidate 'ann_node06_unverified' found in ResourceExplorer.tsx"
    assert (
        "totalOfferedCores: 48" not in re_content
    ), "Synthetic 48-core pool fallback found in ResourceExplorer.tsx"
    assert (
        "totalOfferedRamBytes: 192 * 1024 ** 3" not in re_content
    ), "Synthetic 192GiB RAM pool fallback found in ResourceExplorer.tsx"
    assert (
        "vendor: 'DDR4/DDR5'" not in re_content
    ), "Synthetic RAM vendor fallback found in ResourceExplorer.tsx"
    assert (
        "vendor: 'AMD/Intel'" not in re_content
    ), "Synthetic CPU vendor fallback found in ResourceExplorer.tsx"
    assert (
        "discovery-error-banner" in re_content
    ), "Missing discovery-error-banner in ResourceExplorer.tsx"
    assert (
        "discovery-empty-state" in re_content
    ), "Missing discovery-empty-state in ResourceExplorer.tsx"
    assert (
        "pool-capacity-error" in re_content
    ), "Missing pool-capacity-error in ResourceExplorer.tsx"
    # Accessibility: role="alert" on all error banners
    assert 'role="alert" data-testid="discovery-error-banner"' in re_content
    assert (
        'role="alert"\n                data-testid="storage-error-banner"' in re_content
        or 'role="alert" data-testid="storage-error-banner"' in re_content
    )
    assert 'role="alert" data-testid="pool-capacity-error"' in re_content
    assert 'role="alert" data-testid="node-detail-error"' in re_content

    # 2. UI-FB-02 PlacementSimulator: UNVERIFIED local evaluation label and preview error banner
    ps_path = web_src / "features" / "placement" / "PlacementSimulator.tsx"
    ps_content = ps_path.read_text(encoding="utf-8")
    assert (
        "UNVERIFIED: 로컬 시뮬레이션 전용" in ps_content
    ), "Missing UNVERIFIED local simulation label in PlacementSimulator.tsx"
    assert (
        "preview-error-banner" in ps_content
    ), "Missing preview-error-banner in PlacementSimulator.tsx"
    assert (
        "pools-error-banner" in ps_content
    ), "Missing pools-error-banner in PlacementSimulator.tsx"
    assert (
        "서버 어드미션 미검증: 가짜 샤드 상태를 생성하지 않습니다" in ps_content
    ), "Missing fake shard prevention message in PlacementSimulator.tsx"
    # Accessibility: role="alert" on placement error banners
    assert 'role="alert"' in ps_content
    assert "pools-error-banner" in ps_content
    assert "candidates-error-banner" in ps_content

    # 3. UI-FB-03 DeveloperStudio: ResultView fallback gated strictly on isRouteNotFoundError & Output Verified gated on evidence
    ds_path = web_src / "features" / "studio" / "DeveloperStudio.tsx"
    ds_content = ds_path.read_text(encoding="utf-8")
    assert (
        "isRouteNotFoundError" in ds_content
    ), "Missing isRouteNotFoundError import or usage in DeveloperStudio.tsx"
    assert (
        "isRouteNotFoundError(err)" in ds_content
    ), "ResultView catch must test isRouteNotFoundError(err)"
    assert (
        "artifact-error-banner" in ds_content
    ), "Missing artifact-error-banner in DeveloperStudio.tsx"
    assert (
        "artifact-fallback-badge" in ds_content
    ), "Missing artifact-fallback-badge in DeveloperStudio.tsx"
    assert 'role="alert"' in ds_content
    # Truthful verification status: Output Verified must require verifiedEvidenceId and not fallbackUsed
    assert "Boolean(artifactData?.verifiedEvidenceId) && !artifactData?.fallbackUsed" in ds_content
    assert "출력 무결성 미검증 (Completed / UNVERIFIED)" in ds_content


# --- 2026-09-22: holes that contain a call (found by the PR #36 review; false green) ---


def test_a_hole_containing_a_call_is_still_a_path() -> None:
    """``${encodeURIComponent(nodeId)}`` is the SPA's normal way to interpolate.

    Before the fix this returned an EMPTY set: the literal regex forbids ``(``,
    and the head fallback ``/v1/nodes/`` ends in ``/`` and is dropped as a prefix.
    The adapter's route silently left the measurement and 0 unserved was reported
    while nothing served it.
    """
    source = "apiClient<NodeResourceUsageResponse>(`/v1/nodes/${encodeURIComponent(nodeId)}/resource-usage`)"
    assert client_paths(source) == {"/v1/nodes/{}/resource-usage"}


def test_two_call_holes_and_a_url_built_in_a_variable() -> None:
    """The exact PR #36 adapter shape: ternary of two templates assigned to a
    variable, then passed on. Both paths must surface."""
    source = chr(10).join(
        [
            "const url = projectId",
            "  ? `/v1/projects/${encodeURIComponent(projectId)}/nodes/${encodeURIComponent(nodeId)}/resource-usage`",
            "  : `/v1/nodes/${encodeURIComponent(nodeId)}/resource-usage`;",
            "const raw = await apiClient<NodeResourceUsageResponse>(url);",
        ]
    )
    assert client_paths(source) == {
        "/v1/projects/{}/nodes/{}/resource-usage",
        "/v1/nodes/{}/resource-usage",
    }


def test_nested_braces_and_a_nested_template_inside_a_hole_are_consumed() -> None:
    source = "fetch(`/v1/runs/${run?.id ?? `${fallback}`}/logs?tail=${JSON.stringify({n: 5})}`)"
    assert client_paths(source) == {"/v1/runs/{}/logs"}


def test_a_query_string_after_a_v1_template_does_not_hide_the_route() -> None:
    source = "get(`/v1/projects/${encodeURIComponent(p)}/runs/${encodeURIComponent(r)}/artifacts/content?path=${encodeURIComponent(path)}`)"
    assert client_paths(source) == {"/v1/projects/{}/runs/{}/artifacts/content"}


def test_flattening_does_not_change_what_was_already_found() -> None:
    """The earlier forms keep their answers (no regression in the visible set)."""
    assert client_paths("await get(`/v1/runs/${activeRunId}/result`)") == {"/v1/runs/{}/result"}
    assert client_paths("apiClient(`/v1/storage/resolve${query}`)") >= {"/v1/storage/resolve"}
    assert client_paths("fetch('/v1/approvals')") == {"/v1/approvals"}


def test_a_hole_glued_to_the_end_is_a_suffix_splice_not_a_segment() -> None:
    """``/v1/storage/resolve${query}`` credits ``/v1/storage/resolve`` and never
    reports the artefact ``/v1/storage/resolve{}`` as unserved."""
    got = client_paths("apiClient(`/v1/storage/resolve${query ? `?${query}` : ''}`)")
    assert got == {"/v1/storage/resolve"}
    got = client_paths("get(`/v1/projects/${encodeURIComponent(p)}/runs/${r}/attempts${cursor}`)")
    assert got == {"/v1/projects/{}/runs/{}/attempts"}


def test_release_manifest_reader_routes_are_served_and_read_only() -> None:
    """Card 182: the two readers DEF-S12 said were missing are on the surface.

    The re-score kept ``S12-FE`` at 50 because no server route could answer
    whether a release had been signed off, so the screen hard-coded
    ``operatorSignOff=false``. These assertions are what stop the routes
    disappearing again, and what stop a write slipping into a read surface:
    creating an acceptance is a security boundary and is not served here.
    """
    root = Path(__file__).resolve().parents[1]
    module = (root / "src/saintvision/api/v1/release_manifests.py").read_text("utf-8")
    routes = served_routes(module)
    assert "/v1/release-manifests" in routes
    assert "/v1/release-manifests/{}" in routes
    # Read only: no decorator in the module serves anything but GET.
    assert "@router.post" not in module
    assert "@router.put" not in module
    assert "@router.patch" not in module
    assert "@router.delete" not in module
    # And the router is actually mounted, which a route file alone does not say.
    app_source = (root / "src/saintvision/api/app.py").read_text("utf-8")
    assert "release_manifests as release_manifests_router" in app_source
    assert "include_router(release_manifests_router.router)" in app_source


def test_actual_operations_distinguish_same_path_methods():
    from fastapi import FastAPI
    from route_coverage import registered_operations

    app = FastAPI()
    app.add_api_route("/v1/sample/{row}", lambda: {}, methods=["GET"])
    app.add_api_route("/v1/sample/{row}", lambda: {}, methods=["PATCH"])
    assert registered_operations(app) == {("GET", "/v1/sample/{}"), ("PATCH", "/v1/sample/{}")}


def test_integrated_and_standalone_use_one_operating_configuration(monkeypatch):
    from saintvision.config import Settings
    monkeypatch.setenv("INV_DATABASE_URL", "test-only")
    monkeypatch.setenv("INV_RELEASE_ACCEPTANCE_WRITE_ENABLED", "yes")
    monkeypatch.setenv("INV_HEARTBEAT_TIMEOUT_SECONDS", "37")
    monkeypatch.setenv("INV_PAGE_LIMIT_MAX", "170")
    monkeypatch.setenv("INV_KERNEL_BASE_URL", "http://localhost:8080")
    standalone = Settings.from_env()
    integrated = Settings.integrated(kernel_default="http://localhost:9090")
    from dataclasses import fields
    for field in fields(standalone):
        if field.name not in {"database_url", "tenant_id"} and not field.name.startswith("oidc_"):
            assert getattr(integrated, field.name) == getattr(standalone, field.name)
    assert integrated.release_acceptance_write_enabled and integrated.heartbeat_timeout_seconds == 37
    for name, value in [("INV_RELEASE_ACCEPTANCE_WRITE_ENABLED", "maybee"),
                        ("INV_PAGE_LIMIT_MAX", "0"), ("INV_CONTROL_PLANE_HOST_ID", "unknown")]:
        with monkeypatch.context() as scope:
            scope.setenv(name, value)
            with pytest.raises(ValueError):
                Settings.integrated(kernel_default="http://localhost:9090")
            with pytest.raises(ValueError):
                Settings.from_env()


def test_write_gate_counts_only_2xx_and_completed_tests(tmp_path):
    from route_coverage import write_report
    xml = tmp_path/"evidence.xml"
    xml.write_text("""<testsuite>
      <testcase name="success"><properties>
        <property name="integrated.inventory" value='["POST /v1/item","PUT /v1/item","DELETE /v1/item"]'/>
        <property name="integrated.write" value='[201,"POST /v1/item"]'/>
        <property name="integrated.write" value='[403,"DELETE /v1/item"]'/>
      </properties></testcase>
      <testcase name="failed"><properties>
        <property name="integrated.write" value='[200,"PUT /v1/item"]'/>
      </properties><failure/></testcase>
    </testsuite>""", encoding="utf8")
    assert write_report(xml)["unproved"] == ["DELETE /v1/item", "PUT /v1/item"]
