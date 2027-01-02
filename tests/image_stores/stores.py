"""One disposable Linux with Docker 29. The store of Docker is switched on and off around two tools of a user, and the real approved images are loaded in both. Nothing here is a site value."""
import hashlib, json, os, subprocess as sp, sys, time
from pathlib import Path
assert os.environ["TRIAL"] == "disposable" and os.geteuid() == 0
IN = Path("/srv/in"); SHA = os.environ["PRODUCT"]; D = Path("/var/lib/docker"); CONF = Path("/etc/docker/daemon.json")
say = lambda *a: print(*a, flush=True)
def run(*a, ok=(0,)):
    p = sp.run(list(map(str, a)), capture_output=True, text=True, timeout=400)
    if ok is not None and p.returncode not in ok: say("FAIL", a[:6], p.returncode, p.stdout[-800:], p.stderr[-800:]); raise SystemExit(1)
    return p.stdout.strip() if ok is not None else p
d = lambda *a, **k: run("docker", *a, **k)
lines = lambda *a: sorted(d(*a).splitlines())
def check(good, what, *more):
    if not good: say("FAIL", what, *more); raise SystemExit(1)
    say("OK", what, *more)
def stop(): run("systemctl", "stop", "docker.socket", "docker", "containerd")
def start(new):
    CONF.write_text(json.dumps({"features": {"containerd-snapshotter": new}})); run("systemctl", "reset-failed", ok=(0, 1)); run("systemctl", "start", "containerd", "docker")
    for _ in range(60):
        if sp.run(["docker", "info"], capture_output=True).returncode == 0: break
        time.sleep(1)
    got = json.loads(d("info", "--format", "{{json .DriverStatus}}")); is_new = ["driver-type", "io.containerd.snapshotter.v1"] in got
    check(is_new == new, "STORE", "containerd" if new else "classic", d("info", "--format", "{{.Driver}} {{.ServerVersion}}"))
def tree(*tops):   # every regular file of the old store, read while Docker is stopped
    out = {}
    for top in tops:
        for p in sorted(Path(top).rglob("*")):
            if p.is_symlink(): out[str(p)] = "link " + os.readlink(p)
            elif p.is_file(): out[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out
OLD = (D / "image/overlay2", D / "overlay2", D / "containers"); images = {}
for name in ("node", "workload"): images[name] = json.loads((IN / f"reviewed-{name}-linux-amd64/evidence.json").read_bytes()), IN / f"reviewed-{name}-linux-amd64/{name}-image.tar"
manager = json.loads((IN / "approval.json").read_bytes())["manager"]; images["manager"] = manager, next((IN / "manager").rglob("*.tar"))
for name, (row, tar) in images.items(): check(hashlib.sha256(tar.read_bytes()).hexdigest() == row["archive"].removeprefix("sha256:"), "ARCHIVE", name, row["archive"][:8])
def official(new):
    kind, other = ("manifest", "imageId") if new else ("imageId", "manifest")
    for name, (row, tar) in images.items():
        before = lines("image", "ls", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}"); d("image", "load", "-i", tar)
        got = json.loads(d("image", "inspect", row["tag"]))[0]["Id"]; check(got == row[kind], "NUMBER", "containerd" if new else "classic", name, kind, got)
        check(d("image", "inspect", "-f", "{{.Id}}", row[kind]) == got, "FOUND_BY", kind, name)
        p = sp.run(["docker", "image", "inspect", "-f", "{{.Id}}", row[other]], capture_output=True, text=True); say("SEEN", "containerd" if new else "classic", name, "asked by", other, "->", "code", p.returncode, p.stdout.strip() or "not found")
        check(not (p.returncode == 0 and p.stdout.strip() == row[other]), "the other number is never this PC's number", name)
        check(all(x in lines("image", "ls", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}") for x in before), "earlier names stay", name)
    w = images["workload"][0][kind]; cid = d("create", "--network", "none", "--read-only", "--entrypoint", "/usr/local/bin/python3", w, "-c", "print(6*7)")
    check(d("inspect", "-f", "{{.Image}}", cid) == w, "the container reports the same number"); check(d("start", "-a", cid) == "42", "WORKLOAD_RUNS", kind); d("rm", cid)
    m = images["manager"][0][kind]; p = sp.run(["docker", "run", "--rm", "--pull=never", "--network=none", "--entrypoint", "/usr/bin/docker", m, "--version"], capture_output=True, text=True)
    check(p.returncode == 0 and "Docker version" in p.stdout, "MANAGER_RUNS", kind, p.stdout.strip() or p.stderr[-200:])
    n = images["node"][0][kind]; p = sp.run(["docker", "run", "--rm", "--pull=never", "--network=none", n, "--help"], capture_output=True, text=True); check("-image" in p.stdout + p.stderr, "NODE_RUNS", kind)
def tools():   # two tools of a user: one with a named volume and a network, one that keeps data inside the container
    d("run", "-d", "--name", "tool-a", "--network", "user-net", "--restart", "always", "-v", "tool-data:/data", "user-tool:1", "sh", "-c", "echo start >>/data/starts; exec sleep infinity")
    d("run", "-d", "--name", "tool-b", "--restart", "unless-stopped", "-v", "/srv/bind:/bind", "user-tool:2", "sleep", "infinity")
state = lambda: {n: json.loads(d("inspect", n))[0] for n in ("tool-a", "tool-b")}
running = lambda: lines("ps", "--format", "{{.Names}}"); starts = lambda: d("exec", "tool-a", "cat", "/data/starts").count("start")
stop(); start(False)
d("image", "load", "-i", "/srv/in/base.tar"); d("tag", "ubuntu:26.04", "user-tool:1"); made = d("create", "user-tool:1", "true"); d("commit", made, "user-tool:2"); d("rm", made)
Path("/srv/bind").mkdir(); d("network", "create", "user-net"); d("volume", "create", "tool-data"); tools(); d("exec", "tool-b", "sh", "-c", "echo inside >/only-inside"); d("run", "--name", "tool-c", "-v", "/anon", "user-tool:1", "sh", "-c", "echo kept >/anon/x")
official(False); first = state(); old_images = lines("image", "ls", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}"); d("save", "-o", "/srv/tools.tar", "user-tool:1", "user-tool:2"); net = d("network", "inspect", "-f", "{{.Id}}", "user-net")
check(running() == ["tool-a", "tool-b"] and starts() == 1, "BEFORE two tools run")
stop(); before = tree(*OLD); say("FILES_OF_OLD_STORE", len(before)); start(True)
check(lines("ps", "-a", "-q") == [] and lines("image", "ls", "-q") == [], "HIDDEN no container and no image is shown")
check("tool-data" in lines("volume", "ls", "-q") and d("network", "inspect", "-f", "{{.Id}}", "user-net") == net, "SHARED the volume and the network are still there")
check(sp.run(["pgrep", "-f", "sleep infinity"], capture_output=True).returncode == 1, "STOPPED the tools do not run while hidden, restart=always included")
say("SEEN the volume counts as unused:", "tool-data" in lines("volume", "ls", "-q", "-f", "dangling=true"))
official(True)
p = sp.run(["docker", "start", "tool-a"], capture_output=True, text=True); check(p.returncode != 0, "HIDDEN_START_REFUSED", p.stderr.strip()[-90:])
d("image", "load", "-i", "/srv/tools.tar"); tools(); check(running() == ["tool-a", "tool-b"] and starts() == 2, "REMADE both tools run in the new store on the same volume")
check(sp.run(["docker", "exec", "tool-b", "test", "-e", "/only-inside"]).returncode == 1, "LOST_IN_NEW what was written inside the container is not in the remade one")
cid = d("run", "-d", "--name", "node-like", "--network", "none", "--entrypoint", "/usr/local/bin/python3", images["workload"][0]["manifest"], "-c", "import time;time.sleep(900)"); check(running() == ["node-like", "tool-a", "tool-b"], "TOGETHER the tools and a container of the new store run side by side"); second = state()
stop(); after = tree(*OLD); gone = [p for p in before if p not in after]; changed = [p for p in before if p in after and before[p] != after[p]]
check(not gone and not changed, "UNTOUCHED every file of the old store is the same", len(before), "gone", len(gone), "changed", [Path(x).name for x in changed[:5]])
start(False); time.sleep(3); back = state(); check({n: (back[n]["Id"], back[n]["Image"]) for n in back} == {n: (first[n]["Id"], first[n]["Image"]) for n in first}, "BACK the same containers with the same images")
check(lines("image", "ls", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}") == old_images, "BACK every old image and name"); say("SEEN running after going back:", running())
d("start", "tool-a", "tool-b"); check(d("exec", "tool-b", "cat", "/only-inside") == "inside", "BACK what was written inside the container"); check(starts() == 3, "BACK the volume holds what both stores wrote")
stop(); start(True); time.sleep(3); check({n: v["Id"] for n, v in state().items()} == {n: v["Id"] for n, v in second.items()}, "AGAIN the new containers return"); check(cid in lines("ps", "-a", "-q", "--no-trunc"), "AGAIN the workload container returns")
d("rm", "-f", "tool-a", "tool-b", "node-like"); say("PRUNE", d("volume", "prune", "-f").replace("\n", " ")); named = "tool-data" in lines("volume", "ls", "-q"); stop(); start(False); d("rm", "-f", "tool-b"); p = run("docker", "start", "-a", "tool-c", ok=None); say("SEEN volume prune while the old store is hidden: named volume kept", named, "| the hidden container with an unnamed volume starts with code", p.returncode, p.stderr.strip()[-120:])
say("STORES_PASSED", d("info", "--format", "{{.ServerVersion}}"))
