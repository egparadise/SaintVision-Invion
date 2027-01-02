import subprocess, sys, time, threading, os
ssh = r'C:\Windows\System32\OpenSSH\ssh.exe'; me = sys.argv[1]
def one(name, port, *opts, extra=(), **k):
    args = [ssh, *opts, '-F', 'NUL', '-4', *extra, '-i', r'C:\diag\id', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=NUL', '-o', 'ExitOnForwardFailure=yes', '-L', f'127.0.0.1:{port}:127.0.0.1:8080', f'sv-screen@{me}']
    p = subprocess.Popen(args, **k); seen = []
    if p.stderr: threading.Thread(target=lambda: [seen.append(x) for x in p.stderr], daemon=True).start()
    time.sleep(4)
    r = subprocess.run(['curl.exe', '-s', '-m', '5', '-o', 'NUL', '-w', '%{http_code} %{errormsg}', '-H', 'Authorization: Bearer GOODTOKEN', f'http://127.0.0.1:{port}/x'], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    print(name, '|', r.stdout, '| ssh', p.poll(), flush=True); p.kill()
    return b''.join(seen).decode('utf8', 'replace')
N, P = subprocess.DEVNULL, subprocess.PIPE
one('NUL NUL -NT', 19001, '-NT', stdin=N, stdout=N, stderr=N)
one('pipe-stdin NUL -NT', 19002, '-NT', stdin=P, stdout=N, stderr=N)
one('NUL NUL -N', 19003, '-N', stdin=N, stdout=N, stderr=N)
log = open(r'C:\diag\err', 'wb'); one('NUL file -v', 19004, '-v', '-NT', stdin=N, stdout=N, stderr=log)
print(one('NUL pipe -v', 19005, '-v', '-NT', stdin=N, stdout=N, stderr=P)[-1800:])
print(one('pipe pipe -vvv', 19006, '-vvv', '-NT', stdin=P, stdout=N, stderr=P)[-2500:])
