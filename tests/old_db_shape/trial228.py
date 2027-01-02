"""Old node programs that really run: they hold the new node's port and come back after Docker restarts. Disposable GitHub machine only; names and numbers are made up."""
import os, pty, re, select, subprocess, sys, time
from pathlib import Path
if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid(): sys.exit("disposable hosted machine only")
HERE = Path(__file__).resolve().parent; HOST = os.uname().nodename; PORT = "18555"
IMAGE = "postgres@sha256:ab8380566c3ea09690a9ecaa85a59d82bfc6eb86744151a2a54335866c83a3e9"
def sh(*a, ok=True):
    done = subprocess.run(a, capture_output=True, text=True, timeout=200)
    assert not ok or done.returncode == 0, (a[:5], done.stderr[-600:])
    return done.stdout.strip() if ok else done
def block(step, pin="none"):
    text = (HERE / "NB-228a.bash").read_text("utf-8")
    for k, v in (("STEP", step), ("PIN", pin)):
        text, n = re.subn(rf"(?m)^{k}='<[^'\n]*>'", f"{k}='{v}'", text); assert n == 1, k
    script = HERE / ".run228"; script.write_text((HERE / "before/NB-T0.bash").read_text("utf-8") + "\n" + text, "utf-8")
    pid, fd = pty.fork()
    if not pid: os.execl("/bin/bash", "bash", str(script))
    out, asked, end = b"", 0, time.time() + 240
    while True:
        assert select.select([fd], [], [], max(0, end - time.time()))[0], out.decode(errors="replace")
        try: part = os.read(fd, 65536)
        except OSError: break
        if not part: break
        out += part
        m = re.search(r"번호 (\d{4}): ", out.decode("utf-8", "replace"))
        if m and not asked: asked = 1; os.write(fd, f"{HOST} {m[1]}\n".encode())
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]); os.close(fd)
    return status, out.decode("utf-8", "replace").replace("\r\n", "\n")
def want(name, step, marker, status=0, pin="none"):
    got, out = block(step, pin); assert got == status and re.search(marker, out, re.M) and f"종료 코드 {status}" in out, (name, got, out)
    print("PASS", name, flush=True); return out
def running(): return set(sh("docker", "ps", "--format", "{{.Names}}").splitlines())
def restart_docker():
    sh("systemctl", "restart", "docker"); time.sleep(8); return running()
def new_node(): return sh("docker", "run", "-d", "--name", "new-node", "-p", "127.0.0.1:" + PORT + ":9", "--entrypoint", "sleep", IMAGE, "infinity", ok=False)
node = Path("/srv/inv-node"); node.write_text("#!/bin/sh\ntrap 'exit 0' TERM\nwhile :; do sleep 1 & wait $!; done\n"); node.chmod(0o755)
sh("docker", "pull", "-q", IMAGE)
for name, port in (("old-node-a", PORT), ("old-node-b", "18556")):
    sh("docker", "run", "-d", "--name", name, "--restart", "unless-stopped", "-p", f"127.0.0.1:{port}:9", "-v", f"{node}:/inv-node:ro", "--entrypoint", "/inv-node", IMAGE)
sh("docker", "create", "--name", "old-node-c", "--restart", "unless-stopped", "-v", f"{node}:/inv-node:ro", "--entrypoint", "/inv-node", IMAGE)
both = {"old-node-a", "old-node-b"}
assert restart_docker() == both; clash = new_node(); assert clash.returncode and "already" in clash.stderr, clash
sh("docker", "rm", "-f", "new-node"); print("PASS without the block they come back and the new node cannot take the port", flush=True)
pin = re.search("OLD_NODE_PIN ([0-9a-f]{64})", want("look", "look", "^OLD_NODE_PIN"))[1]; assert running() == both
want("another pin stops nothing", "stop", "중단", 3, "0" * 64); assert running() == both
want("stop", "stop", "^OLD_NODE_STOPPED 3 ", pin=pin); assert not running()
assert restart_docker() == set(); print("PASS stopped ones stay stopped after Docker restarts", flush=True)
first = new_node(); assert first.returncode == 0, first
assert running() == {"new-node"}; print("PASS the new node takes the port", flush=True); sh("docker", "rm", "-f", "new-node")
key = Path("/etc/saintvision/founding-node/key"); key.parent.mkdir(parents=True); key.write_text("x")
want("back refuses once a new key exists", "back", "새 키가 있습니다", 3); assert not running(); key.unlink()
want("back", "back", "^OLD_NODE_RESTORED"); assert running() == both and restart_docker() == both
print("NB228A_PASS", flush=True)
