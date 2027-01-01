"""Card 25 observations on the real browser journey. No intercepted responses."""
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from playwright.sync_api import expect
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from saintvision.db.session import tenant_scope
from saintvision.services import pilot


def _get(url):
    return lambda r: r.request.method == "GET" and r.url.split("?")[0] == url and r.status == 200


def _compare(actual, expected):
    assert actual == expected


def _prove(actual, expected, *fields):
    _compare(actual, expected)
    for field in fields:
        # Change only the expected value. Never alter a response or the page.
        with pytest.raises(AssertionError):
            _compare(actual, {**expected, field: "incorrect-card25-value"})


def lineage(page, origin, project, model, version, run, dataset, digest, uri):
    field = page.get_by_test_id
    assert version["modelId"] == model and version["version"] == "1.0.0"
    expect(field("input-model-id")).to_have_value(model)
    field("input-version").fill(version["version"])
    field("tab-trace").click()
    endpoint = f"{origin}/v1/projects/{project}/models/{model}/versions/1.0.0/lineage"
    with page.expect_response(_get(endpoint)) as response:
        field("btn-query-lineage").click()
    trace = response.value.json()
    assert trace["modelVersionId"] == version["modelVersionId"]
    assert trace["version"] == version["version"] and trace["producedByRunId"] == run
    data, = trace["datasets"]
    assert data["datasetVersionId"] == dataset and data["version"] == "1.0.0"
    assert data["contentSha256"] == digest and data["uri"] == uri
    panel = field("real-lineage-container")
    row = field("real-lineage-datasets").locator("tbody tr")
    expect(row).to_be_visible()
    head = panel.locator("h3").first
    header = head.locator("..").locator("span").first
    expect(header).to_be_visible()
    expect(field("input-model-id")).to_be_visible()
    actual = dict(parent=field("input-model-id").input_value(), title=head.inner_text(),
                  links=header.locator("code").all_inner_texts(), stage=header.locator("strong").inner_text(),
                  dataset=row.locator("td").all_inner_texts())
    expected = dict(parent=version["modelId"],
                    title=f"[{trace['version']}] 실서버 계보 추적 결과 (ModelLineageTraceResponse)",
                    links=[trace["modelVersionId"], trace["producedByRunId"]], stage=trace["stage"].upper(),
                    dataset=[data["datasetVersionId"], data["version"], data["contentSha256"][:16] + "...", data["uri"]])
    _prove(actual, expected, "parent", "links", "dataset")
    return dict(path=urlsplit(response.value.url).path, parentSource="model version POST and visible query input",
                modelVersionId=trace["modelVersionId"], datasetVersionId=dataset, producedByRunId=run,
                rejectedMutations=["parent", "links", "dataset"])


def _publish(dsn, tenant, author):
    # Same product writer as the operator registration tool. Synthetic components only.
    engine = create_engine(dsn)
    created = {}
    try:
        with Session(engine) as session, session.begin(), tenant_scope(session, tenant):
            for i in (1, 2):
                components = [
                    pilot.ReleaseComponent(name=f"sample-{i}-{j}", kind="image",
                                           digest=sha256(f"card25-{i}-{j}".encode()).hexdigest())
                    for j in range(i)
                ]
                row = pilot.create_release_manifest(
                    session, tenant_id=UUID(tenant), version=f"1.0.{i}", components=components,
                    created_by_user_id=author, now=datetime.now(UTC),
                )
                created[row.release_id] = (row.version, row.manifest_sha256, i)
    finally:
        engine.dispose()
    assert len(created) == 2
    return created


def releases(page, origin, dsn, tenant, author):
    created = _publish(dsn, tenant, author)
    base = origin + "/v1/release-manifests"
    field = page.get_by_test_id
    selector = field("deployment-release-selector")
    with page.expect_response(_get(base)) as listing, page.expect_response(
        lambda r: any(_get(base + "/" + rid)(r) for rid in created)
    ) as initial:
        field("header-tab-deployment").click()
    items = listing.value.json()["items"]
    assert len(items) == 2 and {it["releaseId"] for it in items} == set(created)
    expect(selector).to_be_visible()
    options = selector.locator("option")
    names = [f"{it['version']} ({it['releaseId']}) - 미서명 (사람 확인 {it['confirmedOperatorCount']}/"
             f"{it['requiredDistinctOperatorCount']} · 해시 일치 {it['matchingAcceptedUserCount']}건)" for it in items]
    _prove(dict(names=options.all_text_contents()), dict(names=names), "names")
    assert options.evaluate_all("opts => opts.map(o => o.value)") == [it["releaseId"] for it in items]
    for index, item in enumerate(items):
        rid = item["releaseId"]
        if index:
            with page.expect_response(_get(base + "/" + rid)) as selected:
                selector.select_option(rid)
            response = selected.value
        else:
            response = initial.value
        assert _get(base + "/" + rid)(response)
        detail = response.json()["release"]
        assert detail == item
        assert created[rid] == (detail["version"], detail["manifestSha256"], detail["componentCount"])
        assert detail["operatorSignOff"] is False
        expect(selector).to_have_value(rid)
        expect(field("server-release-id")).to_have_text(rid)
        expected = {
            "release-id": rid, "release-version": detail["version"], "manifest-sha": detail["manifestSha256"],
            "component-count": f"{detail['componentCount']} 개",
            "operator-quorum": f"사람 확인 {detail['confirmedOperatorCount']} / {detail['requiredDistinctOperatorCount']} (서명 아님)",
            "matching-user-count": f"해시 일치 수락 기록 {detail['matchingAcceptedUserCount']}건 (사람 확인 아님)",
            "acceptance-count": f"{detail['acceptanceCount']} 건",
        }
        actual = {}
        for key in expected:
            node = field("server-" + key)
            if key == "operator-quorum":
                node = node.locator(":scope > span")
            expect(node).to_be_visible()
            actual[key] = node.inner_text().strip()
        expect(field("server-operator-signoff-blocked-by").locator("code")).to_have_text(detail["operatorSignOffBlockedBy"])
        components = field("server-components-list")
        expect(components).to_be_visible()
        actual["components"] = components.locator(":scope > div > div").all_inner_texts()
        expected["components"] = [x for c in detail["components"] for x in (c["name"], "종류: " + c["kind"], c["digest"])]
        _prove(actual, expected, "release-id", "release-version", "manifest-sha", "components")
    return dict(options=names, selected=items[1]["releaseId"], detailsChecked=2,
                rejectedMutations=["names", "release-id", "release-version", "manifest-sha", "components"])


def cells(section, expected):
    expect(section).to_be_visible()
    actual = section.locator("code").all_inner_texts()
    _compare(actual, expected)
    for i in range(len(expected)):
        wrong = expected.copy()
        wrong[i] += "-wrong"
        with pytest.raises(AssertionError):
            _compare(actual, wrong)


def dataset(page, data, dataset_id, digest, size, uri):
    assert data["datasetId"] == dataset_id and data["version"] == "1.0.0"
    assert data["contentSha256"] == digest and data["uri"] == uri
    assert data["byteSize"] == size and data["recordCount"] == 2048
    field = page.get_by_test_id("created-dataset-version-id")
    expect(field).to_have_text(data["datasetVersionId"])
    cells(page.get_by_test_id("dataset-version-result"), [data["datasetVersionId"], dataset_id, data["version"],
                                  digest, str(size), "2048", uri, "true"])


def commitment(page, measurement, committed, version, run):
    assert measurement["measurementId"] == committed["measurementId"]
    assert committed["modelId"] == version["modelId"] and committed["version"] == version["version"]
    assert committed["sourceRunId"] == run and committed["manifestHash"]
    field = page.get_by_test_id
    expect(field("stored-measurement-id")).to_have_text(measurement["measurementId"])
    cells(field("storage-commitment-result"), [committed["modelId"], committed["version"], run,
                                               committed["measurementId"], committed["manifestHash"]])
    # A second declaration with a changed policy must not overwrite the stored declaration.
    field("input-commitment-license").fill("changed")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/storage-commitment")) as again:
        field("btn-commit-stored-model").click()
    assert again.value.status == 409
    expect(field("storage-commitment-result")).to_have_count(0)
    expect(field("storage-commitment-error")).to_contain_text("이미 확정")
    return dict(measurement=measurement["measurementId"], manifest=committed["manifestHash"],
                sourceRun=run, duplicateStatus=again.value.status, wrongCellsRejected=True)


def approval(page, response, version, identity, votes):
    assert response["approvalId"] == identity and response["voteCount"] == votes
    for key in ("modelId", "modelVersionId", "version", "contentSha256"):
        assert response[key] == version[key]
    field = page.get_by_test_id
    expect(field("deploy-approval-id-value")).to_have_text(identity)
    expect(field("deploy-approval-env")).to_have_text(response["environment"])
    expect(field("deploy-approval-digest")).to_have_text(response["approvalDigest"])
    count = field("deploy-approval-vote-count")
    expect(count).to_have_text(f"모인 표: {votes} / 2")
    _prove({"votes": count.inner_text().strip()}, {"votes": f"모인 표: {votes} / 2"}, "votes")


def deployed(page, data, version, request):
    assert data["approvalId"] == request["approvalId"]
    assert data["modelVersionId"] == version["modelVersionId"]
    assert data["environment"] == request["environment"]
    assert data["deployedDigest"] == version["contentSha256"]
    panel = page.get_by_test_id("registry-deploy-success")
    cells(panel, [data["deploymentId"], data["modelVersionId"], data["deployedDigest"][:16] + "...",
                  data["approvalId"]])
    expect(page.get_by_test_id("deploy-result-env")).to_have_text(data["environment"])
    expect(panel).to_contain_text(f"(Status: {data['status']})")
    expect(panel).to_contain_text(data["deployedAt"])
    return dict(deployment=data["deploymentId"], approval=data["approvalId"], environment=data["environment"],
                deploymentStatus=data["status"], votes=[0, 1, 2], wrongCellsRejected=True)
