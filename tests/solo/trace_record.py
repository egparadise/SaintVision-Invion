import sys,runpy,hashlib
from pathlib import Path
path=Path('/root/node_record_trial.py')
assert hashlib.sha256(path.read_bytes()).hexdigest()=='1781b51dbe73c7b412c4586a3bc8997a62498366ad6bf6fce6fe1e11fe389f01'
def report(frame,event,arg):
    if frame.f_code.co_filename==str(path) and event=='exception':
        print('PROBE_FRAME',frame.f_lineno,type(arg[1]).__name__,flush=True)
        if frame.f_code.co_name=='docker' and 'result' in frame.f_locals:
            r=frame.f_locals['result']
            labels=[b'volume-subpath',b'permission denied',b'operation not permitted',b'unknown flag',b'not supported',b'no such file',b'invalid mount',b'node-0013',b'not found',b'oci runtime',b'no space left',b'not a directory',
                    b'cgroup',b'systemd',b'sysctl',b'proc/thread-self',b'reopen',b'rootfs',
                    b'mount',b'namespace',b'masked',b'capabilities',b'fork',b'apparmor',b'seccomp',
                    b'failed to start shim',b'no such process',b'network',b'cannot allocate',b'failed to create task',
                    b'failed to create shim',b'memory',b'pids',b'device',b'write',b'unified',b'cannot enter',
                    b'read-only',b'invalid argument',b'not running',b'busy',b'timeout',b'keyring',b'init process']
            print('PROBE_DOCKER',r.returncode,[i for i,s in enumerate(labels) if s in r.stderr.lower()],flush=True)
    return report
sys.settrace(report)
runpy.run_path(str(path),run_name='__main__')
