"""Actual Chromium against the real long-run PostgreSQL session and HTTP result views."""
from dataclasses import replace
import os
import socket
import time
from uuid import uuid4

import psycopg
import pytest

from test_approval_browser import browser_page
from test_approvals import approval, challenge, decide, dispatch, request  # noqa: F401
from test_configured_server import running_server
from test_failure_evidence_real_pg import failed_receipt, started
from test_dispatch_queue import queued
from test_long_runs_real_pg import age, long, own, poll, running, second_run, session, sweep  # noqa: F401
from test_node_renewal_unknown import begin
from inv.containment import ContainmentReconciler
from inv.leases import Allocation
from inv.node_channels import revoke_channel
from inv.node_execution import NodeReceiptStore
from inv.output_ingestion import OutputIngestion
from inv.tooling import ToolGateway
from test_tool_admission import gateway  # noqa: F401
from jwt_support import jwt_fixture
from tools import node_renewal_unknown as unknown

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(
    os.getenv('INV_BROWSER_TEST') != '1', reason='Explicit browser acceptance lane required',
)]


def test_actual_browser_long_run_status_gate_timeout_and_reconnect(long, tmp_path):  # noqa: F811
    from playwright.sync_api import expect

    a = running(long)
    identity = jwt_fixture(tmp_path, a.e.tenant)
    subject = identity.subject('requester')
    own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
        VALUES(%s,%s,%s,true,true) ON CONFLICT(tenant_id,project_id,subject_id)
        DO UPDATE SET enabled=true,can_request=true,can_approve=true""", (a.e.tenant, a.e.project, subject))
    own(a, "INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain) VALUES(%s,%s,%s,true)",
        (a.e.tenant, subject, uuid4()))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    with running_server(a.e, tmp_path, identity, allowed_origins=[origin]) as server, \
         browser_page(server.base_url, port, entry='/tests/browser/long-run.html') as page:
        errors, posts = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: posts.append(request.url) if request.method == 'POST' else None)
        page.wait_for_function('typeof window.mountLongRunTest === "function"')
        page.evaluate('(input) => window.mountLongRunTest(input)', {
            'token': identity.token(), 'projectId': a.e.project, 'runId': a.run['runId'], 'maxTimeoutSeconds': 90,
        })
        expect(page.get_by_test_id('long-run-status-panel')).to_be_visible()
        expect(page.get_by_test_id('long-run-remaining')).not_to_contain_text('미확인')
        expect(page.get_by_test_id('long-run-last-confirmed')).not_to_have_text('미확인')
        page.get_by_role('button', name='재배포 전 긴 작업 상태 조회', exact=True).click()
        expect(page.get_by_test_id('long-run-gate-active')).to_contain_text('1건')
        expect(page.get_by_test_id('long-run-gate-closed')).to_contain_text('열려 있음')
        timeout = page.get_by_label('최대 실행 시간 (초)', exact=True)
        expect(timeout).to_have_attribute('max', '90')
        timeout.fill('60')
        expect(timeout).to_have_value('60')

        page.evaluate("window.dispatchEvent(new Event('offline'))")
        expect(page.get_by_test_id('long-run-reconnect-notice')).to_contain_text('새로 만들지 않고')
        page.evaluate("window.dispatchEvent(new Event('online'))")
        expect(page.get_by_test_id('long-run-reconnect-notice')).to_contain_text('같은 작업에 다시 연결')
        assert posts == []

        page.get_by_role('button', name='⛔ Run 취소 (S04)', exact=True).click()
        page.get_by_role('button', name='즉시 취소 실행', exact=True).click()
        expect(page.get_by_test_id('long-run-stop-notice')).to_contain_text('취소를 요청했고 장비 정지를 확인하는 중')
        expect(page.get_by_test_id('long-run-stop-notice')).not_to_contain_text('사용자가 작업을 취소했습니다')
        assert sum(url.endswith('/cancel') for url in posts) == 1

        a.fake.stop(a.command['commandId'], 'cancelled', reason='cancelled', code=137)
        assert poll(a) == 'stopped'
        expect(page.get_by_test_id('long-run-stop-notice')).to_contain_text('사용자가 작업을 취소했습니다')
        expect(page.get_by_test_id('long-run-connection')).to_have_text('종료됨')

        own(a, 'UPDATE inv.nodes SET heartbeat_at=clock_timestamp()')
        b = second_run(a)
        running(b)
        page.evaluate('(input) => window.mountLongRunTest(input)', {
            'token': identity.token(), 'projectId': b.e.project, 'runId': b.run['runId'], 'maxTimeoutSeconds': 90,
        })
        expect(page.get_by_test_id('long-run-status-panel')).to_be_visible()
        expect(page.get_by_test_id('long-run-stop-notice')).to_have_count(0)
        expect(page.get_by_test_id('long-run-connection')).to_have_text('제어 서버와 장비 연결됨')

        b.fake.stop(b.command['commandId'], 'total_limit', reason='timeout', code=124)
        assert poll(b) == 'stopped'
        expect(page.get_by_test_id('long-run-stop-notice')).to_contain_text('실패 이유: 시간 제한')

        # A server without long runs: the maximum is announced before the start and named at the end.
        # The test has no agent, so it sends the heartbeats a live machine would have sent by now.
        own(a, 'UPDATE inv.nodes SET heartbeat_at=clock_timestamp()')
        c = second_run(a, 3)
        c.leases = a.e.leases.reserve(
            a.e.tenant, a.e.project, c.run['runId'], [Allocation(a.e.resource, 1), Allocation(a.memory, 1)],
            key='leases-3', ttl_seconds=60)
        c.profile = replace(a.profile, renewable=False, max_timeout_seconds=30)
        c.gateway = ToolGateway(a.e.db, c.profile)
        started(c)
        page.evaluate('(input) => window.mountLongRunTest(input)', {
            'token': identity.token(), 'projectId': c.e.project, 'runId': c.run['runId'],
            'maxTimeoutSeconds': 15, 'renewable': False,
        })
        expect(page.get_by_test_id('run-time-limit')).to_contain_text('최대 실행 시간은 15초')
        expect(page.get_by_test_id('run-time-limit')).to_contain_text('긴 작업을 할 수 없는 설정')
        timeout.fill('16')
        expect(page.get_by_test_id('long-run-timeout-error')).to_contain_text('최대 15초까지만')
        timeout.fill('15')
        expect(page.get_by_test_id('long-run-timeout-error')).to_have_count(0)
        expect(page.get_by_test_id('run-time-limit-notice')).to_have_count(0)
        NodeReceiptStore(a.e.db).record(a.node, failed_receipt(c, reason='timeout', exitCode=137))
        assert OutputIngestion(a.e.db, None).once(a.e.tenant) == 'failed'
        expect(page.get_by_test_id('run-time-limit-notice')).to_contain_text('실패 이유: 시간 제한')
        # The receipt stands without an output file.
        expect(page.get_by_test_id('run-stop-receipt')).to_have_text(
            '종료 코드 137 · 프로세스 시작됨 · 멈춘 이유: 시간 제한 · 결과 파일 없음')
        expect(page.get_by_test_id('long-run-status-panel')).to_have_count(0)

        own(a, 'UPDATE inv.nodes SET heartbeat_at=clock_timestamp()')
        d = second_run(a, 4)
        running(d)
        page.evaluate('(input) => window.mountLongRunTest(input)', {
            'token': identity.token(), 'projectId': d.e.project, 'runId': d.run['runId'], 'maxTimeoutSeconds': 90,
        })
        expect(page.get_by_test_id('long-run-status-panel')).to_be_visible()

        own(a, """UPDATE inv.project_grants SET enabled=false
            WHERE tenant_id=%s AND project_id=%s AND subject_id=%s""", (a.e.tenant, a.e.project, subject))
        expect(page.get_by_test_id('run-result-error')).to_have_text('볼 권한이 없습니다. 이전에 읽은 내용은 표시하지 않습니다.')
        expect(page.get_by_test_id('long-run-status-panel')).to_have_count(0)
        expect(page.get_by_role('button', name='⛔ Run 취소 (S04)', exact=True)).to_have_count(0)
        assert not errors


def test_actual_browser_distinguishes_kill_switch_from_user_cancellation(  # noqa: F811
        long, tmp_path):
    from playwright.sync_api import expect

    a = running(long)
    identity = jwt_fixture(tmp_path, a.e.tenant)
    subject = identity.subject('requester')
    own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
        VALUES(%s,%s,%s,true,true) ON CONFLICT(tenant_id,project_id,subject_id)
        DO UPDATE SET enabled=true,can_request=true,can_approve=true""", (a.e.tenant, a.e.project, subject))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    with running_server(a.e, tmp_path, identity, allowed_origins=[origin]) as server, \
         browser_page(server.base_url, port, entry='/tests/browser/long-run.html') as page:
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.wait_for_function('typeof window.mountLongRunTest === "function"')
        page.evaluate('(input) => window.mountLongRunTest(input)', {
            'token': identity.token(), 'projectId': a.e.project, 'runId': a.run['runId'], 'maxTimeoutSeconds': 90,
        })
        expect(page.get_by_test_id('long-run-status-panel')).to_be_visible()
        own(a, "UPDATE inv.tenant_controls SET kill_switch=true")
        assert ContainmentReconciler(a.e.db).once(a.e.tenant) == 'cancelled'
        expect(page.get_by_test_id('long-run-stop-notice')).to_contain_text('운영자의 비상 정지가 요청되어 장비 정지를 확인하는 중')
        expect(page.get_by_test_id('long-run-stop-notice')).not_to_contain_text('사용자가 작업을 취소')

        a.fake.stop(a.command['commandId'], 'cancelled', reason='cancelled', code=137)
        assert poll(a) == 'stopped'
        expect(page.get_by_test_id('long-run-stop-notice')).to_contain_text('운영자의 비상 정지로 작업이 종료되었습니다')
        expect(page.get_by_test_id('long-run-stop-notice')).not_to_contain_text('사용자가 작업을 취소')
        expect(page.get_by_test_id('long-run-connection')).to_have_text('종료됨')
        assert not errors


def test_actual_browser_tells_a_cancelled_record_from_the_confirmed_stop(long, tmp_path):  # noqa: F811
    from playwright.sync_api import expect

    a = long
    c = second_run(a)
    c.leases = a.e.leases.reserve(
        a.e.tenant, a.e.project, c.run['runId'], [Allocation(a.e.resource, 1), Allocation(a.memory, 1)],
        key='leases-2', ttl_seconds=60)
    c.profile = replace(a.profile, renewable=False, max_timeout_seconds=30)
    c.gateway = ToolGateway(a.e.db, c.profile)
    started(c)
    identity = jwt_fixture(tmp_path, a.e.tenant)
    own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
        VALUES(%s,%s,%s,true,true) ON CONFLICT(tenant_id,project_id,subject_id)
        DO UPDATE SET enabled=true,can_request=true,can_approve=true""",
        (a.e.tenant, a.e.project, identity.subject('requester')))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    with running_server(a.e, tmp_path, identity, allowed_origins=[origin]) as server, \
         browser_page(server.base_url, port, entry='/tests/browser/long-run.html') as page:
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.wait_for_function('typeof window.mountLongRunTest === "function"')
        page.evaluate('(input) => window.mountLongRunTest(input)', {
            'token': identity.token(), 'projectId': c.e.project, 'runId': c.run['runId'],
            'maxTimeoutSeconds': 30, 'renewable': False,
        })
        badge, stop = page.get_by_test_id('run-detail-status-badge'), page.get_by_test_id('run-stop-confirmation')
        expect(badge).to_have_text('RUNNING')
        expect(stop).to_have_count(0)
        own(a, "UPDATE inv.tenant_controls SET kill_switch=true")
        reconciler = ContainmentReconciler(a.e.db)
        while reconciler.once(a.e.tenant) != 'idle':
            pass
        # The record is closed while the Node has not answered yet.
        expect(badge).to_have_text('CANCELLED', timeout=10_000)
        expect(stop).to_have_text('정지 확인 중')
        expect(page.get_by_test_id('run-stop-confirmation-note')).to_contain_text('실제로 멈췄는지는 아직 확인되지 않았습니다')
        NodeReceiptStore(a.e.db).record(a.node, failed_receipt(c, reason='cancelled', exitCode=137))
        # Without a reload: the page keeps reading until the receipt is there.
        expect(stop).to_have_text('정지 확인됨', timeout=15_000)
        expect(badge).to_have_text('CANCELLED')
        expect(page.get_by_test_id('run-stop-confirmation-note')).to_have_count(0)
        expect(page.get_by_test_id('run-stop-receipt')).to_contain_text('종료 코드 137 · 프로세스 시작됨 · 멈춘 이유: 취소')
        assert not errors


def test_actual_browser_keeps_started_work_running_through_a_drain(long, tmp_path):  # noqa: F811
    from playwright.sync_api import expect

    a = running(long)
    identity = jwt_fixture(tmp_path, a.e.tenant)
    subject = identity.subject('requester')
    own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
        VALUES(%s,%s,%s,true,true) ON CONFLICT(tenant_id,project_id,subject_id)
        DO UPDATE SET enabled=true,can_request=true,can_approve=true""", (a.e.tenant, a.e.project, subject))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    with running_server(a.e, tmp_path, identity, allowed_origins=[origin]) as server, \
         browser_page(server.base_url, port, entry='/tests/browser/long-run.html') as page:
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.wait_for_function('typeof window.mountLongRunTest === "function"')
        page.evaluate('(input) => window.mountLongRunTest(input)', {
            'token': identity.token(), 'projectId': a.e.project, 'runId': a.run['runId'], 'maxTimeoutSeconds': 90,
        })
        expect(page.get_by_test_id('long-run-status-panel')).to_be_visible()
        own(a, "UPDATE inv.nodes SET status='draining'")
        # A drain takes no new work but leaves started work running (test_long_runs_real_pg).
        assert ContainmentReconciler(a.e.db).once(a.e.tenant) == 'idle'
        assert a.e.runs.get(a.e.tenant, a.run['runId'])['state'] == 'running'
        for _ in range(2):  # The first answer may have been read before the drain.
            with page.expect_response(lambda r: r.url.endswith('/result') and r.status == 200):
                pass
        expect(page.get_by_test_id('long-run-connection')).to_have_text('제어 서버와 장비 연결됨')
        expect(page.get_by_test_id('long-run-stop-notice')).to_have_count(0)
        assert not errors


def revoke_and_quarantine(a):
    with psycopg.connect(a.e.owner) as conn:
        begin(conn, a.e)
        revoke_channel(conn, a.node, expected_version=1)
        conn.execute("UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s AND node_id=%s",
                     (a.e.tenant, a.e.node))


def record_unknown(a):
    """The maintenance step itself. It yields to a page that is reading the Run, so ask again."""
    for _ in range(50):
        try:
            with psycopg.connect(a.e.owner) as conn:
                args = begin(conn, a.e)
                digest = unknown.snapshot(*args)
                unknown.close_work(*args, digest)
                return digest
        except psycopg.errors.LockNotAvailable:
            time.sleep(0.1)
    pytest.fail('The Run stayed locked')


@pytest.mark.parametrize('before', ['cancelled', 'failed', 'unrenewed'])
def test_actual_browser_shows_the_unknown_outcome_of_a_revoked_node(long, tmp_path, before):  # noqa: F811
    from playwright.sync_api import expect

    a = long
    if before == 'unrenewed':
        queued(a)  # The execution is fixed, and its first permission to run is not issued yet.
        assert (session(a)['last_sequence'], session(a)['last_not_after']) == (0, None)
    else:
        running(a)
    identity = jwt_fixture(tmp_path, a.e.tenant)
    own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
        VALUES(%s,%s,%s,true,true) ON CONFLICT(tenant_id,project_id,subject_id)
        DO UPDATE SET enabled=true,can_request=true,can_approve=true""",
        (a.e.tenant, a.e.project, identity.subject('requester')))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    with running_server(a.e, tmp_path, identity, allowed_origins=[origin]) as server, \
         browser_page(server.base_url, port, entry='/tests/browser/long-run.html') as page:
        errors, reads = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda r: reads.append(r.url) if r.url.endswith('/result') else None)
        page.wait_for_function('typeof window.mountLongRunTest === "function"')
        view = {'token': identity.token(), 'projectId': a.e.project, 'runId': a.run['runId'], 'maxTimeoutSeconds': 90}

        def served():
            response = server.get(f"/v1/projects/{a.e.project}/runs/{a.run['runId']}/result",
                                  headers={'Authorization': f'Bearer {identity.token()}'})
            assert response.status_code == 200
            return response.json()

        page.evaluate('(input) => window.mountLongRunTest(input)', view)
        badge, stop = page.get_by_test_id('run-detail-status-badge'), page.get_by_test_id('run-stop-confirmation')
        expect(page.get_by_test_id('long-run-status-panel')).to_be_visible()
        expect(stop).to_have_count(0)
        if before == 'cancelled':
            page.get_by_role('button', name='⛔ Run 취소 (S04)', exact=True).click()
            page.get_by_role('button', name='즉시 취소 실행', exact=True).click()
        revoke_and_quarantine(a)
        if before == 'failed':
            age(a, 11)
            assert sweep(a) == []
        if before != 'unrenewed':
            # Closed by its own cause. Nothing says yet that the outcome is unknown.
            expect(badge).to_have_text(before.upper(), timeout=15_000)
            expect(stop).to_have_text('정지 확인 중')
            # Two people sign after the revocation; by then the last permission to run is over.
            age(a, session(a)['lease_window_seconds'])
        first = served()
        assert 'outcomeUnknownEvidence' not in first

        digest = record_unknown(a)
        expect(stop).to_have_text('정지 확인 못 함', timeout=15_000)
        expect(badge).to_have_text('CANCELLED' if before == 'cancelled' else 'FAILED')
        expect(page.get_by_test_id('run-stop-confirmation-note')).to_contain_text(
            '실제로는 끝났을 수 있으며, 자동으로 다시 실행하지 않습니다')
        result = served()
        assert result['stopReceipt'] is None and result['resourceReleasePending']
        assert result['longRun']['connectionState'] == 'lost'
        if before == 'unrenewed':
            assert result['longRun']['totalNotAfter'] is None
            assert result['evidence']['action'] == unknown.ACTION
            assert 'outcomeUnknownEvidence' not in result
        else:
            assert result['state'] == before
            # The first record stays as it was; the later one is given beside it.
            assert result['evidence'] == first['evidence']
            assert (result['evidence'] or {}).get('action') != unknown.ACTION
            assert result['outcomeUnknownEvidence']['action'] == unknown.ACTION
            assert result['outcomeUnknownEvidence']['policyDecisionId'] == digest
        expect(page.get_by_test_id('long-run-connection')).to_have_text('제어 서버와 장비 연결 끊김')
        # An open observation is read every two seconds, a missing receipt every five.
        count = len(reads)
        page.wait_for_timeout(12_000)
        assert len(reads) == count
        expect(stop).to_have_text('정지 확인 못 함')

        page.evaluate('(input) => window.mountLongRunTest(input)', {**view, 'evidence': True})
        expect(page.get_by_text('실제로는 끝났을 수 있으며').first).to_be_visible()
        assert not errors
