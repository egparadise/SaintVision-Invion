"""Hosted-only inputs for NB-313. No deployment identifiers or real customer backup."""
from pathlib import Path
import hashlib,subprocess as sp,io,tarfile,re
from job_channels import hosted
from preparation import render,need,terminal
HERE=Path(__file__).parent
sha=lambda b:hashlib.sha256(b).hexdigest()
PIN='48070898bc6bdadf96ba91f4d878511c1e7a2d2177e77bea6b47c6422a8f74ed'
SIZES={'pc1':(17,7,22),'pc2':(20,7,32),'pc3':(66,8,79),'pc4':(22,7,27)}
def staged(c,m):
    hosted()
    import cold_login
    files={}
    rows=[]
    blanks=[]
    listing=(HERE/'sv-tools.list').read_bytes()
    need(sha(listing)==PIN,'313 approved list')
    manifest,data=cold_login.kit_material(c)
    for line in listing.decode().splitlines():
        pcs,stage,mode,h,name,path=line.split()
        if name=='-':
            rows.append(line)
            continue
        if name not in files:
            if name=='cold-backup-r7/r7.sha256':
                files[name]=manifest
                for n,b in data.items():files['cold-backup-r7/'+n]=b
            elif stage=='S':
                need(name=='ac12/SHA256SUMS','unknown suite')
                members={f'member-{i}.py':f'# synthetic member {i}\n'.encode() for i in range(7)}
                files[name]=''.join(sha(b)+'  '+n+'\n' for n,b in members.items()).encode()
                for n,b in members.items():files['ac12/'+n]=b
            else:
                p=next((p for p in (HERE/name,HERE/Path(name).name,HERE/'portal'/Path(name).name,HERE/'sv-access'/Path(name).name,HERE/'pc5'/Path(name).name,HERE/'relay'/Path(name).name) if p.is_file() and (sha(p.read_bytes())==h or name in ('receipt/NB-158.bash','receipt/release_receipt.py'))),None)
                if p:
                    files[name]=p.read_bytes()
                else:
                    blanks.append(name)
                    files[name]=('# synthetic unused file '+name+'\n').encode()*40
        rows.append(' '.join([pcs,stage,mode,sha(files[name]),name,path]))
    need(not set(blanks).intersection('identity315.py inputs.py place_public.py site_inputs.py receive_images.py s2-kit/s0_login.py login_keys.py check_field_additions.py pc1_additions.py db-move/move.sh receipt/NB-158.bash receipt/NB-T0.bash receipt/release_receipt.py'.split()),'missing functional input')
    files['sv-tools.list']=('\n'.join(rows)+'\n').encode()
    c['kit_pin']=sha(files['sv-tools.list'])
    c.setdefault('surrogates',[]).append('313 synthetic R7 identities and ac12. Unused placeholders: '+','.join(blanks))
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode='w') as tar:
        for name,b in files.items():
            need(re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*',name) and '..' not in name,'approved kit name')
            item=tarfile.TarInfo('kit/'+name)
            item.size=len(b)
            item.mode=0o600
            tar.addfile(item,io.BytesIO(b))
    for pc in (*SIZES,'pc5'):
        prefix=[] if pc=='pc3' else ['docker','exec','-i',m.ids[pc]]
        sp.run(prefix+['bash','-euc','umask 077; mkdir /srv/received-kit; tar -C /srv/received-kit -xf -'],check=True,input=stream.getvalue(),capture_output=True,timeout=60)
def place(c,pc,step):
    hosted()
    c['phase']('NB-313-'+step+'-'+pc)
    src=c['preparation']
    template=src['313',1]
    need(template.count(PIN)==1,'313 source')
    raw=template.replace(PIN,c['kit_pin'])
    body=render(raw,STEP=step,FROM='-' if step=='cut' else '/srv/received-kit/kit',PC=pc.upper())
    mark='TOOLS_ALL_HERE' if step=='cut' else 'TOOLS_PLACED'
    count=SIZES[pc][('first','rest','cut').index(step)]
    terminal(c,src)(pc,body,[f'{mark} {pc.upper()} {step} {count}','종료 코드 0'])

def desktop(c,step):
    hosted()
    from preparation import BASE
    m=c['kit_machines']
    c['phase']('NB-314-'+step+'-Linux-PC5')
    body=c['preparation']['314',1]
    text=body.split("$code = @'\n",1)[1].split("\n'@",1)[0]
    text=text.replace('from node_bootstrap_windows import TRUST, secure',"""TRUST=Path('/root/SaintVisionIssuance')
os.umask(0o077)
def secure(p,owner_only=False):
    need(p.resolve(strict=True)==p and p.stat().st_uid==0 and not p.stat().st_mode & (0o077 if owner_only else 0o022),'POSIX directory')""")
    text=text[:text.index('    shell = Path(os.environ')]+"""    for p in paths:
        for x in [p,*p.rglob('*')]:
            secure(x)
"""+text[text.index('    need(all(f.stat().st_nlink'):]
    if step=='place':
        c['surrogates'].append('314 embedded Python on Linux PC5: NTFS and PowerShell replaced by POSIX owner/links checks in the guest')
        m.sh('pc5','umask 077; mkdir /root/SaintVisionIssuance/sv-images')
    where='/srv/received-kit/kit' if step=='place' else '-'
    out=m.on('pc5','python3','-IB','-',step,'/root/issuance/source',BASE,where,c['kit_pin'],data=text)
    need(len(re.findall(r'(?m)^PC5_TOOLS_READY '+step+r' 34 [1-9][0-9]*$',out))==1,'314 count')

