import fcntl
import json
import signal
import subprocess
import threading
from pathlib import Path
from test_lan_storage_install import installation


def test_second_signal(installation, tmp_path):
    folder = installation["folder"]
    m = json.loads((folder / "manifest.json").read_bytes())
    policy = folder / "peer-policy.json"
    previous = signal.getsignal(signal.SIGIO)
    actual = {}
    for rev in ("0336032f", "6647dac7", "277366d2", "a74952de"):
        opened = threading.Event()
        signal.signal(signal.SIGIO, lambda *_: opened.set())
        try:
            with policy.open("r+b") as stream:
                fcntl.fcntl(stream, fcntl.F_SETLEASE, fcntl.F_WRLCK)
                cmd = [str(Path(".work", rev).resolve()), "--serve", "--listen", "127.0.0.1:0",
                       "--tenant",m["tenantId"],"--node",m["nodeId"],"--epoch",m["epoch"],
                       "--state",str(tmp_path/rev),"--profile","lan-observe-v1","--image",m["agentImage"],
                       "--executable","/inv-node","--public-key","signer.pub","--peer-policy",policy.name,
                       "--client-ca","ca.pem","--tls-cert","node-cert.pem","--tls-key","node-key.pem"]
                proc = subprocess.Popen(cmd,cwd=folder,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                try:
                    assert opened.wait(5)
                    for ordinal in (1,2):
                        proc.terminate()
                        try:
                            proc.wait(timeout=1)
                            break
                        except subprocess.TimeoutExpired:
                            continue
                    if proc.poll() is None:
                        ordinal = 3
                        proc.kill()
                    stdout, _ = proc.communicate(timeout=5)
                    print(rev, "stop stage (3=KILL)",ordinal,"exit",proc.returncode,"started",bool(stdout),flush=True)
                    actual[rev]=(ordinal,proc.returncode)
                    assert not stdout
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
        finally:
            signal.signal(signal.SIGIO, previous)
    assert actual["a74952de"] == (2,-signal.SIGTERM)
