"""NB-443's own Python and NB-444 on one disposable Linux with both real stores. Only how the engine is reached is replaced: a unix socket for the named pipe, and the engine's name. Nothing here is a site value."""
import json, os, re, subprocess as sp, sys, time
from pathlib import Path
assert os.environ["TRIAL"] == "disposable" and os.geteuid() == 0
HERE = Path(__file__).resolve().parent; IN = Path("/srv/in"); CONF = Path("/etc/docker/daemon.json"); BOX = Path("/root/store"); BOX.mkdir(mode=0o700)
say = lambda *a: print(*a, flush=True); blocks = json.loads((HERE / "blocks.json").read_text("ascii"))
def run(*a, ok=(0,), **k):
    p = sp.run(list(map(str, a)), capture_output=True, text=True, timeout=400, **k)
    if ok is not None and p.returncode not in ok: say("FAIL", a[:6], p.returncode, p.stdout[-800:], p.stderr[-800:]); raise SystemExit(1)
    return p
d = lambda *a: run("docker", *a).stdout.strip()
def check(good, what, *more):
    if not good: say("FAIL", what, *more); raise SystemExit(1)
    say("OK", what, *more)
def store(new):
    run("systemctl", "stop", "docker.socket", "docker", "containerd"); CONF.write_text(json.dumps({"features": {"containerd-snapshotter": new}})); run("systemctl", "reset-failed", ok=(0, 1)); run("systemctl", "start", "containerd", "docker")
    check(("io.containerd.snapshotter.v1" in d("info", "--format", "{{json .DriverStatus}}")) == new, "SETTING", "containerd" if new else "classic")
code = re.search(r"\$code = @'\n(.*?)\n?'@\n", blocks["NB-443"], re.S).group(1) + "\n"
for a, b in (('ENGINE="Docker Desktop"', "ENGINE=" + json.dumps(d("info", "--format", "{{.OperatingSystem}}"))), ('return Link(open(PIPE,"r+b",buffering=0))', 'import socket; s=socket.socket(socket.AF_UNIX); s.connect("/var/run/docker.sock"); return Link(s.makefile("rwb",buffering=0))')):
    assert code.count(a) == 1, a; code = code.replace(a, b)
def step(name, want, *marks, inside="none", free="900000000000"):
    p = run("/usr/bin/python3", "-ISB", "-", name, BOX, free, inside, ok=None, input=code); out = p.stdout + p.stderr
    check("SECRET-OF-THE-TOOL" not in out, "no setting of a tool is shown", name) if "SECRET-OF-THE-TOOL" in out else None
    check(p.returncode == want and all(m in out for m in marks), "STEP", name, p.returncode, "|", out.strip().replace("\n", " / ")[-700:]); return out
inspect = lambda n: json.loads(d("inspect", n))[0]
ps = lambda: sorted(d("ps", "--format", "{{.Names}}").splitlines()); every = lambda: sorted(d("ps", "-aq", "--no-trunc").splitlines())
def settings(n):   # read by docker's own client, apart from the block's comparison
    c = inspect(n); h = c["HostConfig"]; f = c["Config"]; net = c["NetworkSettings"]["Networks"]
    return {"image": f["Image"], "env": sorted(f["Env"]), "cmd": f["Cmd"], "entry": f["Entrypoint"] or None, "user": f["User"], "dir": f["WorkingDir"], "labels": f["Labels"] or {}, "host": f["Hostname"] if f["Hostname"] != c["Id"][:12] else "auto", "health": f.get("Healthcheck"), "signal": f.get("StopSignal"),
      "ports": h["PortBindings"] or {}, "open": c["NetworkSettings"]["Ports"] or {}, "restart": h["RestartPolicy"], "memory": h["Memory"], "drop": h["CapDrop"], "readonly": h["ReadonlyRootfs"], "log": h["LogConfig"], "tmpfs": h.get("Tmpfs"), "init": h.get("Init"), "shm": h["ShmSize"],
      "mounts": sorted((m["Type"], m.get("Name", ""), m["Source"], m["Destination"], m["RW"]) for m in c["Mounts"]), "nets": {k: sorted(a for a in v["Aliases"] or [] if a != c["Id"][:12]) for k, v in net.items()}, "ip": {k: (v.get("IPAMConfig") or {}).get("IPv4Address") for k, v in net.items()}, "layers": json.loads(d("image", "inspect", f["Image"]))[0]["RootFS"]["Layers"]}
store(False); d("image", "load", "-i", "/srv/in/base.tar"); Path("/srv/build").mkdir(); Path("/srv/bind").mkdir(); Path("/srv/bind/given").write_text("from the folder")
loop = "echo start >>{}/starts; trap 'exit 0' TERM; while :; do sleep 1 & wait $!; done"
Path("/srv/build/Dockerfile").write_text('FROM ubuntu:26.04\nENV FROM_IMAGE=1\nVOLUME /kept\nWORKDIR /work\nLABEL tool=two\nRUN useradd -m tool\n')
run("docker", "build", "-q", "-t", "user-two", "/srv/build", env=dict(os.environ, DOCKER_BUILDKIT="0")); d("tag", "ubuntu:26.04", "user-one:5")
d("network", "create", "--subnet", "172.30.9.0/24", "user-net"); d("network", "create", "second-net"); d("volume", "create", "tool-data"); d("volume", "create", "mounted")
d("create", "--name", "tool-one", "--network", "user-net", "--ip", "172.30.9.20", "--network-alias", "db", "--restart", "always", "-p", "127.0.0.1:18080:80", "-p", "18443:443/tcp", "-e", "PASSWORD=SECRET-OF-THE-TOOL", "-v", "tool-data:/data", "--mount", "type=volume,source=mounted,target=/mounted,readonly", "--health-cmd", "true", "--health-interval", "5s", "--memory", "200m", "--label", "com.example.project=p", "user-one:5", "sh", "-c", loop.format("/data")); d("network", "connect", "--alias", "db2", "second-net", "tool-one"); d("start", "tool-one")
d("run", "-d", "--name", "tool-two", "--hostname", "fixed", "--restart", "unless-stopped", "-v", "/srv/bind:/bind:ro", "-v", "/plain", "--tmpfs", "/scratch:size=8m", "--cap-drop", "NET_RAW", "--init", "--shm-size", "32m", "--log-opt", "max-size=1m", "user-two", "sh", "-c", loop.format("/kept"))
d("exec", "tool-two", "sh", "-c", "echo plain >/plain/x"); time.sleep(2); first = {n: (inspect(n)["Id"], inspect(n)["Image"]) for n in ("tool-one", "tool-two")}; before = {n: settings(n) for n in first}
check(ps() == ["tool-one", "tool-two"], "BEFORE two tools run"); ids = every()
d("run", "-d", "--name", "third", "user-one:5", "sleep", "1"); step("record", 1, "there are 3 containers, not two"); d("rm", "-f", "third")
step("save", 1, "no record"); out = step("record", 0, "PC5_RECORD WRITTEN", "PC5_INSIDE 0 none"); check(ps() == ["tool-one", "tool-two"] and every() == ids, "READ_ONLY record changed nothing")
check((BOX / "before.json").stat().st_mode & 0o77 == 0 or BOX.stat().st_mode & 0o77 == 0, "the record is for its owner only"); step("new", 1, "the images are not saved"); step("old", 0, "PC5_STORE_OLD classic TOOLS 2")
(BOX / "before.json").rename("/root/clean.json"); d("exec", "tool-two", "sh", "-c", "mkdir -p /opt/own; echo inside >/opt/own/only"); out = step("record", 3, "A /opt/own", "STOP HERE"); inside = re.search(r"PC5_INSIDE \d+ ([0-9a-f]{64})", out).group(1)
step("save", 1, "was not decided"); step("save", 1, "was not decided", inside="0" * 64); step("save", 1, "not enough free space", inside=inside, free="1000"); check(ps() == ["tool-one", "tool-two"], "REFUSED and both tools still run")
d("exec", "tool-two", "touch", "/late"); step("save", 1, "new files appeared only inside", inside=inside); check(ps() == [], "STOPPED after the late file"); step("old", 0, "PC5_STORE_OLD"); check(ps() == ["tool-one", "tool-two"] and {n: inspect(n)["Id"] for n in first} == {n: v[0] for n, v in first.items()}, "OLD the same containers run again")
d("exec", "tool-two", "rm", "/late"); step("save", 0, "PC5_TOOLS_SAVED 2 COPIES 5 STOPPED 2", inside=inside); rows = json.loads((BOX / "copies-1.json").read_text()); looks = {(a, b): run("tar", "-tf", BOX / f).stdout for a, b, f, _, _ in rows}; check(re.search(r"(^|/)starts$", looks["volume", "tool-data"], re.M) and "opt/own/only" in looks["inside", "tool-two"] and sum(bool(re.search(r"(^|/)x$", v, re.M)) for (a, _), v in looks.items() if a == "volume") == 1, "COPIES hold the volumes and what was only inside", [r[0] for r in rows]); starts = Path(d("volume", "inspect", "-f", "{{.Mountpoint}}", "tool-data")) / "starts"; count = starts.read_text().count("start")
step("new", 1, "the store is not changed yet", inside=inside); store(True); check(every() == [], "HIDDEN"); step("old", 1, "not changed back yet"); step("save", 1, "already changed", inside=inside)
for name in ("node", "workload"): d("image", "load", "-i", IN / f"reviewed-{name}-linux-amd64/{name}-image.tar")
d("run", "-d", "--name", "stranger", "--network", "none", "--entrypoint", "/usr/local/bin/python3", "localhost/sv-workload-candidate:" + os.environ["PRODUCT"], "-c", "1"); step("new", 1, "another container is already here", inside=inside); d("rm", "-f", "stranger")
tar = BOX / "tools.tar"; raw = tar.read_bytes(); tar.write_bytes(raw[:-1] + b"x"); step("new", 1, "the saved images changed", inside=inside); tar.write_bytes(raw); check(every() == [], "REFUSED nothing was made")
step("new", 0, "PC5_STORE_NEW containerd TOOLS 2", inside=inside); after = {n: settings(n) for n in first}
for n in first: check(after[n] == before[n], "SAME image, environment, ports, volumes, networks and limits", n, {k: (before[n][k], after[n][k]) for k in before[n] if before[n][k] != after[n][k]})
check(all(inspect(n)["Id"] != first[n][0] for n in first) and starts.read_text().count("start") == count + 1, "CARRIED_ON the volume holds what the earlier container wrote"); check(d("exec", "tool-two", "cat", "/plain/x") == "plain" and d("exec", "tool-two", "cat", "/bind/given") == "from the folder", "CARRIED_ON the unnamed volume and the folder")
check(run("docker", "exec", "tool-two", "test", "-e", "/opt/own/only", ok=None).returncode == 1, "what was only inside is not in the new one"); second = every(); step("new", 0, "PC5_STORE_NEW", inside=inside); check(every() == second, "AGAIN makes nothing more"); step("check", 0, "PC5_STORE_NEW")
def five(pc):
    p = run("bash", "-c", blocks["T0"] + "\n" + blocks["NB-444"].replace("<PC1, PC2, PC3, PC4 중 이 PC>", pc), ok=None); say("NB-444", p.returncode, p.stdout.strip(), p.stderr.strip()[-200:]); return p
p = five("PC2"); check(p.returncode == 0 and re.search(r"^SV_IMAGES PC2 825de23c containerd d5c8091c 3d713bcd$", p.stdout, re.M), "FIVE containerd"); w = "localhost/sv-workload-candidate:" + os.environ["PRODUCT"]; good = json.loads(d("image", "inspect", w))[0]["Id"]; d("tag", "user-one:5", w); p = five("PC2"); check(p.returncode == 2 and "작업 이미지가 승인된 것이 아닙니다" in p.stderr and "SV_IMAGES" not in p.stdout, "FIVE another image under the name is refused"); d("tag", good, w); check(five("PC2").returncode == 0, "FIVE right again")
d("volume", "create", "sv-pc5-fixed"); step("back", 1, "must not be changed any more"); step("record", 1, "must not be changed any more"); check(ps() == ["tool-one", "tool-two"], "REFUSED after the node volume exists"); d("volume", "rm", "sv-pc5-fixed")
d("run", "-d", "--name", "stranger", "--network", "none", "user-one:5", "sleep", "60"); step("back", 1, "would be hidden"); d("rm", "-f", "stranger"); step("back", 0, "PC5_TOOLS_STOPPED 2"); check(ps() == [], "STOPPED before going back")
store(False); step("old", 0, "PC5_STORE_OLD classic TOOLS 2"); check({n: (inspect(n)["Id"], inspect(n)["Image"]) for n in first} == first and {n: settings(n) for n in first} == before, "BACK the same containers, images and settings"); check(d("exec", "tool-two", "cat", "/opt/own/only") == "inside", "BACK what was only inside"); check(ps() == ["tool-one", "tool-two"], "BACK both run")
check(five("PC2").returncode != 0, "FIVE a missing image is refused")
for name in ("node", "workload"): d("image", "load", "-i", IN / f"reviewed-{name}-linux-amd64/{name}-image.tar")
check(re.search(r" classic 942ac125 d7157cbf$", five("PC1").stdout, re.M), "FIVE classic"); say("SWITCH_PASSED", d("info", "--format", "{{.ServerVersion}}"))
