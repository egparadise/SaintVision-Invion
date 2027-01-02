import os
from pathlib import Path

base = Path(os.environ['DRIVER'])

def edit(file, old, new):
    path = base / file
    text = path.read_text()
    assert text.count(old) == 1
    text = text.replace(old, new)
    compile(text, file, 'exec')
    path.write_text(text)

edit('seed.py', "S='oidc:'+'1'*64", "S=os.environ['TRIAL_MAKER']")
edit('db_partial.py','refs/heads/ci/codex/solo-transition','refs/heads/ci/codex/moved-screen')
edit('db_partial.py','    prepare68(c)', '''    import moved_screen
    ui=moved_screen.prepare(c,log)
    login_pair=[docker('inspect','--type','container','--format','{{.Id}}',n) for n in ('sv-idp','sv-idp-db')]
    for box in login_pair:docker('stop',box)
    log('TRIAL_REALM_PAUSED')
    prepare68(c)
    assert all(not any(folder.iterdir()) for folder in c['legacy_folders'])
    log('EMPTY_OLD_ROOTS')''')
edit('db_partial.py','    upgrade(c)', '''    upgrade(c)
    for box in reversed(login_pair):docker('start',box)
    import httpx
    for _ in range(100):
        try:
            if httpx.get(ui[2].issuer+'/.well-known/openid-configuration', timeout=3).status_code==200:break
        except httpx.HTTPError:pass
        time.sleep(2)
    else:raise RuntimeError('realm')
    log('TRIAL_REALM_RETURNED')
    shutil.copytree(Path(env['RUNNER_TEMP'])/'screen-dist',repo/'apps/web/dist',dirs_exist_ok=True)
    moved_screen.check(c,ui,log)
    return''')
