"""Compare production Chromium views with their own HTTP responses and PID 1."""
import subprocess
import time
from urllib.parse import urlsplit

import psycopg
from playwright.sync_api import expect


def observe(mode, page, run, node, dsn, container, down, holder, restart):
    """mode: "short" ends before the lease does, "expired" and "no-checkpoint" after it."""
    short, plain = mode == "short", mode == "no-checkpoint"
    final = "succeeded" if short else "failed" if plain else "recovering"
    field = page.get_by_test_id
    identity = []

    def read():
        with psycopg.connect(dsn) as conn:
            rows = conn.execute("""
              SELECT r.state, s.acked_sequence, s.container_id, s.command_id,
                     extract(epoch from s.last_not_after-clock_timestamp()),
                     (SELECT count(*) FROM inv.resource_leases WHERE run_id=r.run_id AND released_at IS NULL)
              FROM inv.runs r JOIN inv.execution_sessions s ON s.run_id=r.run_id
              WHERE r.run_id=%s""", (run,)).fetchall()
        assert len(rows) == 1 and rows[0][2] == container
        return rows[0]

    def fetch(path, button):
        with page.expect_response(lambda r: r.request.method == "GET" and
                                  urlsplit(r.url).path.endswith(path)) as res:
            button.click()
        assert res.value.status == 200
        return res.value.json()

    def view(phase, connection, active, lost):
        print("CARD25 reading", phase, flush=True)
        field("header-tab-runs").click()
        result = fetch(f"/runs/{run}/result", page.get_by_text(run).first)
        value = result["longRun"]
        assert result["runId"] == run and result["nodeId"] == node and result["attemptCount"] == 1
        row = read()
        assert result["commandId"] == str(row[3]) and value["instanceId"]
        identity.append((result["commandId"], value["instanceId"], value["totalNotAfter"]))
        assert len(set(identity)) == 1
        assert value["connectionState"] == connection and value["lastConfirmedAt"]
        label = {"connected": "제어 서버와 장비 연결됨", "lost": "제어 서버와 장비 연결 끊김", "ended": "종료됨"}
        expect(field("long-run-connection")).to_have_text(label[connection])
        date = "v => new Date(v).toLocaleString('ko-KR')"
        expect(field("long-run-last-confirmed")).to_have_text(page.evaluate(date, value["lastConfirmedAt"]))
        seconds = page.evaluate("v => Math.max(0, Math.ceil((Date.parse(v.totalNotAfter)-Date.parse(v.observedAt))/1000))", value)
        minutes, rest = divmod(seconds, 60)
        expect(field("long-run-remaining")).to_have_text((f"{minutes}분 " if minutes else "") + f"{rest}초")
        if connection == "lost":
            expect(field("long-run-waiting-node")).to_contain_text("다시 연결된 뒤에 확인됩니다")
        if connection == "connected":
            expect(field("long-run-stop-notice")).to_have_count(0)
            expect(field("long-run-waiting-node")).to_have_count(0)
        if connection == "ended":
            assert result["stopReceipt"]["exitCode"] == (0 if short else 123)
            if short:
                assert result["state"] == "succeeded" and result["sealed"]
            else:
                assert result["state"] == final and value["stopCause"] == "renewal_expired"
                notice = ("실행 갱신 기한이 지났습니다. 갱신되지 않은 원인은 확인되지 않았습니다."
                          if plain else "장비는 멈췄고 저장점부터 이어서 실행하기를 기다립니다.")
                expect(field("long-run-stop-notice")).to_have_text(notice)
                print("CARD25 exit 123 renewal_expired notice", notice, flush=True)
        field("header-tab-admin").click()
        gate = fetch("/v1/operations/long-run-gate", page.get_by_role("button", name="재배포 전 긴 작업 상태 조회"))
        assert (gate["active"], gate["lostContact"], gate["closed"]) == (active, lost, False)
        assert gate["nodes"] == ([{"nodeId": node, "active": 1}] if active else [])
        expect(field("long-run-gate-active")).to_have_text(f"실행 중인 긴 작업: {active}건 · 연결 끊김 {lost}건")
        expect(field("long-run-gate-closed")).to_have_text("새 긴 작업 시작: 열려 있음")
        latest = page.evaluate(date, gate["latestTotalNotAfter"]) if active else "해당 없음"
        expect(field("long-run-gate-panel")).to_contain_text("가장 늦은 전체 기한: " + latest)
        print("CARD25 matched", phase, connection, "remaining", seconds, "active/lost", active, lost,
              "state", result["state"], "ack", row[1], "lease-left", round(row[4], 2), flush=True)
        return value["lastConfirmedAt"]

    def physical():
        return subprocess.check_output(["docker", "inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}",
                                        container], text=True).strip()

    view("initial", "connected", 1, 0)
    assert physical() == "true 0"
    down.set()
    start = time.monotonic()
    holder["proc"].kill()
    holder["proc"].communicate(timeout=5)
    holder["proc"] = None
    original = read()
    print("CARD25 killed original lease-left", round(original[4], 2), flush=True)
    time.sleep(max(0, start + 25 - time.monotonic()))
    assert physical() == "true 0"
    confirmed = view("daemon-down", "connected", 1, 0)
    if short:
        time.sleep(max(0, start + 30 - time.monotonic()))
        assert read()[4] > 0 and physical() == "true 0"
    else:
        exit_code = subprocess.check_output(["docker", "wait", container], text=True,
                                            timeout=60 - (time.monotonic() - start)).strip()
        assert exit_code == "123" and physical() == "false 123"
        elapsed = time.monotonic() - start
        print("CARD25 docker stopped exit 123 seconds", elapsed, flush=True)
        assert elapsed <= 60
        time.sleep(max(0, start + 70 - time.monotonic()))
        assert read()[4] < 0 and read()[5] > 0
        view("expired-before-receipt", "lost", 1, 1)
    print("CARD25 reconnect seconds", time.monotonic() - start, flush=True)
    restart()
    deadline = time.monotonic() + 60
    if short:
        while read()[1] <= original[1]:
            assert time.monotonic() < deadline
            time.sleep(.3)
        assert physical() == "true 0"
        assert view("renewed", "connected", 1, 0) != confirmed
    while True:
        row = read()
        if row[0] == final and row[5] == 0:
            break
        assert time.monotonic() < deadline
        time.sleep(.5)
    view("settled", "ended", 0, 0)
    print("CARD25 same command instance container and attempt, leases zero", flush=True)
