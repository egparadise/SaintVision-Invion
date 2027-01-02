"""Disposable migration followed by the production workspace screen."""
import os, sys, json, shutil, pytest
from pathlib import Path
from dataclasses import asdict
from playwright.sync_api import expect, sync_playwright
from card25_real_login import RealLogin, KEPT
import test_next_core_resume_journey as j

def prepare(c, log):
    root = c['private'] / 'screen'
    root.mkdir(mode=0o700)
    port = j.free_port()
    idp = RealLogin(root, port, pytest.MonkeyPatch())
    subject = j.oidc_subject_id(idp.issuer, idp.subject('requester'))
    os.environ['TRIAL_MAKER'] = subject
    log('IDENTITY_BEFORE_SEED')
    return root, port, idp, subject

def check(c, context, log):
    root, port, idp, subject = context
    with c['connect']['new']() as db:
        rows = db.execute("""select w.workspace_id,w.name,w.status,w.project_id from public.workspaces w
          join public.users u on u.tenant_id=w.tenant_id and u.user_id=w.created_by_user_id
          join inv.business_subjects s on s.tenant_id=u.tenant_id and s.user_id=u.user_id and s.subject_id=u.external_subject
          join inv.project_grants g on g.tenant_id=u.tenant_id and g.project_id=w.project_id and g.subject_id=s.subject_id
          where u.external_subject=%s and u.tenant_id=%s and g.enabled and g.can_request order by w.workspace_id""",
          (subject,c['tenant'])).fetchall()
        assert len(rows)==3 and len({r[0] for r in rows})==3 and all(r[2]=='ready' for r in rows)
        assert len({r[3] for r in rows})==1 and [r[0] for r in rows]==c["workspace_ids"]
    log('REPLACE_91_MAKER_AND_GRANT_3')
    data = Path('/var/lib/saintvision')
    folders = [data / name for name in ('working','objects','restore')]
    assert all(p.is_dir() and not any(p.iterdir()) for p in folders)
    log('EMPTY_ROOTS_3')
    # Only this throwaway host runs the API directly as the test process.
    assert os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' or os.environ.get('GITHUB_ACTIONS')=='true'
    assert all(p.resolve()==p and p.stat().st_uid==65532 and p.stat().st_mode & 0o777==0o700 for p in folders)
    try:
        for p in folders:
            os.chown(p,os.geteuid(),os.getegid(),follow_symlinks=False)
        log('EMPTY_ROOTS_BOUND_TO_TEST_PROCESS')
        ca = j.authority()
        control = j.issue(ca, f"spiffe://saintvision.ai/tenant/{c['tenant']}/control-plane/epoch/{c['epoch']}")
        tls = j.credentials(root,ca,control,prefix='control')
        key = root/'signer.pem'
        key.write_bytes(j.Ed25519PrivateKey.generate().private_bytes(j.Encoding.PEM,j.PrivateFormat.PKCS8,j.NoEncryption()))
        profile = asdict(j.SandboxProfile('training:renewable:2',frozenset({os.environ['INV_PYTHON_NODE_IMAGE']}),
                          frozenset({'/usr/local/bin/python3'}),max_timeout_seconds=120,renewable=True))
        for k in ('images','executables'):profile[k]=sorted(profile[k])
        cfg=root/'api.json'
        cfg.write_text(json.dumps(dict(
            identity=dict(tenant_id=c['tenant'],issuer=idp.issuer,audience=idp.audience,client_ids=[idp.client_id],jwks_file=str(idp.path)),
            allowedOrigins=[idp.origin],business=True,
            workspace=dict(workingRoot=str(folders[0]),snapshotObjectRoot=str(folders[1]),restoreRoot=str(folders[2]),
               signingKeyFile=str(key),policyVersion='journey-policy:1',tls={k:str(v) for k,v in tls.items()},
               nodeId='nod_'+'1'*26,resources=dict(cpu=j.new_id('res'),memory=j.new_id('res')),profile=profile,gitRepositories=[]))))
        env=dict(line.split('=',1) for line in c['env_file'].read_text().splitlines())
        for k in ('INV_RUNTIME_DSN','INV_BUSINESS_DSN'):
            assert '@postgres:5432/' in env[k]
            os.environ[k]=env[k].replace('@postgres:5432/','@127.0.0.1:5432/')
        os.environ.update(INV_API_CONFIG=str(cfg),INV_RECOVERY_EPOCH=c['epoch'])
        log('PREPARE_HOST_APP')
        try:
            app=j.create_app()
        except RuntimeError as err:
            import traceback
            cause=err.__context__
            if cause:
                log('FACTORY_STOP',type(cause).__name__,[(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(cause.__traceback__)[-5:]])
            raise
        idp.add_return_address(app)
        j.mount_prod_spa(app)
        with j.served_prod_app(app,port,idp.tls['portal.test']),sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,env={**os.environ,'HOME':str(idp.home)})
            log('BROWSER_OPEN')
            idp.enroll(browser)
            page=browser.new_page(viewport={'width':1520,'height':980})
            page.set_default_timeout(15000)
            def observe(resp):
                if resp.request.method=='GET' and resp.url.endswith('/workspaces'):
                    log('WORKSPACE_RESPONSE',resp.status)
                elif resp.url.endswith('/projects'):
                    log('PROJECT_RESPONSE',resp.status)
            page.on('response',observe)
            page.on('pageerror',lambda e:log('BROWSER_ERROR'))
            page.add_init_script(idp.config)
            page.goto(idp.origin+'/')
            button=lambda s:page.get_by_role('button',name=s,exact=True)
            button('조직 계정으로 로그인').click()
            idp.sign_in(page,'requester')
            expect(button('로그아웃')).to_be_visible(timeout=20000)
            log('SAME_LOGIN')
            t=page.get_by_test_id
            if t('project-selector').input_value()!=rows[0][3]:t('project-selector').select_option(rows[0][3])
            mutations=[]
            def capture(resp):
                if '/v1/' in resp.url and resp.request.method in ('PUT','PATCH','POST'):
                    mutations.append(resp.status)
            page.on('response',capture)
            def editor_tab(i):
                t('studio-stepper-step-2').click()
                forward=button('다음: 코드 편집 & 실행 설정 →')
                expect(forward).to_be_visible()
                page.wait_for_timeout(1500)
                if forward.is_disabled():
                    notice=t('studio-placement-notice').inner_text()
                    reason=('no_nodes' if notice=='이 프로젝트에서 쓸 수 있는 노드가 없습니다.' else
                            'stopped' if notice.startswith('비상 정지') else
                            'unusable' if notice.startswith('쓸 수 있는 노드가 없습니다') else 'unknown')
                    log('PLACEMENT_STOP',i,reason)
                    assert reason!='unknown'
                tab=t('studio-stepper-step-3')
                expect(tab).to_contain_text('3. 코드 편집 & 실행 설정')
                tab.click()
            dialogs=[]
            def dialog(d):
                dialogs.append(d.type)
                log('DIALOG',i,d.type,'loss' if '사라' in d.message or '버리' in d.message else 'native_or_other')
                d.accept()
            page.on('dialog',dialog)
            def labels(stage):
                text=page.locator('body').inner_text()
                for word in ('저장되지','저장되었','저장됨','저장 완료','저장 전','저장하지','편집 중','수정 중','변경 사항','사라집','별도 보관','임시 저장','서버로 보내집니다','서버에 저장','자동 저장'):
                    if word in text:log('LABEL',i,stage,word)
                buttons=page.get_by_role('button',name='저장')
                log('SAVE_MATCHES',i,stage,buttons.count(),sum(x.is_enabled() for x in buttons.all()))
            for i,(wid,name,_,_) in enumerate(rows,1):
                button('Workspaces (S03)').click()
                card=t('workspace-card-'+wid)
                try:
                    expect(t('project-selector')).to_have_value(rows[0][3])
                    expect(card).to_contain_text(name,timeout=25000)
                except AssertionError:
                    log('CARDS',page.locator('[data-testid^="workspace-card-"]').count(),card.count())
                    log('SELECTED',t('project-selector').input_value()==rows[0][3])
                    raise
                log('LISTED',i)
                card.get_by_role('button',name='Studio에서 열기').click()
                expect(t('studio-workspace-chip')).to_contain_text(wid)
                log('STUDIO',i)
                editor_tab(i)
                labels('before')
                path=f'scripts/reopen{i}.py'
                t('studio-new-file-path').fill(path)
                button('파일 만들기').click()
                tab=page.get_by_role('button',name='📄 '+Path(path).name,exact=True)
                expect(tab).to_have_count(1)
                editor=page.get_by_role('textbox',name=path,exact=True)
                editor.fill('print(123)')
                expect(editor).to_have_value('print(123)')
                log('EDIT',i)
                ready=t('studio-run-prepare-button')
                expect(ready).to_be_visible()
                expect(ready).not_to_contain_text('확인 중')
                log('PREPARE_AVAILABLE',i,ready.is_enabled())
                log('PREPARE_HELD',i,'실행 준비 보류' in ready.inner_text())
                log('PREPARE_UNREAD',i,'조회 실패' in ready.inner_text())
                log('SAVE_BUTTONS',i,page.get_by_role('button',name='저장',exact=True).count())
                labels('edited')
                before=len(dialogs)
                if i==1:
                    page.reload()
                else:
                    button('Workspaces (S03)').click()
                    expect(t('workspace-card-'+wid)).to_be_visible(timeout=25000)
                log('EXIT_DIALOG_COUNT',i,len(dialogs)-before)
                sign=button('조직 계정으로 로그인')
                out=button('로그아웃')
                expect(out.or_(sign).first).to_be_visible(timeout=25000)
                if sign.is_visible():
                    sign.click()
                    expect(page.locator('#username').or_(out).first).to_be_visible(timeout=25000)
                    if page.locator('#username').is_visible():
                        idp.sign_in(page,'requester')
                expect(out).to_be_visible(timeout=25000)
                if t('project-selector').input_value()!=rows[0][3]:
                    t('project-selector').select_option(rows[0][3])
                expect(t('project-selector')).to_have_value(rows[0][3])
                log('REOPEN_SAME_PROJECT',i)
                if i==1:button('Workspaces (S03)').click()
                expect(t('workspace-card-'+wid)).to_be_visible(timeout=25000)
                t('workspace-card-'+wid).get_by_role('button',name='Studio에서 열기').click()
                expect(t('studio-workspace-chip')).to_contain_text(wid)
                editor_tab(i)
                expect(t('studio-new-file-path')).to_be_visible()
                expect(t('studio-workspace-chip')).to_contain_text(wid)
                count=tab.count()
                log('REOPEN_LOCAL_FILE',i,count)
                assert count in (0,1)
                if count:
                    tab.click()
                    expect(editor).to_be_visible()
                log('REOPEN_TEXT',i,bool(count and editor.input_value()=='print(123)'))
            log('HTTP_WRITES',len(mutations))
            log('EMPTY_AFTER_EDIT',all(not any(p.iterdir()) for p in folders))
            browser.close()
    finally:
        for p in folders:
            os.chown(p,65532,65532,follow_symlinks=False)
    KEPT.close()
    log('SCREEN_COMPLETE')
