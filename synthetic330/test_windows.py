"""Exercise the Windows approval and cleanup logic with synthetic process boundaries."""
import sys,os,tempfile,json,hashlib,datetime as dt,types
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent))
import offline as m
from unittest.mock import patch
assert os.name=='nt'
def h(data):return hashlib.sha256(data).hexdigest()
with tempfile.TemporaryDirectory() as td:
    root=Path(td)
    k=root/'gpg-r7'
    keys=k/'private-keys-v1.d'
    keys.mkdir(parents=True)
    for i in range(2):(keys/f'{i}.key').write_bytes(b'Key: (protected-private-key synthetic-placeholder)')
    (k/'gpg-agent.conf').write_text('pinentry-program /usr/bin/pinentry-w32.exe\nenforce-passphrase-constraints\nmin-passphrase-len 16\nno-allow-loopback-pinentry\nno-allow-external-cache\n')
    path=root/'data.tar.gpg'
    path.write_bytes(os.urandom(32))
    cipher=m.sha(path)
    (root/'cipher.sha256').write_bytes((cipher+'  data.tar.gpg\n').encode())
    pin=h(b'synthetic')
    (root/'plain.sha256').write_bytes((pin+'  -\n').encode())
    start=dt.datetime.now(dt.timezone.utc)-dt.timedelta(minutes=2)
    stamp=start.isoformat().replace('+00:00','Z')
    (root/'stopped.utc').write_text(stamp)
    a=dict(version='26.8.4',operator='tester',job=root.name,cipher_medium='D',key_medium='C',primary_fpr='2'*40,recipient_subkey_fpr='3'*40,stopped=stamp,plain=pin,cipher=cipher,restore_from=start.isoformat(),restore_until=(start+dt.timedelta(hours=1)).isoformat())
    f=root/'approval.json'
    f.write_text(json.dumps(a),encoding='utf-8-sig')
    events=[]
    def call(*args):
        if '--kill' in args:
            events.append('kill')
            return ''
        assert '--list-secret-keys' in args
        return '\n'.join('fpr:::::::::'+x+':' for x in [a['primary_fpr'],a['recipient_subkey_fpr']])
    def check(bad=False):
        try:m.windows('backup',str(root),str(root),m.sha(f))
        except ValueError:
            assert bad
        else:assert not bad
    with patch.object(m,'call',call),patch.object(m,'pipe',return_value=pin.encode()) as pipe,patch.object(m.sp,'run',return_value=types.SimpleNamespace(stdout=b'',stderr=b'no gpg-agent running')) as probe:
        check()
        pipe.return_value=b'incorrect'
        check(True)
        pipe.return_value=pin.encode()
        probe.return_value=types.SimpleNamespace(stdout=b'D 1',stderr=b'')
        check(True)
        assert events==['kill']*6
        path.write_bytes(b'changed')
        check(True)
        assert events==['kill']*6
print('AGENT_GUARD_OK')
