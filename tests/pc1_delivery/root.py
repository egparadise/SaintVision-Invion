import os,sys,subprocess,hashlib
from pathlib import Path
assert os.getuid()==0 and os.environ["TRIAL"]=="container" and Path("/.dockerenv").exists()
src,pin,tar=Path('root-inputs').read_text().splitlines()
assert src.startswith('/home/trial/sv-in-')
dest=Path('/root/sv-images')
dest.mkdir(mode=0o700)
(dest/'receive_images.py').write_bytes(b'untouched')
source=Path('/tmp/images.sh').read_text()
import re
body=source.replace('start || exit','set -eu').replace('<PC1_INPUTS_OK 절대 경로>/images',src).replace('<별도 승인된 PC1 approval.json SHA-256>',pin).replace('519abae540669fec059a707c9c8777c157b38ee14f60ea33806451bc0f43c0f9',tar)
def run(script):
    return subprocess.run(['bash','-c',script]).returncode
assert run(body.replace(pin,'0'*64))!=0 and len(list(dest.iterdir()))==1
for token in ('            need(ctypes.CDLL','            os.fsync(os.open(top,'):
    assert token in body
    assert run(body.replace(token,"            os._exit(73)\n"+token,1))==73
    assert all(f.stat().st_nlink==1 for f in dest.iterdir())
    assert set(f.name for f in dest.iterdir()) <= {'approval.json','receive_images.py'}
print('IMAGE_PUBLISH_INTERRUPTED_TWICE_OK')
assert run(body)==0 and run(body)==0
assert (dest/'receive_images.py').read_bytes()==b'untouched'
(dest/'approval.json').write_bytes(b'other')
assert run(body)!=0 and (dest/'approval.json').read_bytes()==b'other'
print("ROOT_IMAGE_PLACEMENT_OK")
