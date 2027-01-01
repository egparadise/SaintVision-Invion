"""Additional browser comparisons for card 25. Observe real GETs without interception."""
import pytest
from playwright.sync_api import expect


def compare(actual, expected):
    assert actual == expected


def checked(actual, expected, wrong):
    compare(actual, expected)
    with pytest.raises(AssertionError):
        compare(actual, wrong)


def get(url):
    return lambda r: r.request.method == "GET" and r.url.split("?")[0] == url and r.status == 200


def attempts(page, origin, project, run, node):
    field = page.get_by_test_id
    url = f"{origin}/v1/projects/{project}/runs/{run}/attempts"
    with page.expect_response(get(url)) as response:
        field("tab-attempts").click()
    body = response.value.json()
    rows = body["attempts"]
    assert body["count"] == 2 and [r["attemptNumber"] for r in rows] == [1, 2]
    assert all(r["nodeId"] == node and r["startedAt"] for r in rows)
    for key in ("commandId", "stopReceiptId"):
        assert all(r[key] for r in rows) and rows[0][key] != rows[1][key]
    assert rows[0]["exitCode"] == 123 and rows[1]["exitCode"] == 0
    assert rows[1]["reason"] == "exited"
    expect(field("run-attempts-source-badge")).to_contain_text("총 2건")
    expect(field("tab-attempts")).to_contain_text("시도 이력 (2)")
    visible = page.locator('[data-testid^="run-attempt-row-"]')
    expect(visible).to_have_count(2)
    actual = []
    for row in visible.all():
        expect(row).to_be_visible()
        actual.append([s.strip() for s in row.locator("td").all_inner_texts()])
    expected = [[f"#{r['attemptNumber']}", r["nodeId"], r["startedAt"], str(r["exitCode"]),
                 r["reason"], r["commandId"], r["stopReceiptId"]] for r in rows]
    checked(actual, expected, [expected[0], expected[0]])
    checked(actual, expected, [expected[0], expected[1][:-1] + [expected[0][-1]]])
    return dict(run=run, rows=actual, rejected=["duplicate attempt", "wrong receipt"])


def slots(page, origin, project, node, used):
    url = f"{origin}/v1/projects/{project}/node-slots"
    field = page.get_by_test_id
    expected = {"nodeId": node, "limit": 2, "usedByProject": used}
    values = []
    for view in ("list", "detail"):
        with page.expect_response(get(url)) as response:
            if view == "detail":
                field(f"node-detail-btn-{node}").click()
            elif used:
                page.get_by_role("button", name="Nodes 인벤토리", exact=True).click()
            else:
                page.get_by_role("button", name="← 인벤토리로 돌아가기").click()
        item, = response.value.json()["nodes"]
        assert item == expected
        label = field(f"node-slots-{node}" if view == "list" else "node-detail-slots")
        text = f"동시 실행 한도 {item['limit']} · 이 프로젝트가 쓰는 자리 {item['usedByProject']}"
        expect(label).to_be_visible()
        expect(label).to_have_text(text)
        checked(label.inner_text(), text, text[:-1] + str(1 - used))
        values.append(label.inner_text())
    return dict(server=expected, labels=values, rejectedWrongCount=True)


def open_detail(page, run):
    page.get_by_role("button", name="Runs 실행", exact=True).click()
    page.get_by_test_id(f"run-select-btn-{run}").click()
    expect(page.get_by_test_id("run-detail-status-badge")).to_have_text("RUNNING")


def evidence_badge(viewer, label):
    """What the evidence view says about the stop, after the time one more read takes. None: nothing."""
    badge = viewer.get_by_test_id("evidence-stop-confirmation")
    try:
        expect(badge).to_have_text(label, timeout=12000 if label == "정지 확인됨" else 3000)
    except AssertionError:
        return badge.inner_text() if badge.count() else None
    return badge.inner_text()


def stop_views(studio, detail, viewer, url, run, command, confirmed, shot):
    label = "정지 확인됨" if confirmed else "정지 확인 중"
    state = "confirmed" if confirmed else "confirming"
    phase = "after" if confirmed else "pending"
    result = {}
    for page, prefix in ((detail, "run"), (studio, "studio")):
        badge = page.get_by_test_id(prefix + "-stop-confirmation")
        expect(badge).to_have_attribute("data-state", state, timeout=15000)
        expect(badge).to_be_visible()
        checked(badge.inner_text(), label, "정지 확인 중" if confirmed else "정지 확인됨")
        result[prefix] = badge.inner_text()
        shot(page, f"{prefix}-{phase}.png")
    notice = viewer.get_by_test_id("evidence-long-run-notice")
    if confirmed:
        # The receipt is there, but this page cannot reach the server: it must not say confirmed.
        viewer.wait_for_timeout(6000)
        badge = viewer.get_by_test_id("evidence-stop-confirmation")
        alert = viewer.get_by_test_id("evidence-error-alert")
        result["offlineBadge"] = badge.inner_text() if badge.count() else None
        result["offlineAlert"] = alert.inner_text() if alert.count() else None
        shot(viewer, "evidence-offline.png")
        viewer.context.set_offline(False)
        result["openBadge"] = evidence_badge(viewer, label)
        result["stillOpen"] = notice.inner_text()
        shot(viewer, "evidence-still-open.png")
        viewer.get_by_role("button", name="← 이전으로 돌아가기").click()
    with viewer.expect_response(get(url)) as response:
        viewer.get_by_role("button", name="🔍 불변 증거 열람").click()
    data = response.value.json()
    assert data["runId"] == run and data["state"] == "cancelled" and data["commandId"] == command
    receipt = data.get("stopReceipt")
    assert bool(receipt) == confirmed
    if confirmed:
        assert receipt["processStarted"] and receipt["reason"] == "cancelled"
        assert receipt["exitCode"] in (137, 143)
    else:
        assert data["resourceReleasePending"]
    expect(notice).to_be_visible()
    pending = "취소를 요청했고 장비 정지를 확인하는 중입니다."
    ended = "사용자가 작업을 취소했습니다."
    checked(notice.inner_text(), ended if confirmed else pending, pending if confirmed else ended)
    result["badge"] = evidence_badge(viewer, label)
    if not confirmed:
        viewer.context.set_offline(True)
    result.update(evidence=notice.inner_text(), hasReceipt=bool(receipt),
                  explicitConfirmation=viewer.get_by_text("정지 확인됨", exact=True).count() > 0,
                  rejectedWrongPhase=True)
    shot(viewer, f"evidence-{phase}.png")
    return result
