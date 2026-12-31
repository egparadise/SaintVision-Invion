"""What no screen test had covered yet: the real portal, configured server and PostgreSQL.

Nothing is intercepted. The Node is a database record and a fake transport: no device is contacted.
"""
from contextlib import contextmanager
import json
import socket
from types import SimpleNamespace

import psycopg
import pytest

from inv.node_channels import node_uri, provision_channel, revoke_channel
from inv.tooling import NodePrincipal
from pki_support import authority, issue
from saintvision.ids import new_id as business_id
from test_admin_containment_browser import (
    approval_status, ask, execute, node_status, open_approval, portal, progress, row, vote)
from test_approval_browser import browser_page, pytestmark  # noqa: F401
from test_approvals import approval  # noqa: F401
from test_configured_server import running_server
from test_control_api import api  # noqa: F401
from test_dispatch_queue import queued
from test_long_run_browser import record_unknown, revoke_and_quarantine
from test_long_runs_real_pg import age, assign, long, own, poll, running, second_run, session, sweep  # noqa: F401
from test_node_catalogue_integration import observe
from test_quarantine_clear import fresh_observation
from test_regular_renewal_fence import scope
from test_server_container import business_login  # noqa: F401
from test_studio_browser import studio_business, synthetic_idp  # noqa: F401
from test_tool_admission import gateway  # noqa: F401


@contextmanager
def signed_in(a, tmp_path):
    """The requester in the whole portal."""
    assign(a, a.e.project)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    identity = SimpleNamespace(token=lambda _subject, claims=None: a.jwt.token('requester', claims=claims))
    with synthetic_idp(identity, origin) as (config, _), \
         running_server(a.e, tmp_path, a.jwt, allowed_origins=[origin], business=True) as server, \
         browser_page(server.base_url, port, entry='/studio', config=config) as page:
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        with page.expect_response(lambda r: r.url.endswith('/v1/session')) as shown:
            page.get_by_role('button', name='조직 계정으로 로그인').click()
        assert shown.value.status == 200
        yield page
        assert not errors


def alive(a):
    """The report a live agent would have sent by now."""
    own(a, 'UPDATE inv.nodes SET heartbeat_at=clock_timestamp()')


def open_run(page, a):
    page.get_by_test_id('header-tab-runs').click()
    page.get_by_test_id(f"run-select-btn-{a.run['runId']}").click(timeout=20_000)


def open_in_studio(page, a):
    from playwright.sync_api import expect
    open_run(page, a)
    page.get_by_role('button', name='Developer Studio에서 열기').click()
    expect(page.get_by_test_id('studio-stepper-step-4')).to_have_attribute('aria-selected', 'true')


def test_the_place_of_a_cancelled_run_is_given_back_only_after_its_stop(studio_business, long, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = running(long)
    b = second_run(a)
    alive(a)
    queued(b)
    assert a.worker.once(a.e.tenant, command_id=b.command['commandId']) == 'progress'
    with signed_in(a, tmp_path) as page:
        slots = page.get_by_test_id(f'node-slots-{a.e.node}')
        page.get_by_test_id('header-tab-nodes').click()
        expect(slots).to_contain_text('동시 실행 한도 2 · 이 프로젝트가 쓰는 자리 2', timeout=15_000)
        open_run(page, a)
        page.get_by_role('button', name='⛔ Run 취소 (S04)', exact=True).click()
        with page.expect_response(lambda r: r.url.endswith('/cancel')) as cancelled:
            page.get_by_role('button', name='즉시 취소 실행', exact=True).click()
        assert cancelled.value.status == 200, cancelled.value.text()
        # The Run is closed, and its process may still be running: the place stays taken.
        page.get_by_role('button', name='Developer Studio에서 열기').click()
        stop = page.get_by_test_id('studio-stop-confirmation')
        expect(stop).to_have_text('정지 확인 중', timeout=15_000)
        expect(page.get_by_test_id('studio-stop-confirmation-note')).to_contain_text(
            '실제로 멈췄는지는 아직 확인되지 않았습니다')
        page.get_by_test_id('header-tab-nodes').click()
        for _ in range(2):  # The first answer may have been read before the cancellation.
            with page.expect_response(lambda r: r.url.endswith('/node-slots') and r.status == 200):
                pass
        expect(slots).to_contain_text('이 프로젝트가 쓰는 자리 2')

        a.fake.stop(a.command['commandId'], 'cancelled', reason='cancelled', code=137)
        assert poll(a, command_id=a.command['commandId']) == 'stopped'
        # Without a reload.
        expect(slots).to_contain_text('동시 실행 한도 2 · 이 프로젝트가 쓰는 자리 1', timeout=15_000)
        page.get_by_test_id('header-tab-studio').click()
        expect(stop).to_have_text('정지 확인됨', timeout=15_000)
        expect(page.get_by_test_id('studio-stop-confirmation-note')).to_have_count(0)


def test_studio_shows_the_unknown_outcome_of_a_revoked_node(studio_business, long, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = running(long)
    with signed_in(a, tmp_path) as page:
        open_in_studio(page, a)
        stop = page.get_by_test_id('studio-stop-confirmation')
        expect(page.get_by_test_id('studio-execution-status-badge')).to_have_text('RUNNING', timeout=15_000)
        expect(stop).to_have_count(0)
        revoke_and_quarantine(a)
        age(a, 11)
        assert sweep(a) == []
        expect(page.get_by_test_id('studio-execution-status-badge')).to_have_text('FAILED', timeout=20_000)
        expect(stop).to_have_text('정지 확인 중')
        age(a, session(a)['lease_window_seconds'])
        record_unknown(a)
        expect(stop).to_have_text('정지 확인 못 함', timeout=15_000)
        expect(page.get_by_test_id('studio-stop-confirmation-note')).to_contain_text(
            '실제로는 끝났을 수 있으며, 자동으로 다시 실행하지 않습니다')
        expect(page.get_by_text('정지 영수증을 받을 수 없음')).to_be_visible()


def test_a_waiting_start_names_a_passed_deadline_and_a_renewal(studio_business, long, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = long
    with signed_in(a, tmp_path) as page:
        b = second_run(a)
        alive(a)
        queued(b)  # No delivery worker runs here, so the start keeps waiting.
        open_in_studio(page, b)
        why = page.get_by_test_id('studio-wait-reason')
        expect(why).to_have_attribute('data-reason', 'no_recorded_blocker', timeout=15_000)
        expect(why).to_contain_text('시작 기한은')
        # The claim is good for about twenty seconds. The page is not reloaded.
        expect(why).to_have_attribute('data-reason', 'start_deadline_passed', timeout=40_000)
        expect(why).to_contain_text('시작 기한이 지났습니다. 이 실행은 시작하지 않습니다.')
        expect(why).not_to_contain_text('그때까지')

        # A renewal of the Node's certificate holds every start back, and is named first.
        renewal, _ = scope(a.e, prior_version=1)
        assert renewal.hold() == 'waiting'
        expect(why).to_have_attribute('data-reason', 'node_renewal', timeout=15_000)
        expect(why).to_contain_text('이 노드의 정기 갱신 절차가 끝나지 않아 새 실행을 보내지 않습니다.')
        open_run(page, b)
        expect(page.get_by_test_id('run-wait-reason')).to_have_attribute('data-reason', 'node_renewal', timeout=15_000)


def provisioned(a, *, revoked=False):
    node = NodePrincipal(a.e.tenant, a.e.node)
    certificate = issue(authority(), node_uri(node, a.e.epoch), server=True)
    with psycopg.connect(a.e.owner) as conn:
        provision_channel(conn, node, epoch=a.e.epoch, endpoint='https://127.0.0.1:8443',
                          certificate_der=certificate.der, expected_version=0)
        if revoked:
            revoke_channel(conn, node, expected_version=1)
    return node, certificate


def test_people_quarantine_a_node_whose_certificate_is_already_revoked(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = studio_business
    _, certificate = provisioned(a, revoked=True)
    with portal(a, tmp_path) as sign_in:
        requester, alice, bob = (sign_in(name) for name in ('requester', 'alice', 'bob'))
        requester.get_by_test_id('containment-operation').select_option('quarantine')
        requester.get_by_test_id('containment-node').select_option(a.e.node)
        source = requester.get_by_test_id('quarantine-source')
        expect(source).to_have_attribute('data-mode', 'already-revoked', timeout=15_000)
        expect(source).to_contain_text('이미 폐기함 (연결 꺼짐)')
        expect(requester.get_by_test_id('quarantine-certificate')).to_have_text(certificate.fingerprint)
        expect(requester.get_by_test_id('quarantine-channel-version')).to_have_text('2')
        expect(requester.get_by_test_id('quarantine-revoked-at')).to_be_visible()
        expect(requester.get_by_test_id('containment-propose')).to_be_disabled()
        quarantine = ask(requester, 'quarantine', a.e.node)
        open_approval(alice, quarantine)
        expect(alice.get_by_test_id('containment-review')).to_contain_text('이미 폐기함 (')
        expect(alice.get_by_test_id('containment-stop')).to_have_text('요청자가 적은 값: 멈춤을 확인하지 못함')
        vote(alice, quarantine)
        vote(bob, quarantine)
        execute(requester, '/quarantine', 202)
        expect(requester.get_by_test_id('quarantine-receipt')).to_contain_text('멈춤 확인: 멈춤을 확인하지 못함')
        progress(requester, 'done')
        assert node_status(a) == 'quarantined' and approval_status(a, quarantine) == 'consumed'
        assert row(a, 'SELECT enabled FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s',
                   a.e.tenant, a.e.node)[0] is False

        # As the screen says: a revoked certificate is not released by a resume.
        resume = ask(requester, 'resume', a.e.node)
        vote(alice, resume)
        vote(bob, resume)
        fresh_observation(a)
        execute(requester, '/resume', 409)
        expect(requester.get_by_test_id('containment-error')).to_be_visible()
        assert node_status(a) == 'quarantined'


def test_the_pool_and_release_lists_show_what_the_server_recorded(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect
    a = studio_business
    node, _ = provisioned(a)
    observe(a.e, node)
    pools = {name: business_id('pool') for name in ('gap-first', 'gap-second')}
    releases = {version: business_id('release') for version in ('gap-1', 'gap-2')}
    with psycopg.connect(a.e.owner) as conn:
        user = conn.execute('SELECT user_id FROM inv.business_subjects WHERE tenant_id=%s AND subject_id=%s',
                            (a.e.tenant, a.jwt.subject('requester'))).fetchone()[0]
        for name, pool in pools.items():
            conn.execute('INSERT INTO public.resource_pools(tenant_id,pool_id,project_id,name,created_by_user_id)'
                         ' VALUES(%s,%s,%s,%s,%s)', (a.e.tenant, pool, a.e.project, name, user))
        conn.execute('INSERT INTO public.resource_pool_members(tenant_id,pool_id,node_id,added_by_user_id)'
                     ' VALUES(%s,%s,%s,%s)', (a.e.tenant, pools['gap-first'], a.e.node, user))
        for number, (version, release) in enumerate(releases.items(), 1):
            conn.execute('INSERT INTO public.release_manifests(release_id,tenant_id,version,components,component_count,'
                         'manifest_sha256,created_by_user_id) VALUES(%s,%s,%s,%s::jsonb,1,%s,%s)',
                         (release, a.e.tenant, version, json.dumps(
                             [{'name': 'part-' + version, 'kind': 'service', 'digest': str(number) * 64}]),
                          str(number + 2) * 64, user))
    with signed_in(a, tmp_path) as page:
        with page.expect_response(lambda r: r.url.endswith('/v1/pools')) as listed:
            page.get_by_test_id('header-tab-placement').click()
        assert listed.value.status == 200, listed.value.text()
        assert {item['poolId'] for item in listed.value.json()['items']} == set(pools.values())
        expect(page.get_by_role('button', name='gap-first (1 노드)')).to_be_visible()
        for name, members in (('gap-second', 0), ('gap-first', 1)):
            with page.expect_response(lambda r: r.url.endswith(f'/v1/pools/{pools[name]}/capacity')) as read:
                page.get_by_role('button', name=f'{name} ({members} 노드)').click()
            assert read.value.status == 200, read.value.text()
            found = read.value.json()
            print('CAPACITY', name, found['activeMemberCount'], found['spareNow'], found['totalOffered'], flush=True)
            expect(page.get_by_text(f"활성 멤버: {found['activeMemberCount']}/{members} 노드")).to_be_visible()

        with page.expect_response(lambda r: r.url.split('?')[0].endswith('/v1/release-manifests')) as listed:
            page.get_by_test_id('header-tab-deployment').click()
        assert listed.value.status == 200, listed.value.text()
        assert {item['releaseId'] for item in listed.value.json()['items']} == set(releases.values())
        expect(page.get_by_test_id('deployment-manifest-empty-state')).to_have_count(0)
        for number, (version, release) in enumerate(releases.items(), 1):
            page.get_by_test_id('deployment-release-selector').select_option(release)
            expect(page.get_by_test_id('server-release-version')).to_have_text(version)
            expect(page.get_by_test_id('server-release-id')).to_have_text(release)
            expect(page.get_by_test_id('server-manifest-sha')).to_contain_text(str(number + 2) * 64)
            expect(page.get_by_test_id('server-components-list')).to_contain_text('part-' + version)
            expect(page.get_by_test_id('server-acceptances-empty')).to_be_visible()
