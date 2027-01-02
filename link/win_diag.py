import subprocess, sys, time, threading
ssh = r'C:\Windows\System32\OpenSSH\ssh.exe'; me = sys.argv[1]; N, P = subprocess.DEVNULL, subprocess.PIPE
def ask(port, most=40):
    r = subprocess.run(['curl.exe', '-s', '-m', str(most), '-o', 'NUL', '-w', '%{http_code} %{time_total} %{errormsg}', '-H', 'Authorization: Bearer GOODTOKEN', f'http://127.0.0.1:{port}/x'], capture_output=True, text=True, stdin=N)
    return r.stdout
def one(name, port, *opts, asks=3, **k):
    args = [ssh, *opts, '-4', '-i', r'C:\diag\id', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=NUL', '-o', 'ExitOnForwardFailure=yes', '-L', f'127.0.0.1:{port}:127.0.0.1:8080', f'sv-screen@{me}']
    p = subprocess.Popen(args, **k); seen = []; t = time.monotonic()
    if p.stderr: threading.Thread(target=lambda: [seen.append((round(time.monotonic() - t, 1), x)) for x in p.stderr], daemon=True).start()
    time.sleep(3)
    for i in range(asks): print(time.strftime('%H:%M:%S'), name, i, '|', ask(port), '| ssh', p.poll(), flush=True)
    p.kill(); return seen
if len(sys.argv) > 2:
    for i in range(3): print(time.strftime('%H:%M:%S'), 'receiver way', i, '|', ask(18082), flush=True)
    sys.exit()
for s, x in one('first: -v NUL pipe -F none', 19001, '-vv', '-F', 'none', '-NT', stdin=N, stdout=N, stderr=P)[-45:]: print('   ', s, x.decode('utf8', 'replace').rstrip())
one('NUL NUL', 19002, '-F', 'none', '-NT', stdin=N, stdout=N, stderr=N)
one('NUL NUL', 19003, '-F', 'NUL', '-NT', stdin=N, stdout=N, stderr=N)
one('alive', 19004, '-v', '-F', 'none', '-NT', '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2', '-o', 'ConnectTimeout=8', stdin=N, stdout=N, stderr=P)
one('alive only', 19005, '-v', '-F', 'none', '-NT', '-o', 'ServerAliveInterval=5', stdin=N, stdout=N, stderr=P)
one('timeout only', 19006, '-v', '-F', 'none', '-NT', '-o', 'ConnectTimeout=8', stdin=N, stdout=N, stderr=P)
