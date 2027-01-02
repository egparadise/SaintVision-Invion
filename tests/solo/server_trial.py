"""S13 Linux test channel. Consume S12 outputs in the same worker."""
from pathlib import Path
import json,shlex,subprocess
from s9_s13 import pin,install,need

def attach(c):
    from workspace_gate import WorkspaceGate
    c['workspace_gate']=WorkspaceGate(c,c['move_live'])

def screen_copy(c,src,expected):
    dest=c['private']/'web'/'auth-config.js'
    assert src.resolve()==src and dest.resolve()==dest and dest.is_file()
    assert pin(src)==expected
    # The S6 loopback web root lives on PC3, replacing the PC5 file handoff.
    if pin(dest)!=expected:
        import shutil
        shutil.copyfile(src,dest)
    assert pin(dest)==expected

def start(c,later):
    gate=c['workspace_gate']
    gate.after_kill()
    assert pin(c['receipt'])==c['receipt_pin'] and later.stopped()
    root=Path(__file__).parent
    images=Path('/root/approved-images')
    cards=root/'server-images.json'
    assert pin(cards)==INDEX
    install(images/'images.json',cards.read_bytes())
    index=json.loads(cards.read_bytes())
    assert index['sha']==c['product']
    for role in ('node','workload'):
        label='reviewed-'+role+'-linux-amd64'
        row=index[label]
        assert pin(images/label/'evidence.json')==row['evidenceSHA256']
        assert c['actual_images']['pc3'][role] in (row['imageId'],row['manifest'])
    tool=Path('/root/c19-inputs/site_inputs.py')
    tool.parent.mkdir(mode=0o700,exist_ok=True)
    install(tool,(root/'site_inputs.py').read_bytes())
    selected=c['actual_images']['pc3']['workload']
    program="""import sys,json
sys.path.insert(0,'tools')
from node_workspace_profile_digest import fingerprint
template=json.load(open('deploy/release/training-profile.example.json'))
target=dict(template,images=[sys.argv[1]])
print(fingerprint(dict(default=target,destinations=[target]*4)))"""
    baseline=subprocess.check_output([c['python'],'-IBc',program,selected],cwd=c['repo'],text=True).strip()
    old=c['env_file']
    later.l.update(images=images,images_pin=INDEX,selected=selected,baseline=baseline,
        runtime=old.parent/'runtime.dsn',backend=c['config_inputs']['IMAGE'],auth_out=c['private']/'s13-auth')
    later.f['issuer']=c['issuer']
    later.servers()
    gate.after_kill()
    assert gate.made and c['env_file']==later.l['env']!=old and c['config_dir']==later.l['config']
    c['db_log']('CHECK_S13_SERVERS_FIVE_ONLINE_CLOSED')

INDEX='9cf1c70a8f40c09b34b94ea35d2f24588b74e5ca9fbfaccc1c72420c3cc82d70'
