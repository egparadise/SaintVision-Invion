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
    bundle=d/'invalid-synthetic.json'
    bundle.write_text('{"syntheticOnly":true}')
    env=d/'synthetic.env'
    env.write_text('AC12_INSTALL_DSN=invalid\nINV_RELEASE_INSPECTION_DSN=invalid\nINV_READINESS_DSN=invalid\nINV_PITR_DSN=invalid\nINV_S12_EXECUTOR=trial\n')
    run(c,3724,bundle,env,confirm=sha,rc=1,word='Registration refused')
    for n in (3785,3800,3815,3830,3845,3892,3920,3947):
        args=[bundle,digest(bundle)]
        if n in (3815,3947):args.append(env)
        if n==3920:args.extend([d,'123',env])
        run(c,n,*args,confirm=sha if n in (3785,3800,3830,3845) else None,rc=1,word='Decision or readback incomplete')
    c.close(force=True)
