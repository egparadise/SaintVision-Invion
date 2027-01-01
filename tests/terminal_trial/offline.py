from termtest import *
import tempfile
ac=here.parent/'reference/tests/fixtures/terminal'
put=ac/'pins.json'
files={n:hashlib.sha256((root/n).read_bytes()).hexdigest() for n in json.loads((here/'pinlist.json').read_text())}
put.write_text(json.dumps(dict(source=sha,files=files)))
digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
assert digest(ac/'SHA256SUMS') in blocks["3671"]
with tempfile.TemporaryDirectory(dir=here.parent) as folder:
    d=Path(folder)
    c=shell()
    run(c,245,root,d)
    code=blocks["3671"]
    for checksum,rc in [('0'*64,1),(digest(put),0)]:
        blocks['3671']=code.replace('{{AC12_PINS_SHA256}}',checksum)
        run(c,3671,ac,rc=rc)
    kc=here.parent/'keycloak-26.4.7/bin/kcadm.sh'
    for n in (3695,3709,3905):
        run(c,n,'synthetic-trial',kc,rc=1,word='Client check incomplete',confirm=None if n==3695 else 'sv-portal')
    c.close(force=True)
