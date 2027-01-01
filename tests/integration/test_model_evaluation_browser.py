"""Evaluation, release and deployment conditions on the built screen, against the real server and PostgreSQL.

No evaluation tool is installed on the test machine and none is imitated, so no evaluation runs here. What is
checked is that a suite is really created and that the screen says beforehand what the server would refuse.
"""
import hashlib
import secrets
import socket

import psycopg
from test_approval_browser import pytestmark  # noqa: F401
from test_approvals import approval  # noqa: F401
from test_control_api import api  # noqa: F401
from test_server_container import business_login  # noqa: F401
from test_studio_browser import studio_business  # noqa: F401
from test_ui_gaps_browser import prod_bundle_page, running_business_server, synthetic_idp_for


def test_suite_creation_and_missing_conditions_before_the_buttons(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect

    a = studio_business
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    errors, posts = [], []
    suite, model = (f'{kind}-{secrets.token_hex(3)}' for kind in ('suite', 'model'))
    with running_business_server(a.e, tmp_path, a.jwt, allowed_origins=[f'http://127.0.0.1:{port}'],
                                 with_workspace_storage=True) as server, \
         synthetic_idp_for(a.jwt, f'http://127.0.0.1:{port}', actor='alice') as (config, _seen), \
         prod_bundle_page(server.base_url, port, entry='/studio', config=config) as (page, _proxy):
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: posts.append(request.url) if request.method == 'POST' else None)
        with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
            page.get_by_role('button', name='조직 계정으로 로그인').click()
        page.get_by_test_id('header-tab-mlops').click()

        with page.expect_response(lambda r: r.url.endswith('/v1/adapters')) as tools:
            page.get_by_test_id('tab-eval-run').click()
        assert tools.value.status == 200
        assert not any(row['installed'] for row in tools.value.json()['adapters'])
        expect(page.get_by_test_id('eval-suite-list-empty')).to_be_visible()
        expect(page.get_by_test_id('btn-create-suite')).to_be_disabled()
        page.get_by_test_id('input-suite-name').fill(suite)
        page.get_by_test_id('input-suite-version').fill('1')
        page.get_by_test_id('input-suite-case-key-0').fill('greeting')
        page.get_by_test_id('input-suite-case-input-0').fill('인사해 주세요')
        page.get_by_test_id('input-suite-case-must-contain-0').fill('안녕')
        with page.expect_response(
            lambda r: r.url.endswith('/eval/suites') and r.request.method == 'POST'
        ) as made:
            page.get_by_test_id('btn-create-suite').click()
        assert made.value.status == 201, made.value.text()
        suite_id = made.value.json()['suiteId']
        expect(page.get_by_test_id('created-suite-id')).to_have_text(suite_id)
        expect(page.get_by_test_id('select-eval-suite')).to_have_value(suite_id)
        # The same name and version again is refused and explained.
        with page.expect_response(
            lambda r: r.url.endswith('/eval/suites') and r.request.method == 'POST'
        ) as again:
            page.get_by_test_id('btn-create-suite').click()
        assert again.value.status == 409, again.value.text()
        expect(page.get_by_test_id('suite-create-error')).to_contain_text('이미 있습니다')
        expect(page.get_by_test_id('eval-start-blocked')).to_contain_text('설치되어 있지 않습니다')
        expect(page.get_by_test_id('btn-start-eval-run')).to_be_disabled()
        page.screenshot(path='.work/model-evaluation-suite.png', full_page=True)

        page.get_by_test_id('tab-register').click()
        page.get_by_test_id('model-create-name').fill(model)
        with page.expect_response(lambda r: r.url.endswith('/models') and r.request.method == 'POST') as created:
            page.get_by_test_id('model-create-submit').click()
        assert created.value.status == 201, created.value.text()
        expect(page.get_by_test_id('register-evidence-missing')).to_contain_text('Git 게시, 통과한 평가')
        # The project's own lists answered, and each says that nothing can be chosen yet.
        expect(page.get_by_test_id('register-dataset-empty')).to_be_visible()
        expect(page.get_by_test_id('register-git-note')).to_contain_text('끝난 Git 게시가 없습니다')
        expect(page.get_by_test_id('register-eval-note')).to_contain_text('통과한 평가가 없습니다')
        page.get_by_test_id('input-register-version').fill('0.1.0')
        model_bytes = secrets.token_bytes(32)
        page.get_by_test_id('input-register-sha256').fill(hashlib.sha256(model_bytes).hexdigest())
        page.get_by_test_id('register-without-run').check()
        size_field = page.get_by_test_id('input-register-bytesize')
        expect(size_field).to_be_editable()
        expect(size_field).to_have_value('')
        expect(page.get_by_test_id('btn-register-version')).to_be_disabled()
        size_field.fill('0')
        expect(page.get_by_test_id('btn-register-version')).to_be_disabled()
        size_field.fill(str(len(model_bytes)))
        with page.expect_response(
            lambda r: r.url.endswith('/versions') and r.request.method == 'POST'
        ) as registered:
            page.get_by_test_id('btn-register-version').click()
        assert registered.value.status == 201, registered.value.text()
        page.screenshot(path='.work/model-evaluation-register.png', full_page=True)

        page.get_by_test_id('input-version').fill('0.1.0')
        page.get_by_test_id('tab-release').click()
        missing = page.get_by_test_id('release-missing-conditions')
        for text in ('데이터 버전', 'Git 게시', '통과한 평가', '실행의 승인', '보존 고정이 없습니다'):
            expect(missing).to_contain_text(text)
        # The server lets only a requester read the commitment, so an approver is told it is unknown, not missing.
        expect(missing).not_to_contain_text('저장 모델이 확정되지')
        expect(page.get_by_test_id('release-missing-conditions-unknown')).to_contain_text('확인하지 못했습니다')
        with psycopg.connect(a.e.owner) as conn:
            conn.execute(
                "UPDATE public.project_members SET role_code='owner' WHERE tenant_id=%s AND project_id=%s "
                "AND user_id=(SELECT user_id FROM public.users WHERE tenant_id=%s AND external_subject=%s)",
                (a.e.tenant, a.e.project, a.e.tenant, a.jwt.subject('alice')),
            )
            conn.execute(
                'UPDATE inv.project_grants SET can_request=true WHERE tenant_id=%s AND project_id=%s AND subject_id=%s',
                (a.e.tenant, a.e.project, a.jwt.subject('alice')),
            )
        page.get_by_test_id('tab-pin').click()
        page.get_by_test_id('tab-release').click()
        expect(missing).to_contain_text('저장 모델이 확정되지')
        # Both inputs are complete, so the missing evidence must keep release disabled.
        page.get_by_test_id('input-release-license').fill('Apache-2.0')
        page.get_by_test_id('select-release-classification').select_option('internal')
        expect(page.get_by_test_id('btn-release-model')).to_be_disabled()
        page.screenshot(path='.work/model-evaluation-release.png', full_page=True)
        page.get_by_test_id('tab-deploy').click()
        expect(page.get_by_test_id('deploy-missing-conditions')).to_contain_text('아직 릴리스되지 않은 버전')
        expect(page.get_by_test_id('btn-record-deployment')).to_be_disabled()
        expect(page.get_by_test_id('deploy-record-only-notice')).to_be_visible()

    assert not errors
    assert not [url for url in posts if url.endswith(('/runs', '/release', '/deployments'))]
    with psycopg.connect(a.e.owner) as conn:
        assert conn.execute(
            'SELECT s.suite_id,s.case_count,c.key FROM public.eval_suites s JOIN public.eval_cases c '
            'USING(tenant_id,suite_id) WHERE s.tenant_id=%s AND s.project_id=%s', (a.e.tenant, a.e.project),
        ).fetchall() == [(suite_id, 1, 'greeting')]
        assert conn.execute('SELECT count(*) FROM public.eval_runs WHERE tenant_id=%s', (a.e.tenant,)).fetchone() == (0,)
