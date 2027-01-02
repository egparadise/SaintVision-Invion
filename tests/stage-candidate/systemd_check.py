"""Real systemctl, temporary filesystem only. No daemon is started."""
import os,sys,subprocess,tempfile
from pathlib import Path
if os.name!='nt':
    with tempfile.TemporaryDirectory() as td:
        path=Path(td)/'etc/systemd/system'
        path.mkdir(parents=True)
        (path/'saintvision-node.service').write_text('[Service]\nType=oneshot\nExecStart=/bin/true\n[Install]\nWantedBy=multi-user.target docker.service\n')
        for name in ('multi-user.target','docker.service'):
            (path/name).write_text('[Unit]\nDescription=mock\n')
        p=subprocess.run(['systemctl','--root',td,'enable','saintvision-node.service'],capture_output=True,check=True,env=dict(os.environ,LC_ALL='C'))
        assert not p.stdout
        sys.path.insert(0,str(Path(__file__).resolve().parent))
        import stage
        assert p.stderr.replace(td.encode(),b'')==stage.LINKS
        print('SYSTEMD',repr(p.stderr.replace(td.encode(),b'')))
        for name in ('multi-user.target','docker.service'):
            assert (path/(name+'.wants')/'saintvision-node.service').is_symlink()
