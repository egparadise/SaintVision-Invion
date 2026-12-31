"""Disposable root PTY check. Real approval CLI and parser, no live daemon or server."""
import hashlib, json, os, re, socket, subprocess, sys, tarfile
from pathlib import Path
from uuid import uuid4
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from shell_blocks import Shell, B

root = Path('/srv/enroll-test')
assert os.geteuid() == 0 and Path.cwd() == root
for sub in 'old new db wal backup evidence keys conf repo'.split():
    (root/sub).mkdir()
node = 'nod_' + '1'*26
cid = 'stc_' + '2'*26
(Path('/srv/saintvision-contributions')/cid).mkdir(parents=True)
(root/'old/fixed-host.json').write_text(json.dumps(dict(node=node,workerRoot=str(root/'old'))))
for name in ('intent.json','decision.json','boot-paused'):
    (root/'new'/name).write_text('test')
for name in ('key','ca','cert','pass','retire'):
    (root/name).write_text('fixture')
(root/'key').write_bytes(Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8, serialization.BestAvailableEncryption(b'fixture')))
sys.path.insert(0,str(root/'tools-copy/tools'))
from package_normal_renewal import package
import node_contribution_approval as approval
package(root/'tools-copy',root/'bundle')
with tarfile.open(root/'bundle') as archive:
    archive.extractall(root/'normal',filter='data')
canon = approval.canonical
sha = lambda b: hashlib.sha256(b).hexdigest()
layout = dict(purpose="saintvision/node-nonroot-bind-layout/v1")
host = dict(purpose="saintvision/node-fixed-host-target/v4", layout=sha(canon(layout)))
op = str(uuid4())
plan = dict(registration=dict(contribution_id=cid),purpose=approval.PURPOSE,operation=op,host=host,layout=layout,
            start=dict(purpose="saintvision/fixed-created-start/v2",host=sha(canon(host)),operation=op))
(root/'new/proposal.json').write_bytes(canon(plan))
log = root/'calls'
log.touch()
(root/'systemctl').write_text('#!/bin/bash\necho checked\n')
(root/'systemctl').chmod(0o755)
wrapper = root/'python'
wrapper.write_text('#!/bin/bash\nif [[ "$3" == */node_contribution_enrollment.py || "$3" == */node_host_boot.py ]]; then exec ' +
                   sys.executable + ' -B /srv/enroll-test/parse.py "$3" "${@:4}"; fi\nexec ' + sys.executable+' "$@"\n')
wrapper.chmod(0o755)
(root/'parse.py').write_text('''import argparse, os, runpy, sys
from pathlib import Path
sys.argv = sys.argv[1:]
sys.path.insert(0,str(Path(sys.argv[0]).parent))
parse = argparse.ArgumentParser.parse_args
def check(self,*args,**kwargs):
    result = parse(self,*args,**kwargs)
    if result.action not in ("pause","unpause"):
        assert os.environ["INV_PROVISION_DSN"] == "hidden-input"
    with open("/srv/enroll-test/calls","a") as f: print(result.action,file=f)
    print("parser-ok",result.action)
    raise SystemExit(0)
argparse.ArgumentParser.parse_args = check
runpy.run_path(sys.argv[0],run_name="__main__")
''')
mapping = {n:str(root/n.lower()) for n in 'OLD NEW DB WAL BACKUP EVIDENCE KEYS CONF NORMAL KEY PASS CERT CA RETIRE'.split()}
mapping.update(PC=socket.gethostname(), NODE=node, CID=cid, WHY='fixture', TOOLS=str(root/'tools-copy'),
               PLAN=str(root/'new/proposal.json'), SHA=sha(canon(plan)), PERSON=str(uuid4()), ACTION='issue',
               OUT=str(root/'new/issuer.json'), PROJECT='fixture', RUN='fixture', FILE='file', SIZE='11', HASH='1'*64,
               PIN=sha((root/'normal/manifest.json').read_bytes()), SIDE='new')
def body(key, **changes):
    values = dict(mapping,**changes)
    return re.sub(r'<([A-Z]+)>',lambda m:values[m[1]],B[key])
sh = Shell('T0')
rev=subprocess.check_output(['git','-C',str(root/'tools-copy'),'rev-parse','HEAD'],text=True).strip()
def paste(text,answer=None,**options):
    rc,out=sh.paste(text,answer,limit=12,**options)
    assert rc is not None and 'hidden-input' not in out, ('prompt or disclosure',rc)
    return rc,out
assert paste(f'export PATH={root}:$PATH REPO={root}/repo PYTHON_BIN={wrapper} APPROVED_SHA={rev}')[0]==0
def helpers(text):
    assert paste(text)[0]==0
def reject(text, answer=None, **kw):
    before=log.read_bytes()
    rc,out=paste(text,answer,**kw)
    if answer is None: assert not re.search(r'RETYPE [0-9]{4}:',out)
    assert rc != 0 and before==log.read_bytes()
helpers(body('60'))
for field in re.findall(r"'<([A-Z]+)>'", B['60']):
    print('guard',field,flush=True)
    helpers(body('60',**{field:''}))
    reject(body('61'))
for change in (dict(DB='/srv/saintvision-contributions'),dict(PC='not-this-host'),dict(PIN='0'*64)):
    print('change',list(change),flush=True)
    helpers(body('60',**change))
    reject(body('61'))
helpers(body('60'))
for key in ['61','62','63','64','65','66','68','69a','69b']:
    print('block',key,flush=True)
    target = {'63':cid,'64':mapping['SHA']}.get(key,node)
    args=[target] + (['hidden-input'] if key in ['63','65','66','68','69a'] else [])
    for field in re.findall(r"'<([A-Z]+)>'",B[key]):
        reject(body(key,**{field:''}))
    reject(body(key),target+' 0000',raw=True)
    if key in ['63','65','66','68','69a']:
        reject(body(key),[target,''])
    for newline in ['\n','\r\n']:
        rc,out=paste(body(key).replace('\n',newline),args)
        suffix=out.rsplit('RETYPE ',1)[-1]
        if rc: print('validation',key,len(newline),'asked',len(suffix)!=len(out),'clean-checkout', 'STOP text' in suffix, 'refused','authorization refused' in suffix,flush=True)
        assert rc==0 and 'EXIT 0' in suffix and ('parser-ok' in suffix or key in ['61','64']), (key,rc)
    if key=='64':
        for i in (1,2):
            assert paste(body(key,ACTION='approve',PERSON=str(uuid4()),OUT=str(root/f'new/vote{i}.json')),args)[0]==0
(root/'new/proposal.json').rename(root/'new/kept.json')
assert paste(body('68',SHA='no-proposal'),[node,'hidden-input'])[0]==0
(root/'tools-copy/tools/untracked-paste.py').write_text('unexpected')
reject(body('61'))
assert log.read_text().splitlines()==[v for action in ['pause','prepare','install','check','cancel','rollback','unpause'] for v in (action,action)]+['cancel']
print('PTY ENROLLMENT OK')
