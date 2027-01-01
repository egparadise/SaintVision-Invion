"""Card 25: compare browser values with live requests on a disposable installation."""
import json
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from playwright.sync_api import expect


def matches(response, method, path):
    return response.request.method == method and urlsplit(response.url).path == "/v1/" + path


def equal(actual, expected):
    assert actual == expected


def choose_pool(page, api, project_id, shot):
    created = {}
    for prefix in ("north", "south"):
        name = prefix + "-" + uuid4().hex[:10]
        pool = api("POST", "pools", {"name": name, "projectId": project_id})
        equal(pool["name"], name)
        created[pool["poolId"]] = name
    assert len(created) == 2
    with page.expect_response(lambda r: matches(r, "GET", "pools")) as pending:
        page.get_by_role("button", name="자원 배치 (S05)", exact=True).click()
    response = pending.value
    assert response.status == 200
    listing = response.json()
    assert listing["count"] == len(listing["items"])
    rows = [p for p in listing["items"] if p["poolId"] in created]
    assert len(rows) == 2 and {p["poolId"] for p in rows} == set(created)
    for p in rows:
        assert p["projectId"] == project_id and p["status"] == "active" and p["memberCount"] == 0
        label = f'{p["name"]} ({p["memberCount"]} 노드)'
        option = page.get_by_role("button", name=label, exact=True)
        expect(option).to_be_visible()
        equal(option.inner_text(), f'{created[p["poolId"]]} (0 노드)')
        with pytest.raises(AssertionError):
            equal(option.inner_text(), "wrong-" + label)
    # The simulator initially selects the first list entry. Choose another one.
    selected = rows[-1]["poolId"]
    assert selected != listing["items"][0]["poolId"]
    heading = page.get_by_role("heading", name="분산 데이터 샤드 배치 상태", exact=False)
    expect(heading).to_contain_text("/v1/pools/" + listing["items"][0]["poolId"] + "/placement-preview")
    base = "pools/" + selected
    with page.expect_response(lambda r: matches(r, "GET", base + "/capacity")) as capacity, \
         page.expect_response(lambda r: matches(r, "GET", base + "/placement-preview")) as preview:
        option.click()
    for pending in (capacity, preview):
        assert pending.value.status == 200
        equal(pending.value.json()["poolId"], selected)
    expect(heading).to_contain_text("/v1/" + base + "/placement-preview")
    displayed = heading.inner_text().split("/v1/pools/")[1].split("/")[0]
    equal(displayed, selected)
    with pytest.raises(AssertionError):
        equal(displayed, rows[0]["poolId"])
    shot(page, "selected-pool.png")
    page.get_by_role("button", name="가상 패브릭", exact=False).click()
    return displayed


def revoked_source(page, node, pilot, run_cli):
    revoked = json.loads(run_cli([*pilot, "revoke-node-certificate", "--node-id", node,
                                  "--reason", "cessation-of-operation"], env_extra={}).stdout)
    assert revoked["nodeId"] == node and revoked["credentialRevoked"] is True and revoked["channel"] == "revoked"
    with page.expect_response(lambda r: matches(r, "GET", f"nodes/{node}/quarantine-source")) as pending:
        page.get_by_test_id(f"request-quarantine-btn-{node}").click()
    assert pending.value.status == 200
    facts = pending.value.json()
    assert facts.pop("nodeId") == node
    assert facts["mode"] == "already-revoked" and facts["revokedAt"]
    equal(facts["channelVersion"], revoked["channelVersion"])
    tid = page.get_by_test_id
    source = tid("quarantine-source")
    expect(source).to_be_visible()
    expect(source).to_contain_text("이미 폐기함 (연결 꺼짐)")
    equal(source.get_attribute("data-mode"), facts["mode"])
    with pytest.raises(AssertionError):
        equal(source.get_attribute("data-mode"), "quarantine-before-revoke")
    expect(tid("quarantine-certificate")).to_have_text(facts["certificate"])
    expect(tid("quarantine-channel-version")).to_have_text(str(facts["channelVersion"]))
    stamp = page.evaluate("t => new Date(t).toLocaleString('ko-KR')", facts["revokedAt"])
    expect(tid("quarantine-revoked-at")).to_have_text(stamp)
    return {**facts, "stoppedInterval": "stop-not-confirmed"}


def check_receipt(page, node, facts, proposed, executed, control):
    proposal = proposed.value.json()
    equal(proposal["quarantine"], facts)
    equal(proposed.value.request.post_data_json["quarantine"], facts)
    request = executed.value.request.post_data_json
    equal(request["approvalId"], proposal["approvalId"])
    equal(request["quarantine"], facts)
    receipt = executed.value.json()["quarantineReceipt"]
    assert receipt["nodeId"] == node and control["channelDisabled"] is True
    equal(receipt["evidence"], facts)
    equal(control["operatorQuarantineReceipt"], receipt)
    expect(page.get_by_test_id("quarantine-receipt")).to_contain_text(receipt["receiptId"])
    with pytest.raises(AssertionError):
        equal(receipt["evidence"], {**facts, "channelVersion": facts["channelVersion"] + 1})
