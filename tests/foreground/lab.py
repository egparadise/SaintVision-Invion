"""Disposable consoles only, with no field services. Never import from an installed kit."""
import os,sys,tempfile,shutil,json,re
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from test_fields import plan,reg,z,fixture
def setup(folder,pc,nums):
    folder.mkdir(mode=0o700)
    for name in ('start.ps1','start.sh'):
        shutil.copyfile(z.HERE/name,folder/name)
    test=[dict(plan[i-1],stage='lab',phase='lab') for i in nums]
    assert all(r['pc']==pc for r in test)
    # Only pinned public, non-destructive fixture bodies may appear here.
    assert set(nums)<={14,15,68,11}
    data=z.encode(test)
    (folder/'plan.json').write_bytes(data)
    shutil.copyfile(z.HERE/'blocks.json',folder/'blocks.json')
    (folder/'human.py').write_text((z.HERE/'human.py').read_text(encoding='utf8').replace(z.PLAN,z.digest(data)),encoding='utf8',newline='\n')
    rows={}
    for r in test:
        v=fixture(r)
        rows[str(r['seq'])]={n:x for n,x in v.items() if n not in r['fixed']}
        assert not r['why']
        (folder/(str(r['seq'])+'.txt')).write_bytes(z.fill(r,reg[r['key']],v))
    card=z.encode(dict(plan=z.digest(data),phase='lab',pc=pc,rows=rows))
    (folder/'card.json').write_bytes(card)
    return z.digest(card)
if __name__=='__main__':
    d=Path(tempfile.mkdtemp())/'lab'
    pin=setup(d,5,[11,14])
    (d/'mock.cmd').write_bytes(b'@echo off\r\n@if NOT "%3"=="ps" exit /b 2\r\n@exit /b 0\r\n')
    print(str(d));print(pin)
