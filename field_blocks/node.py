"""Lines 2637, 2687, 2695, 2698, 1951. Real inv-node, Docker and systemd. Root, disposable runner only."""
import argparse, json, os, pathlib, secrets, subprocess, sys, time

ROOT = pathlib.Path(os.environ["FIELD_HOME"])
PRODUCT, NORMAL = ROOT / "product", ROOT / "normal"
sys.path.insert(0, str(PRODUCT / "tools"))
import node_five_fleet_harness as fleet
from terminal import Terminal, block, check as said, finish

assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
SHA, PYTHON = "17d75f6a6254f92a21f70d2dc54fefe45b324167", "/opt/saintvision/venv/bin/python"
UNIT = pathlib.Path("/etc/systemd/system/saintvision-node.service"); assert not UNIT.exists()
LAN = NORMAL / "deploy/lan"


def check(name, ok, output=""):
    said(name, ok, output)
    for t in TERMINALS: said("     command path unchanged, no other python used", t.untouched())
    TERMINALS.clear()


TERMINALS = []
plain = Terminal.paste
def paste(self, text, **more):
    if "PATH=%s" not in text and self not in TERMINALS: TERMINALS.append(self)
    return plain(self, text, **more)
Terminal.paste = paste


def run(*args, ok=True):
    r = subprocess.run(list(map(str, args)), capture_output=True, text=True)
    assert not ok or r.returncode == 0, (args[:3], r.stderr[-400:])
    return r.stdout.strip()


def docker(*args, **kw): return run("docker", *args, **kw)
def state(c): return docker("inspect", "-f", "{{.State.Status}} {{.HostConfig.RestartPolicy.Name}}", c)
def service(): return [run("systemctl", w, UNIT.name, ok=False) for w in ("is-enabled", "is-active")]


h = fleet.Harness(argparse.Namespace(root=PRODUCT, work=ROOT / "work", output=ROOT / "out", old_node_binary="/none", node_binary=os.environ["NODE_BINARY"],
                                     commands=None, socket_gids=None))
h.work.mkdir(mode=0o755); h.cpu_image_id = docker("image", "inspect", "-f", "{{.Id}}", "alpine:3.21"); h.setup_pki()
slot = "node1"; config = h.work / "nodes" / slot / "config"; address, port, node = h.node_addresses[slot], "18443", h.node_ids[slot]
image = docker("image", "inspect", "-f", "{{.Id}}", "field-node:1"); command = h.node_arguments(slot)


def found(name, *expect, code=0, text="", setup=None):
    """NB-130 is pasted alone, in a terminal of its own."""
    t = Terminal(); setup and t.paste(setup); rc, out = t.paste(block("find-node")); lines = [l.strip() for l in out.splitlines()]
    rows = [l for l in lines if '"/inv-node' in l and l.split(" ")[0] in ("created", "running", "exited", "restarting", "paused", "dead")]
    check("find: " + name, rc == code and text in out and len(rows) == len(expect) and all(any(r.startswith(f"{s} {c} {n} ") for r in rows) for s, c, n in expect), (rc, out))


NO_NODE, NO_DOCKER = "\n중단: 노드 컨테이너를 찾지 못했습니다", "\n중단: Docker에 물어보지 못했습니다"
print("== 2687: which container is the node", flush=True)
found("nothing there at all", code=2, text=NO_NODE)
docker("run", "-d", "--name", "inv-node-lookalike", "--network", "none", "alpine:3.21", "sleep", "900")
found("only another container with such a name", code=2, text=NO_NODE); docker("rm", "-f", "inv-node-lookalike")
found("Docker does not answer", code=2, text=NO_DOCKER, setup="export DOCKER_HOST=unix:///nonexistent")
gid = os.stat("/var/run/docker.sock").st_gid
before = docker("create", "--name", "field-before", "--restart=unless-stopped", "--user", "1000:1000", "--group-add", gid,
                "--mount", f"type=bind,src={config},dst=/config,readonly", "--mount", f"type=bind,src={config/'state'},dst=/state",
                "--mount", "type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock", "-p", f"{address}:{port}:8443", "field-node:1", *command)


def serving(cid):
    docker("start", cid); time.sleep(3)
    assert state(cid).startswith("running") and '"listening"' in docker("logs", cid), docker("logs", cid)[-600:]


serving(before); found("one that runs", ("running", before, "field-before"))
OLD, NEW, PRIVATE = ROOT / "worker-old", ROOT / "worker-new", ROOT / "private"
for d in (OLD, NEW, PRIVATE): d.mkdir(mode=0o700)
plan = PRIVATE / "plan.json"
plan.write_text(json.dumps(dict(name="field-after", hostname="field-node", config=str(config), address=address, port=int(port),
                                reference="field-node:1", image=image, command=command, previous=before))); plan.chmod(0o600)


def node_terminal():
    t = Terminal(); t.paste(block("T0"))
    rc, out = t.paste(block("T4", {"<이 PC의 노드 ID>": node, "<노드 영구 python>": PYTHON, "<노드 영구 LAN 폴더>": str(LAN), "<노드 worker-root>": str(OLD),
                                   "<정기갱신 패키지 폴더>": str(NORMAL), "<비공개 작업 폴더>": str(PRIVATE)}))
    check("values accepted", rc == 0 and "\n중단:" not in out, out)
    return t


print("== 2637: replace the node container", flush=True)
after = lambda: docker("ps", "-aq", "--no-trunc", "--filter", "name=^field-after$")
t = node_terminal()
rc, out = t.paste(block("create-node")); check("refused: the plan is not filled in", rc not in (0, None) and not after(), (rc, out))
create = block("create-node", {"<이 노드의 검토를 마친 생성 계획 JSON 절대 경로>": str(plan)})
rc, out = t.paste(create); check("refused: the old node still runs", rc not in (0, None) and not after() and state(before) == "running unless-stopped", (rc, out))
docker("update", "--restart=no", before); docker("stop", before); check("old node stopped as the text says", state(before) == "exited no")
plan.chmod(0o622); rc, out = t.paste(create); check("refused: others can write the plan", rc not in (0, None) and not after(), (rc, out)); plan.chmod(0o600)
rc, out = t.paste(create); cid = after()
check("created, and its number is shown", rc == 0 and len(cid) == 64 and cid in out, (rc, out))
check("created but not started, Docker does not restart it", bool(cid) and state(cid) == "created no" and state(before) == "exited no")
rc, out = t.paste(create); check("refused: the name is taken; the new one is kept", rc not in (0, None) and after() == cid, (rc, out))
serving(cid); check("the new node serves", state(cid) == "running no")

found("the old one stopped, the new one runs", ("exited", before, "field-before"), ("running", cid, "field-after"))

print("== 2698: is the node really stopped", flush=True)
NONE = "\n실행 중인 작업 컨테이너 없음"
def stopped(name, good, expect=None):
    rc, out = t.paste(block("stopped"))
    check(name, (rc == 0 and "\nexited no" in out and NONE in out) if good else (rc not in (0, None) and NONE not in out and (not expect or expect in out)), (rc, out))
stopped("refused: no container number", False)
t.paste(block("node-number")); stopped("refused: the number is not filled in", False)
number = lambda c: t.paste(block("node-number", {"<위에서 정한 64자 번호>": c}))
number("0" * 64); stopped("refused: no such container", False)
number(before); rc, out = t.paste(block("stopped")); print("     with the old number while the new node runs: exit", rc, "(the text says to use the number that is not stopped)", flush=True)
number(cid); stopped("refused: the node runs", False, "\nrunning no")

print("== 1951: emergency isolation", flush=True)
# The service file is the product's own. The activation papers of a full enrolment are not made here,
# so the service keeps restarting while the real node runs: isolation has to end both.
(OLD / "fixed-host.json").write_text(json.dumps(dict(node=node, workerRoot=str(OLD)))); (OLD / "boot-container").write_text(cid)
for f in OLD.iterdir(): f.chmod(0o600)
UNIT.write_text(run(PYTHON, "-E", "-s", "-c", f"import sys,pathlib; sys.path.insert(0,{str(LAN)!r}); import node_host_boot as b; print(b.unit(pathlib.Path({str(OLD)!r})).decode(),end='')") + "\n")
UNIT.chmod(0o644); run("systemctl", "daemon-reload"); run("systemctl", "enable", "--now", UNIT.name)
armed = lambda: service()[0] == "enabled" and service()[1] in ("active", "activating") and state(cid) == "running no" and not (OLD / "boot-isolated").exists()
check("service armed and node running", armed(), service())
values = {"<현재 역할 PC의 hostname 출력>": os.uname().nodename, "<대상 노드 번호>": node, "<독립 도구 체크아웃>": str(PRODUCT), "<승인 패키지 폴더>": str(NORMAL),
          "<승인 패키지 목록 SHA256>": os.environ["BUNDLE_PIN"], "<기존 작업 폴더>": str(OLD), "<새 작업 폴더>": str(NEW), "<비밀이 없는 작업 사유>": "field block rehearsal"}


def operator(**changed):
    t = Terminal(); t.paste(block("T0"))
    rc, out = t.paste(block("T1", {"<후보 저장소 폴더>": str(ROOT / "operating"), "/opt/saintvision/venv/bin/python": PYTHON, "<최종 승인 SHA 40자>": SHA, "<비공개 작업 폴더>": str(PRIVATE)}))
    assert "\n중단:" not in out, out
    rc, out = t.paste(block("guard", {**values, **changed.get("values", {})})); assert "\nENROLL_HELPERS_DEFINED" in out, out
    return t


SIDE = "<기존이면 old 교체 뒤면 new>"
yes = lambda n: f"{node} {n}"
def no(name, t, side, answer=None):
    rc, out = t.paste(block("isolate", {SIDE: side} if side else {}), answer=answer)
    check("refused: " + name, rc not in (0, None) and '"containerStopped"' not in out and armed(), (rc, out, service()))
t2 = operator()
no("side not filled in", t2, None); no("the other working folder", t2, "new")
no("wrong number", t2, "old", lambda n: f"{node} {(int(n) + 1) % 10000:04d}"); no("number without the node", t2, "old", lambda n: n)
no("another package list", operator(values={"<승인 패키지 목록 SHA256>": "0" * 64}), "old", yes)
no("another PC", operator(values={"<현재 역할 PC의 hostname 출력>": "elsewhere"}), "old", yes)
rc, out = t2.paste(block("isolate", {SIDE: "old"}), answer=yes)
check("isolated", rc == 0 and '{"hostBoot": "inactive-disabled", "action": "isolate", "containerStopped": true}' in out, (rc, out))
check("service off, node stopped, mark kept", service() == ["disabled", "inactive"] and state(cid) == "exited no" and (OLD / "boot-isolated").is_file(), (service(), state(cid)))
run("systemctl", "start", UNIT.name, ok=False); time.sleep(3); check("starting the service by hand does not start the node", state(cid) == "exited no")
run("systemctl", "stop", UNIT.name); run("systemctl", "reset-failed", UNIT.name, ok=False)
rc, out = t2.paste(block("isolate", {SIDE: "old"}), answer=yes); check("isolating again gives the same answer", rc == 0 and '"containerStopped": true' in out and state(cid) == "exited no", (rc, out))

print("== 2687 and 2698 after isolation", flush=True)
found("both stopped", ("exited", before, "field-before"), ("exited", cid, "field-after"))
for c in (before, cid): number(c); stopped("each number in turn: stopped, no work", True)
stopped("stopped and no work", True)
job = docker("run", "-d", "--network", "none", "--name", "inv-" + secrets.token_hex(24), "alpine:3.21", "sleep", "300")
stopped("refused: a work container still runs", False, "\n실행 중인 작업 컨테이너 발견"); docker("rm", "-f", job)
docker("update", "--restart=always", cid); stopped("refused: Docker would restart it", False, "\nexited always"); docker("update", "--restart=no", cid)
t.paste("export DOCKER_HOST=unix:///nonexistent"); stopped("refused: Docker cannot be asked", False); t.paste("unset DOCKER_HOST")
stopped("stopped and no work, again", True)
finish()
