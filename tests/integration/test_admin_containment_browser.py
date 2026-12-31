"""Operator containment through the real portal: Chromium, configured server and PostgreSQL.

Nothing is intercepted. Each person signs in through the synthetic OAuth server in a separate
browser context. The kernel requires two approvers besides the requester, so three people act.
The Node is a database record: no device is contacted.
"""
from contextlib import contextmanager
import re
import json
import os
import socket
from types import SimpleNamespace

import psycopg
import pytest

from inv.containment import ContainmentReconciler
from inv.leases import Allocation
from saintvision.ids import new_id as business_id
from test_approval_browser import ROOT, browser_page
from test_approvals import approval  # noqa: F401
from test_configured_server import running_server
from test_containment import change, operators
from test_control_api import api  # noqa: F401
from test_node_catalogue_integration import observe
from test_quarantine_clear import fresh_observation
from test_server_container import business_login  # noqa: F401
from test_studio_browser import studio_business, synthetic_idp  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(
    os.getenv('INV_BROWSER_TEST') != '1', reason='Explicit browser acceptance lane required',
)]

def row(a, statement, *parameters):
    with psycopg.connect(a.e.owner) as conn:
        return conn.execute(statement, parameters).fetchone()


def approval_status(a, approval_id):
    return row(a, 'SELECT status FROM inv.containment_approvals WHERE tenant_id=%s AND approval_id=%s',
               a.e.tenant, approval_id)[0]


def node_status(a):
    return row(a, 'SELECT status FROM inv.nodes WHERE tenant_id=%s AND node_id=%s', a.e.tenant, a.e.node)[0]


@contextmanager
def portal(a, tmp_path, *, provisioned=False):
    """Yield ``sign_in(actor)``; every call is a new browser context and a full login."""
    from playwright.sync_api import expect
    if not provisioned:
        operators(a)
        with psycopg.connect(a.e.owner) as conn:
            # The requester may also approve, so a refusal of their own vote is about identity.
            conn.execute('UPDATE inv.operator_grants SET can_contain=true,can_resume=true,can_approve=true'
                         ' WHERE tenant_id=%s AND subject_id=%s', (a.e.tenant, a.people['requester'].subject_id))
            conn.execute('UPDATE inv.operator_grants SET can_approve=true WHERE tenant_id=%s AND subject_id=%s',
                         (a.e.tenant, a.people['bob'].subject_id))
    with psycopg.connect(a.e.owner) as conn:
        # The portal lists only Nodes assigned to the project.
        conn.execute('INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(%s,%s,%s)'
                     ' ON CONFLICT DO NOTHING', (a.e.tenant, a.e.project, a.e.node))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    who = {}
    identity = SimpleNamespace(token=lambda _subject, claims=None: a.jwt.token(who['actor'], claims=claims))
    with synthetic_idp(identity, origin) as (config, _), \
         running_server(a.e, tmp_path, a.jwt, allowed_origins=[origin], business=True) as server, \
         browser_page(server.base_url, port, entry='/studio', config=config) as first:
        browser, errors = first.context.browser, []

        def sign_in(actor):
            who['actor'] = actor
            page = browser.new_context(viewport={'width': 1600, 'height': 1200}).new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.add_init_script('window.__SAINTVISION_CONFIG__ = ' + json.dumps(config))
            page.goto(origin + '/studio')
            with page.expect_response(lambda r: r.url.endswith('/v1/session')) as session:
                page.get_by_role('button', name='조직 계정으로 로그인').click()
            assert session.value.json()['subjectId'] == a.jwt.subject(actor)
            page.get_by_role('button', name='보안·감사 (S08)', exact=True).click()
            expect(page.get_by_test_id('containment-approval-panel')).to_be_visible()
            return page

        sign_in.base_url = str(server.base_url).rstrip("/")
        yield sign_in
        assert not errors


def ask(page, operation, node=None, interval='stop-not-confirmed'):
    from playwright.sync_api import expect
    page.get_by_test_id('containment-operation').select_option(operation)
    if node:
        page.get_by_test_id('containment-node').select_option(node)
    if operation == 'quarantine':
        page.get_by_test_id('quarantine-interval').select_option(interval)
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/containment-approvals')) as response:
        page.get_by_test_id('containment-propose').click()
    assert response.value.status == 201, response.value.text()
    # The previous request stays on screen until the page has drawn the new one.
    approval_id = response.value.json()['approvalId']
    expect(page.get_by_test_id('containment-approval-id')).to_have_text(approval_id)
    return approval_id


def open_approval(page, approval_id):
    page.get_by_test_id('containment-lookup-id').fill(approval_id)
    page.get_by_test_id('containment-lookup').click()


def pick(page, approval_id):
    """An approver finds the request in the server's list; nobody passes a number along."""
    page.get_by_test_id(f'containment-open-{approval_id}').click(timeout=15_000)


def vote(page, approval_id, decision='approve'):
    pick(page, approval_id)
    page.get_by_test_id('containment-challenge').click()
    with page.expect_response(lambda r: r.url.endswith('/decision')) as response:
        page.get_by_test_id(f'containment-{decision}').click()
    assert response.value.status == 200, response.value.text()


def execute(page, suffix, status):
    button = page.get_by_test_id('containment-execute')
    button.wait_for()  # The requester's page notices the second vote by itself.
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith(suffix)) as response:
        button.click()
    assert response.value.status == status, response.value.text()


def progress(page, state):
    from playwright.sync_api import expect
    expect(page.get_by_test_id('containment-progress')).to_have_attribute('data-state', state, timeout=15_000)


def test_people_request_approve_and_execute_every_control(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = studio_business
    with portal(a, tmp_path) as sign_in:
        requester, alice, bob = (sign_in(name) for name in ('requester', 'alice', 'bob'))

        # Drain with a reservation still held: accepted first, complete only after cleanup.
        a.e.leases.reserve(a.e.tenant, a.e.project, a.run['runId'], [Allocation(a.e.resource, 1)], key='held')
        drain = ask(requester, 'drain', a.e.node)
        expect(requester.get_by_test_id('containment-own-request')).to_be_visible()

        # A fresh login of the same person knows whose request it is and offers no vote,
        # and the server refuses one that is sent anyway.
        again = sign_in('requester')
        pick(again, drain)
        expect(again.get_by_test_id('containment-requester')).to_have_text('나')
        expect(again.get_by_test_id('containment-own-request')).to_be_visible()
        expect(again.get_by_test_id('containment-challenge')).to_have_count(0)
        refused = again.request.post(
            again.url.split('/studio')[0] + f'/v1/operations/containment-approvals/{drain}/challenge',
            data={}, headers=a.headers('requester'))
        assert refused.status == 403 and refused.json()['code'] == 'AUTH-0063'
        again.close()

        # Opening it by number still works.
        open_approval(alice, drain)
        expect(alice.get_by_test_id('containment-requester')).to_contain_text('사용자 (')
        expect(alice.get_by_test_id('containment-status')).to_contain_text('승인 0/2명')
        expect(alice.get_by_test_id('containment-target')).to_contain_text(a.e.node)
        expect(alice.get_by_test_id('containment-current-work')).to_contain_text('자원 점유 1건')
        expect(alice.get_by_test_id('containment-expiry')).to_contain_text('남음')
        vote(alice, drain)
        assert approval_status(a, drain) == 'pending'
        expect(alice.get_by_test_id('containment-decided')).to_be_visible()
        expect(requester.get_by_test_id('containment-status')).to_contain_text('승인 1/2명', timeout=15_000)
        expect(bob.get_by_test_id(f'containment-waiting-{drain}')).to_contain_text('승인 1/2명', timeout=15_000)
        vote(bob, drain)
        assert approval_status(a, drain) == 'approved' and node_status(a) == 'online'
        expect(bob.get_by_test_id(f'containment-waiting-{drain}')).to_have_count(0, timeout=15_000)

        execute(requester, '/drain', 202)
        expect(requester.get_by_test_id('admin-drain-error-banner')).to_have_count(0)
        progress(requester, 'accepted')
        assert node_status(a) == 'draining' and approval_status(a, drain) == 'consumed'
        assert ContainmentReconciler(a.e.db).once(a.e.tenant) == 'cancelled'
        progress(requester, 'done')

        # Resume is refused until the Node reports, then works with the same approval.
        resume = ask(requester, 'resume', a.e.node)
        vote(alice, resume)
        vote(bob, resume)
        execute(requester, '/resume', 409)
        expect(requester.get_by_test_id('containment-error')).to_contain_text('[NODE-0062 (409)]')
        assert approval_status(a, resume) == 'approved' and node_status(a) == 'draining'
        fresh_observation(a)
        execute(requester, '/resume', 200)
        progress(requester, 'done')
        assert node_status(a) == 'online'

        # Emergency stop with an unfinished Run, then clear.
        run = a.e.runs.create(a.e.tenant, a.e.project)
        for state in ('validated', 'planned'):
            run = a.e.runs.transition(a.e.tenant, run['runId'], state, expected_version=run['version'])
        kill = ask(requester, 'kill')
        vote(alice, kill)
        vote(bob, kill)
        execute(requester, '/kill-switch', 202)
        progress(requester, 'accepted')
        expect(requester.get_by_test_id('kill-switch-active-banner')).to_be_visible()
        assert ContainmentReconciler(a.e.db).once(a.e.tenant) == 'cancelled'
        progress(requester, 'done')
        clear = ask(requester, 'clear')
        vote(alice, clear)
        vote(bob, clear)
        execute(requester, '/kill-switch/clear', 200)
        expect(requester.get_by_test_id('kill-switch-active-banner')).to_have_count(0)
        assert row(a, 'SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s', a.e.tenant)[0] is False
        (ROOT / '.work').mkdir(exist_ok=True)
        requester.screenshot(path=str(ROOT / '.work/admin-containment-browser.png'), full_page=True)


def test_rejected_or_outdated_approval_cannot_be_used(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = studio_business
    with portal(a, tmp_path) as sign_in:
        requester, alice, bob = (sign_in(name) for name in ('requester', 'alice', 'bob'))
        rejected = ask(requester, 'kill')
        vote(alice, rejected, 'reject')
        assert approval_status(a, rejected) == 'rejected'
        expect(requester.get_by_test_id('containment-unusable')).to_contain_text('거절된 승인', timeout=15_000)
        expect(requester.get_by_test_id('containment-execute')).to_have_count(0)

        outdated = ask(requester, 'drain', a.e.node)
        vote(alice, outdated)
        vote(bob, outdated)
        requester.get_by_test_id('containment-execute').wait_for()
        posts = []
        requester.on('request', lambda r: posts.append(r.url) if r.method == 'POST' else None)
        # Another approved drain moves the control version first.
        assert change(a, 'drain')['control']['version'] == 1
        expect(requester.get_by_test_id('containment-unusable')).to_contain_text('대상 상태가 바뀌었습니다', timeout=15_000)
        expect(requester.get_by_test_id('containment-execute')).to_have_count(0)
        assert not posts and approval_status(a, outdated) == 'approved'


def answered_heartbeat(a):
    """A report the server counts as authenticated: written with the probe the Node answered."""
    fresh_observation(a)
    with psycopg.connect(a.e.owner) as conn:
        conn.execute('UPDATE inv.nodes SET probe_started_at=heartbeat_at WHERE tenant_id=%s AND node_id=%s',
                     (a.e.tenant, a.e.node))


def connected_without_work(a, page, node):
    """A replaced certificate awaits confirmation: the Node reports, but the server gives it no work."""
    from playwright.sync_api import expect
    reason = '인증서가 바뀐 뒤 확인이 끝나지 않음'
    pool = business_id('pool')
    with psycopg.connect(a.e.owner) as conn:
        user = conn.execute('SELECT user_id FROM inv.business_subjects WHERE tenant_id=%s AND subject_id=%s',
                            (a.e.tenant, a.jwt.subject('bob'))).fetchone()[0]
        conn.execute('INSERT INTO public.resource_pools(tenant_id,pool_id,project_id,name,created_by_user_id)'
                     ' VALUES(%s,%s,%s,%s,%s)', (a.e.tenant, pool, a.e.project, 'browser', user))
        conn.execute('INSERT INTO public.resource_pool_members(tenant_id,pool_id,node_id,added_by_user_id)'
                     ' VALUES(%s,%s,%s,%s)', (a.e.tenant, pool, a.e.node, user))
    page.get_by_role('button', name='Web Desktop').click()
    observe(a.e, node)
    with page.expect_response(lambda r: r.url.endswith('/v1/nodes/' + a.e.node)) as detail:
        page.get_by_role('tab', name='노드 상세').click()
    assert detail.value.json()['node']['status'] == 'lost'
    expect(page.get_by_test_id('node-detail-connection')).to_contain_text('연결됨 · 마지막 인증된', timeout=12_000)
    expect(page.get_by_test_id('node-detail-availability')).to_have_text('작업 배정: 지금은 안 됨 — ' + reason)
    page.get_by_role('tab', name='자원 풀').click()
    page.get_by_test_id("pool-id-input").fill(pool)
    expect(page.get_by_test_id('pool-excluded-nodes-notice')).to_contain_text(reason)


def test_people_quarantine_a_node_and_release_it(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    from inv.node_channels import node_uri, provision_channel
    from inv.tooling import NodePrincipal
    from pki_support import authority, issue
    a = studio_business
    node = NodePrincipal(a.e.tenant, a.e.node)
    certificate = issue(authority(), node_uri(node, a.e.epoch), server=True)
    with psycopg.connect(a.e.owner) as conn:
        provision_channel(conn, node, epoch=a.e.epoch, endpoint='https://127.0.0.1:8443',
                          certificate_der=certificate.der, expected_version=0)
    with portal(a, tmp_path) as sign_in:
        requester, alice, bob = (sign_in(name) for name in ('requester', 'alice', 'bob'))
        # A fresh report under the pinned channel counts as a connection; nothing before it did.
        expect(requester.get_by_text('클러스터: 0/1 Node 가동 중')).to_be_visible(timeout=15_000)
        assert observe(a.e, node)['status'] == 'online'  # The first report also links the business record.
        expect(requester.get_by_text('클러스터: 1/1 Node 가동 중')).to_be_visible(timeout=12_000)
        requester.get_by_role('button', name='Web Desktop').click()
        answered_heartbeat(a)
        expect(requester.get_by_test_id('desktop-node-connection')).to_have_text('기기 1대 중 1대 연결됨', timeout=12_000)
        # It stops counting once the report is older than the kernel accepts.
        expect(requester.get_by_test_id('desktop-node-connection')).to_have_text('기기 1대 중 0대 연결됨', timeout=30_000)
        requester.get_by_role('button', name='실행 또는 활성화: 보안 설정', exact=True).click()
        expect(requester.get_by_test_id('containment-propose')).to_be_enabled()
        requester.get_by_test_id('desktop-mode-switcher').click()
        expect(requester.get_by_test_id('containment-approval-panel')).to_be_visible()
        # The server fills the evidence in; nobody copies a fingerprint.
        requester.get_by_role('button', name='노드 Drain 통제 (ADR-054)', exact=True).click()
        requester.get_by_test_id(f'request-quarantine-btn-{a.e.node}').click()
        expect(requester.get_by_test_id('quarantine-certificate')).to_have_text(certificate.fingerprint)
        expect(requester.get_by_test_id('quarantine-channel-version')).to_have_text('1')
        # What is known about the stop has no default; a person states it before asking.
        expect(requester.get_by_test_id('quarantine-interval')).to_have_value('')
        expect(requester.get_by_test_id('containment-propose')).to_be_disabled()
        requester.get_by_test_id('quarantine-interval').select_option('stop-not-confirmed')
        # The certificate is replaced while the page is open: the old evidence is refused, then reread.
        certificate = issue(authority(), node_uri(node, a.e.epoch), server=True)
        with psycopg.connect(a.e.owner) as conn:
            provision_channel(conn, node, epoch=a.e.epoch, endpoint='https://127.0.0.1:8443',
                              certificate_der=certificate.der, expected_version=1)
        requester.get_by_test_id('containment-propose').click()
        expect(requester.get_by_test_id('containment-error')).to_contain_text('[AUTH-0063 (409)]')
        assert node_status(a) == 'online'
        assert row(a, 'SELECT count(*) FROM inv.containment_approvals WHERE tenant_id=%s', a.e.tenant)[0] == 0
        expect(requester.get_by_test_id('quarantine-certificate')).to_have_text(certificate.fingerprint)
        expect(requester.get_by_test_id('quarantine-channel-version')).to_have_text('2')
        quarantine = ask(requester, 'quarantine', a.e.node)
        pick(alice, quarantine)
        expect(alice.get_by_test_id('containment-review')).to_contain_text(certificate.fingerprint)
        expect(alice.get_by_test_id('containment-stop')).to_have_text('요청자가 적은 값: 멈춤을 확인하지 못함')
        vote(alice, quarantine)
        vote(bob, quarantine)
        execute(requester, '/quarantine', 202)
        expect(requester.get_by_test_id('quarantine-receipt')).to_contain_text('멈춤 확인: 멈춤을 확인하지 못함')
        progress(requester, 'done')
        assert node_status(a) == 'quarantined'
        # Someone who has not opened this Node's control still sees that it is quarantined.
        alice.get_by_role('button', name='노드 Drain 통제 (ADR-054)', exact=True).click()
        expect(alice.get_by_test_id(f'node-control-state-{a.e.node}')).to_contain_text('격리됨', timeout=15_000)
        alice.get_by_role('button', name='승인 요청·결정', exact=True).click()

        resume = ask(requester, 'resume', a.e.node)
        vote(alice, resume)
        vote(bob, resume)
        requester.get_by_test_id('containment-execute').wait_for()
        # A report under the replaced certificate does not release the Node; one under the current one does.
        fresh_observation(a)
        execute(requester, '/resume', 409)
        assert node_status(a) == 'quarantined' and approval_status(a, resume) == 'approved'
        with psycopg.connect(a.e.owner) as conn:
            conn.execute('UPDATE inv.node_resource_snapshots SET channel_version=2,received_at=clock_timestamp()'
                         ' WHERE tenant_id=%s AND node_id=%s', (a.e.tenant, a.e.node))
        execute(requester, '/resume', 200)
        assert node_status(a) == 'online'
        connected_without_work(a, bob, node)

        # The badge follows the same report age as the header, also before the server marks the silence.
        observe(a.e, node)
        alice.get_by_test_id('header-tab-nodes').click()
        badge = alice.get_by_test_id(f'node-status-badge-{a.e.node}')
        expect(badge).to_have_text('ONLINE', timeout=12_000)
        # No agent runs here, so the reports simply stop. Fifteen seconds later the Node is not connected.
        expect(badge).to_have_text('OFFLINE', timeout=30_000)
        expect(alice.locator('header')).to_contain_text('0/1')
        assert node_status(a) == 'online'
        # The drain tab judges the same silence, and the emergency stop says when it was read.
        alice.get_by_test_id('header-tab-admin').click()
        alice.get_by_role('button', name='노드 Drain 통제 (ADR-054)', exact=True).click()
        expect(alice.get_by_test_id(f'node-control-state-{a.e.node}')).to_have_text('오프라인', timeout=15_000)
        expect(alice.get_by_test_id('backend-kill-switch-status')).to_contain_text('INACTIVE')
        expect(alice.get_by_test_id('backend-kill-switch-status')).to_contain_text(re.compile(r'읽은 시각: .*\d'))


def test_installer_authority_in_portal(studio_business, tmp_path):  # noqa: F811
    from uuid import uuid4
    from playwright.sync_api import expect
    from test_operator_grants import cli

    a = studio_business
    cli(a, "requester", "can_contain", person=uuid4())
    cli(a, "requester", "resources.manage")
    for actor in ("alice", "bob"):
        cli(a, actor, "can_approve", person=uuid4())
    with portal(a, tmp_path, provisioned=True) as sign_in:
        requester, alice, bob = (sign_in(name) for name in ("requester", "alice", "bob"))
        discovery = sign_in.base_url + "/v1/discovery/candidates"
        assert requester.request.get(discovery, headers=a.headers()).status == 200
        cli(a, "requester", "resources.manage", revoke=True)
        assert requester.request.get(discovery, headers=a.headers()).status == 403
        drain = ask(requester, "drain", a.e.node)
        vote(alice, drain)
        vote(bob, drain)
        assert approval_status(a, drain) == "approved"
        cli(a, "alice", "can_approve", revoke=True)
        execute(requester, "/drain", 403)
        expect(requester.get_by_test_id("containment-error")).to_contain_text("AUTH-0062")
        assert approval_status(a, drain) == "approved" and node_status(a) == "online"
        assert row(a, "SELECT count(*) FROM inv.containment_votes WHERE approval_id=%s", drain)[0] == 2
