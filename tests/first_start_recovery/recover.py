"""pytest plugin: a founding whose first start is lost twice, kept, succeeded and made again with the pasted blocks.

Round 1 loses node5 after it started and before its receipt; round 2 leaves node1 with an empty first record.
The ten-minute approval wait is passed in the fixture's database, as the product's own founding test does. The first two
plans last twelve minutes instead of four hours, set before anything is approved; that expiry then really passes.
"""
from datetime import datetime, timedelta, timezone
import gc
import json
import os
from pathlib import Path
import re
import shutil
import site
import subprocess
import time

from base64 import b64encode  # noqa: F401
from cryptography import x509
import psycopg
from psycopg.conninfo import make_conninfo

import field_nodes as fn
import first_start as fs
from common import PY, REPO, Site, note
from field_lines import LOGIN
from founding_linux import Linux, docker, tool, TRUST, digest, canonical
from terminal import block

HERE = Path(__file__).parent
TOOL = HERE / "first_start_recovery.py"
TOP, VOLUME = Path("/srv/saintvision-node"), Path("/var/lib/docker/volumes/sv-pc5-fixed/_data")
CUT, WIN = Path("/root/cut"), Path("/root/windows")
HAND, PLANS = Path("/etc/saintvision/handover"), Path("/etc/saintvision/founding-plans")
TOGETHER = os.environ.get("RECOVERY_CASE") == "together"  # every running node, the database and the storage lose power at once
LOSSES = (("node3", "killed"), ("node5", "empty")) if TOGETHER else (("node5", "killed"), ("node1", "empty"))
REVIVED = []
LIMITED = "control-plane-approval-only"
BLANKS_B = ("승인한 plan47.py의 절대 경로", "관리 DSN 파일의 절대 경로")
SLOTS = ("node1", "node2", "node3", "node4", "node5")
STEP = "stop, keep, names 중 하나. 다섯 자리가 모두 같은 단계를 마친 뒤 다음으로"
OP, IMAGE = "NB-206이 낸 작업 번호 UUID", "승인된 노드 이미지의 sha256: ID"
TOOLPATH = "first_start_recovery.py의 절대 경로"
NOW_SHA = "따로 적어 둔 창설 원문의 SHA-256 64자"

# The power goes at the worst moment: the node has written its first record, the product has not written its receipt.
HOOK = '''
import os
if os.geteuid() == 0 and os.path.exists("/root/cut/target"):
    import json, subprocess, time
    plain = subprocess.run
    cid, mode = open("/root/cut/target").read().split()
    def watched(args, *more, **kw):
        got = plain(args, *more, **kw)
        if isinstance(args, list) and args[:1] == ["/usr/bin/docker"] and "start" in args[2:4] and args[-1] == cid:
            host = args[:args.index("start")]
            mounts = json.loads(plain([*host, "inspect", "--format", "{{json .Mounts}}", cid], capture_output=True, check=True).stdout)
            source = next(m["Source"] for m in mounts if m["Destination"] == "/state")
            path = source + ("/config/state" if source.endswith("/_data") else "") + "/journal/.peer-policy"
            end = time.monotonic() + 20
            while not (os.path.exists(path) and os.path.getsize(path)):
                assert time.monotonic() < end
                time.sleep(0.01)
            plain([*host, "kill", cid], capture_output=True, check=True)
            if mode == "empty":
                os.truncate(path, 0)
        return got
    subprocess.run = watched
'''


def documents(self, doc, cli, leaves):
    self.cli = cli
    return fn.documents(self, doc, cli, leaves)


def pwsh(name, values, wanted="", good=True, lost=None):
    text = block(name, values).replace("npipe:////./pipe/dockerDesktopLinuxEngine", fs.SOCKET)
    if lost:  # the process is gone right before this line of the block
        assert text.count(lost) == 1, lost
        text = text.replace(lost, "[Environment]::Exit(137)\n" + lost)
    script = fs.WORK / (name + ".ps1")
    script.write_text(text, encoding="utf-8")
    got = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-File", str(script)], capture_output=True, stdin=subprocess.DEVNULL, timeout=600,
                         env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "ProgramFiles": str(WIN / "program"), "USERPROFILE": str(WIN),
                              "SystemRoot": str(WIN), "PYTHONPATH": str(REPO / "deploy/lan"), "NO_COLOR": "1", "POWERSHELL_TELEMETRY_OPTOUT": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    out = (got.stdout + got.stderr).decode(errors="replace")
    if (got.returncode == 0) != good or fs.flat(wanted) not in fs.flat(out):
        note("FAIL", name, got.returncode, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-1200:])
        raise AssertionError(name)
    note("OK" if good else "REFUSED", name, wanted[:60])
    return out


def states(cids):
    return {s: docker("inspect", "--format", "{{.State.Status}} {{.State.Pid}} {{.State.StartedAt}}", c) for s, c in cids.items()}


def start152(self, doc, values, slot, mode):
    """NB-152 whole; the node of one slot is lost right after its start."""
    self.r.put(fs.WORK / "founding.json", canonical(doc))
    values = {**values, NOW_SHA: digest(canonical(doc))}
    if slot:
        self.r.put(CUT / "target", f"{self.field['cid'][slot]} {mode}".encode())
    code, out = fs.pwsh("NB-152", values)
    running = re.findall(r"(?m)^(node\d) running [0-9a-f]{64}\r?$", out)
    assert len(re.findall(r"(?m)^(node\d) verified ", out)) == 5, (code, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-900:])
    (CUT / "target").unlink(missing_ok=True)
    if not slot:
        for _ in range(3):  # the documented second paste, when a healthy node was only looked at too early
            if code == 0:
                break
            note("FACT NB-152 pasted again at", SLOTS[len(running)])
            code, out = fs.pwsh("NB-152", values)
            running = re.findall(r"(?m)^(node\d) running [0-9a-f]{64}\r?$", out)
        assert code == 0 and "FIVE_NODES_STARTED" in out, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-900:]
        return note("OK NB-152 five nodes")
    assert code and running == list(SLOTS[:SLOTS.index(slot)]), (code, running)
    now = states(self.field["cid"])
    assert all(now[s].startswith("running ") for s in running) and now[slot].startswith("exited 0 ")
    assert all(now[s].startswith("created ") for s in SLOTS[SLOTS.index(slot) + 1:])
    base = VOLUME if slot == "node5" else TOP / slot
    assert (base / "worker/founding-start.json").exists() and not (base / "worker/founding-start.done").exists()
    size = (base / "config/state/journal/.peer-policy").stat().st_size
    assert (size == 0) == (mode == "empty")
    with Site() as t:
        fs.look(self, t, slot, good=False)
    code, out = fs.pwsh("NB-152", values)
    assert code and "FIVE_NODES_STARTED" not in out and states(self.field["cid"]) == now
    note("FACT lost", slot, mode, "first record bytes", size, "; NB-152 refuses to go on; running", *running)


def power(self, doc, zero):
    """All that runs is killed at once, Docker starts again, and only the services that PC3 starts itself come back."""
    running = [s for s, v in states(self.field["cid"]).items() if v.startswith("running ")]
    others = ["annotator", "saintvision-postgres", "saintvision-minio"]
    # The fixture's own long connections die with the database too; the test, not the product, joins them again.
    open_ = [(c, make_conninfo(c.info.dsn, password=c.info.password), c.autocommit) for c in gc.get_objects() if isinstance(c, psycopg.Connection) and not c.closed]
    docker("kill", *[self.field["cid"][s] for s in running], *others)
    for slot, name in zero:
        path = (VOLUME if slot == "node5" else TOP / slot) / "config/state/journal" / name
        assert path.stat().st_size
        os.truncate(path, 0)
    subprocess.run(["systemctl", "restart", "docker"], check=True, timeout=120)
    docker("start", *others)
    for _ in range(60):
        if not subprocess.run(["docker", "exec", "saintvision-postgres", "pg_isready", "-h", "127.0.0.1", "-U", "postgres"], capture_output=True).returncode:
            break
        time.sleep(1)
    for c, dsn, auto in open_:
        fresh = psycopg.connect(dsn, autocommit=auto)
        c.pgconn, c._prepared = fresh.pgconn, type(c._prepared)()
        REVIVED.append(fresh)
        assert c.execute("SELECT 1").fetchone() == (1,)
    self.untouched = {n: docker("inspect", "--format", "{{.Id}} {{.State.Status}} {{.State.StartedAt}}", n) for n in others}
    now = states(self.field["cid"])
    assert len(running) > 1 and not any(v.startswith("running ") for v in now.values())
    code, out = fs.pwsh("NB-152", {**self.values152, NOW_SHA: digest(canonical(doc))})
    assert code and "FIVE_NODES_STARTED" not in out and states(self.field["cid"]) == now
    note("FACT power lost at once:", *running, "and the database and the storage; empty afterwards:", *[s + "/" + n for s, n in zero], "; NB-152 starts nothing")


def fifth(self, pin):
    """NB-151c whole, lost at every step that lasts. Docker Desktop is answered by this machine's Docker, Windows by pwsh."""
    import pc5_manager
    from lan_pki import private_pem
    home, work = Path("/etc/saintvision"), self.field["work"]
    (WIN / "System32").mkdir(parents=True)
    (WIN / "System32/tar.exe").symlink_to("/usr/bin/tar")
    (WIN / "SaintVisionIssuance").mkdir()
    subprocess.run(["mount", "--bind", str(home), str(WIN / "SaintVisionIssuance")], check=True)  # one folder under both names, and no link
    (WIN / "program/Docker/Docker/resources/bin").mkdir(parents=True)
    (WIN / "program/Docker/Docker/resources/bin/docker.exe").symlink_to("/usr/bin/docker")
    self.servers["node5"].server_close()
    key, tar, limits = work / "node5-key.pem", work / "bundles/node5.tar", self.limits / "node5.json"
    self.r.put(key, private_pem(self.keys["node5"]))
    self.manager = dict(nodes=self.ids, hosts={}, managerImage=docker("image", "inspect", "-f", "{{.Id}}", "layout-manager:trial"), generation=1, previous=None)
    self.r.put(home / "relay.json", canonical(self.manager))
    self.r.put(home / "operator-node5/operator.pub", (TRUST / "operator.pub").read_bytes())
    sha, limits_sha = digest(self.founding.read_bytes()), digest(limits.read_bytes())
    self.values151 = given = {fn.PYTHON: PY, "후보 저장소 폴더의 절대 경로": REPO, "옮겨 온 node5.tar의 절대 경로": tar, "PC3 화면에서 적은 이 묶음의 해시": pin,
             "이 PC에서 만든 node-key.pem의 절대 경로": key, "이 노드용으로 승인된 limits.json의 절대 경로": limits, "따로 적어 둔 limits.json의 SHA-256 64자": limits_sha,
             NOW_SHA: sha, IMAGE: self.node_image, "승인된 작업 이미지의 sha256: ID": self.job_image, "서버 설정과 같은 실행 프로필 이름": fn.PROFILE, "작업 이미지 안의 실행 파일 절대 경로": "/probe"}
    node, stage = home / "node5", home / f"node5.new-{sha[:16]}"

    def lost(before):
        pwsh("NB-151c", given, good=False, lost=before)

    def no(wanted):
        pwsh("NB-151c", given, wanted, good=False)

    def bad_records():
        """Empty, cut, of another founding, longer, a folder, a link: none of them lets the block create or say it is done."""
        mark, aside, were = stage / "imported", stage / "aside", docker("ps", "-aq", "--no-trunc")
        mark.rename(aside)
        for put in (lambda: mark.write_text(""), lambda: mark.write_text(sha[:63]), lambda: mark.write_text("0" * 64), lambda: mark.write_text(sha + "\n"), mark.mkdir, lambda: mark.symlink_to(aside)):
            put()
            out = pwsh("NB-151c", given, "이번 창설의 것이 아니거나 깨졌습니다", good=False)
            assert "NODE_CREATED" not in out and docker("ps", "-aq", "--no-trunc") == were
            mark.rmdir() if mark.is_dir() and not mark.is_symlink() else mark.unlink()
        aside.rename(mark)
    containers, volumes = docker("ps", "-aq", "--no-trunc"), docker("volume", "ls", "-q").split()
    for label in ((), ("--label", "saintvision.founding=" + "0" * 64)):
        docker("volume", "create", "--driver", "local", *label, "sv-pc5-fixed")
        no("이번 창설이 만든 것이 아닙니다")
        assert not node.exists() and not stage.exists()
        docker("volume", "rm", "sv-pc5-fixed")
    for step in ("  & $tarExe -xf $tar -C $stage", "  Copy-Item -Force -LiteralPath $limits", "  [IO.Directory]::Move($ready, $node)"):
        lost(step)
        assert not node.exists() and docker("volume", "ls", "-q").split() == volumes
    lost("if ($volume -ceq 'none')")
    assert len(list(node.iterdir())) == 7 and docker("volume", "ls", "-q").split() == volumes
    (node / "limits.json").rename(home / "limits-aside")
    no("이 창설의 것이 아니거나 모자랍니다")
    (home / "limits-aside").rename(node / "limits.json")
    lost("$find = {")
    assert set(docker("volume", "ls", "-q").split()) - set(volumes) == {"sv-pc5-fixed"} and not any(VOLUME.iterdir())
    seen = []
    for step in (1, *[2] * 7):  # first a file that never got its name, then one more finished file each time
        *head, image = pc5_manager.manager(self.manager, setup=True, source=node)
        got = subprocess.run([*head, "--mount", f"type=bind,source={HERE}/cut_import.py,target=/cut.py,readonly", "--entrypoint", "/usr/local/bin/python", image, "-B", "/cut.py", str(step),
                              pc5_manager.PREFIX + "import-node5", self.ids["node5"], sha, self.node_image, self.job_image, fn.PROFILE, "/probe", limits_sha],
                             capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        assert got.returncode == 137, (step, got.returncode, got.stderr[-300:])
        seen.append(sum(p.is_file() for top in ("config", "etc") for p in (VOLUME / top).rglob("*")))
    assert seen == list(range(8)), seen
    cert = VOLUME / "config/node-cert.pem"
    cert.rename(VOLUME / "aside")
    shutil.copy2(VOLUME / "config/client-ca.pem", cert)
    no("자료를 넣지 못했습니다")
    cert.unlink()
    (VOLUME / "aside").rename(cert)
    stage.rmdir()  # a whole node folder of this founding without its preparation folder
    lost("      $done = $imported")
    lost("    & $python -B tools/pc5_manager.py create-founding")
    assert docker("ps", "-aq", "--no-trunc") == containers and (stage / "imported").read_text() == sha
    bad_records()
    node.rename(home / "node5-aside")
    no("넣었다는 기록이 있는데")
    (home / "node5-aside").rename(node)
    docker("create", "--name", "foreign", "-v", "sv-pc5-fixed:/x", self.job_image)
    no("이번 창설의 것이 아니거나")
    docker("rm", "foreign")
    name = "saintvision-" + self.ids["node5"].lower()
    plan, sock = json.loads((VOLUME / "etc/node-transition-approval/create-founding.json").read_bytes()), "/var/run/docker.sock"
    *head, image = pc5_manager.manager(self.manager)
    inside = [*head[1:], "--entrypoint", "/usr/bin/docker", image]  # the docker program the product itself creates with
    mounts = ["--mount", "type=volume,src=sv-pc5-fixed,dst=/config,volume-nocopy,volume-subpath=config,readonly", "--mount", "type=volume,src=sv-pc5-fixed,dst=/state,volume-nocopy,volume-subpath=config/state"]
    for who, cli in (("host", []), ("manager", inside)):  # the same words, as each program sends them
        docker(*cli, "create", "--name", "spec", *mounts, self.job_image)
        note("FACT mounts", who, docker(*cli, "version", "--format", "{{.Client.Version}}"), json.dumps([m.get("VolumeOptions") for m in json.loads(docker("inspect", "spec"))[0]["HostConfig"]["Mounts"]]))
        docker("rm", "spec")
    for extra, network, memory in (((), "bridge", "128m"), (("--cap-add", "NET_ADMIN"), "bridge", "128m"), ((), "none", "128m"), ((), "bridge", "256m")):
        docker(*inside, "create", "--name", name, "--network", network, "--user", "1000:1000", "--read-only", "--cap-drop", "ALL", *extra, "--security-opt", "no-new-privileges", "--restart=no",
               "--log-driver=json-file", "--log-opt=max-size=5m", "--log-opt=max-file=3", "--memory", memory, "--cpus", "0.5", "--pids-limit", "64", "--group-add", str(os.stat(sock).st_gid),
               *mounts,
               "--mount", f"type=bind,src={sock},dst={sock},bind-propagation=rprivate", "-p", f"{plan['address']}:{plan['port']}:8443", self.node_image, *plan["command"])
        if (extra, network, memory) == ((), "bridge", "128m"):  # the very options of the product: what is refused below is refused for its one difference
            pwsh("NB-151c", given, "NODE_CREATED node5")
        else:
            no("STOP port or limits differ")
        docker("rm", name)
    docker("create", "--name", name, "--network", "none", self.job_image)  # the product stops after it marked the folders
    no("컨테이너를 만들지 못했습니다")
    docker("rm", name)
    assert docker("ps", "-aq", "--no-trunc") == containers
    lost("    $made = @(& $find)")
    cid, = set(docker("ps", "-aq", "--no-trunc").split()) - set(containers.split())
    bad_records()
    (stage / "imported").rename(stage / "aside")
    no("자료를 넣었다는 기록이 없습니다")
    (stage / "aside").rename(stage / "imported")
    docker("create", "--name", "foreign", "-v", "sv-pc5-fixed:/x", self.job_image)
    no("하나로 확인하지 못했습니다")
    docker("rm", "foreign")
    before = {p: (p.lstat().st_ino, p.lstat().st_mtime_ns) for p in VOLUME.rglob("*")}
    for _ in range(2):
        out = pwsh("NB-151c", given, "NODE_CREATED node5")
        assert re.findall(r"(?m)^([0-9a-f]{64})\r?$", out) == [cid]
    assert before == {p: (p.lstat().st_ino, p.lstat().st_mtime_ns) for p in VOLUME.rglob("*")}
    assert docker("inspect", "--format", "{{.State.Status}}", cid) == "created" and set(docker("ps", "-aq", "--no-trunc").split()) == {cid, *containers.split()}
    self.field["cid"]["node5"] = cid
    got = subprocess.run([PY, "-B", str(REPO / "tools/pc5_manager.py"), "trust-operator", "--pin", (TRUST / "operator.spki-sha256").read_text().strip()], capture_output=True,
                         stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO / "deploy/lan"), "PYTHONDONTWRITEBYTECODE": "1"})
    assert got.returncode == 0, got.stderr[-300:]
    note("OK NB-151c lost before, inside and after the copy, at each of seven files in the volume, and after the creation; the same paste ends with the one container")


def first(self, doc):
    (packages := Path(site.getsitepackages()[0])).joinpath("recovery_hook.pth").write_text("import recovery_hook\n")
    (packages / "recovery_hook.py").write_text(HOOK)
    CUT.mkdir(mode=0o700)
    self.values152 = fs.prepare(self, doc)
    given = json.loads((fs.WORK / "pc5.json").read_bytes())
    *head, image, entry = given["routes"]["node5"]
    inside = "/usr/local/lib/python3.12/site-packages/"
    given["routes"]["node5"] = [*head, "-v", f"{packages}/recovery_hook.pth:{inside}recovery_hook.pth:ro", "-v", f"{packages}/recovery_hook.py:{inside}recovery_hook.py:ro",
                                "-v", "/root/cut:/root/cut:ro", image, entry]
    self.r.put(fs.WORK / "pc5.json", json.dumps(given).encode())
    docker("run", "-d", "--name", "annotator", "--network", "none", "-v", "annotations:/data", "--entrypoint", "sleep", "postgres:16", "7200")
    self.untouched = {n: docker("inspect", "--format", "{{.Id}} {{.State.Status}} {{.State.StartedAt}}", n) for n in ("annotator", "saintvision-postgres", "saintvision-minio")}
    start152(self, doc, self.values152, *LOSSES[0])
    if not TOGETHER:
        was = states(self.field["cid"])
        pwsh("NB-151c", self.values151, "이미 켜진 적이 있습니다", good=False)
        assert states(self.field["cid"]) == was


def conditions(self, doc, number):
    """NB-206, and the refusals that leave every node as it is."""
    given = {"지금 창설 원문 파일의 절대 경로": self.founding, NOW_SHA: digest(self.founding.read_bytes()), "admin.dsn이 있는 보호된 상태 폴더의 절대 경로": self.state,
             "처음 조사한 공개 자료 폴더의 절대 경로": self.public, "처음 만든 증거 폴더의 절대 경로": self.evidence, "발급 계획을 요청할 사람의 번호 UUID": self.r.person}
    before = states(self.field["cid"]) if number else None
    with Site(pc3=True) as t:
        if number == 1:
            docker("start", "saintvision-control-plane")
            t.no("the server runs", "NB-206", given, "서버 정지가 맞지", 3)
            docker("stop", "saintvision-control-plane")
            docker("run", "-d", "--name", LIMITED, "--network", "none", "--entrypoint", "sleep", "postgres:16", "300")
            t.no("a restricted server nobody recorded", "NB-206", given, "STOP untracked approval server", 3)
            docker("rm", "-f", LIMITED)
        # The first founding never had a restricted server; the succession left one, stopped and recorded.
        for name in {1: ("saintvision-worker", "saintvision-observer"), 2: (LIMITED,)}.get(number, ()):  # each alone, by a stand-in with its name
            docker("rename", name, name + "-kept")
            docker("run", "-d", "--name", name, "--network", "none", "--entrypoint", "sleep", "postgres:16", "300")
            t.no(name + " runs", "NB-206", given, "STOP writer missing or not stopped", 3)
            docker("rm", "-f", name)
            docker("rename", name + "-kept", name)
        rows = fs.ledger(self)
        if number == 1:
            t.no("another founding hash", "NB-206", {**given, NOW_SHA: "0" * 64}, "해시가 적은 값과", 2)
            other = self.r.tmp / "other-evidence"
            shutil.copytree(self.evidence, other)
            changed = json.loads((other / "confirmed.json").read_bytes())
            changed["node1"], changed["node2"] = changed["node2"], changed["node1"]
            self.r.put(other / "confirmed.json", canonical(changed))
            t.no("other evidence", "NB-206", {**given, "처음 만든 증거 폴더의 절대 경로": other}, "승계 준비 명령이 거절", 3)
        shown = t.ok("NB-206", given, "RECOVERY_CONDITIONS_OK " + doc["operation"])
    assert ("지났음" if number == 0 else "아직 아님") in shown
    assert (number == 0 or states(self.field["cid"]) == before) and fs.ledger(self) == rows
    note("OK conditions read; no node and no table changed")


def linux(self, doc, slot, step, **change):
    return {STEP: step, fn.SLOTS: slot, OP: doc["operation"], fn.CID: self.field["cid"][slot], IMAGE: self.node_image, TOOLPATH: TOOL, fn.PYTHON: PY, **change}


def pc5(self, doc, step):
    return {STEP: step, OP: doc["operation"], "NB-151c가 낸 컨테이너 번호 64자": self.field["cid"]["node5"], IMAGE: self.node_image,
            "승인된 PC5 관리 이미지의 sha256: ID": self.manager["managerImage"], "NB-151b가 낸 FOUNDING_COPY의 절대 경로": fs.WORK / "founding.json",
            NOW_SHA: digest(canonical(doc)), TOOLPATH: TOOL}


def cut(self, doc, slot, when, step="keep"):
    """The same call as the block, lost at its next lasting step."""
    tail = [step, "--slot", slot, "--operation", doc["operation"], "--container", self.field["cid"][slot], "--image", self.node_image]
    if slot == "node5":
        run = os.urandom(32).hex()
        args = ["/usr/bin/docker", "run", "--rm", "--pull=never", "--network=none", "--read-only", "--user=0:0", "--security-opt=no-new-privileges", "--cap-drop=ALL",
                "--cap-add=DAC_OVERRIDE", "--label", "saintvision.first-start-recovery=" + run, "--mount", f"type=volume,source=sv-pc5-fixed,target={VOLUME},volume-nocopy",
                "--mount", "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock", "--mount", f"type=bind,source={TOOL},target=/recover.py,readonly",
                "--mount", f"type=bind,source={HERE}/cut.py,target=/cut.py,readonly", "--mount", f"type=bind,source={fs.WORK}/founding.json,target=/founding.json,readonly",
                "--entrypoint", "/usr/local/bin/python", self.manager["managerImage"], "-I", "-B", "/cut.py", when, "/recover.py", *tail,
                "--founding-sha256", digest(canonical(doc)), "--run", run]
    else:
        args = [PY, "-I", "-B", str(HERE / "cut.py"), when, str(TOOL), *tail]
    got = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
    assert got.returncode == 137 and not got.stdout, (slot, when, got.returncode, got.stderr[-300:])


def everything(slot, kept=None):
    if slot == "node5":
        roots = [kept / n for n in ("config", "worker", "create-founding.json")] if kept else \
            [VOLUME / n for n in ("config", "worker", "etc/node-transition-approval/create-founding.json")]
    else:
        roots = [kept / "node" if kept else TOP / slot]
    return {(i, p.relative_to(r).as_posix()): (p.lstat().st_ino, p.lstat().st_mode, p.lstat().st_uid, p.lstat().st_gid, digest(p.read_bytes()) if p.is_file() else "")
            for i, r in enumerate(roots) for p in [r, *r.rglob("*")]}


def held(worker):
    """Each of the product's two locks in turn, held by the product's own code while the caller pastes a block."""
    from node_fixed_runtime import exclusive
    from node_host_container import boot_lock
    for name, take in (("leaf-rotation.lock.v4", lambda: exclusive(worker / "leaf-rotation.lock")), ("boot.lock", lambda: boot_lock(worker))):
        with take():
            yield name


def put_away(self, doc, number):
    cids, rows = dict(self.field["cid"]), fs.ledger(self)
    if number == 1:  # what the product's own look at a node leaves behind
        from node_fixed_runtime import exclusive
        for root in (TOP / "node2/worker", VOLUME / "worker"):
            with exclusive(root / "leaf-rotation.lock"):
                pass
    volumes, before = docker("volume", "ls", "-q"), states(cids)
    saved, present = {s: everything(s) for s in SLOTS}, set(docker("ps", "-aq", "--no-trunc").split())
    kept = {s: (VOLUME if s == "node5" else TOP) / f"kept-{doc['operation']}-{s}" for s in SLOTS}
    with Site() as t:
        if number == 1 and not TOGETHER:
            t.no("a running node is not kept", "NB-207", linux(self, doc, "node1", "keep"), "STOP the container is not stopped", 3)
            t.no("another slot's container", "NB-207", linux(self, doc, "node1", "stop", **{fn.CID: cids["node2"]}), "STOP another container was recorded", 3)
            t.no("another operation", "NB-207", linux(self, doc, "node1", "stop", **{OP: "0" * 8 + doc["operation"][8:]}), "STOP another founding operation", 3)
            t.no("another image", "NB-207", linux(self, doc, "node1", "stop", **{IMAGE: self.job_image}), "STOP address, port or image", 3)
            lock = TOP / "node1/worker/leaf-rotation.lock.v4"
            self.r.put(lock, b"x")
            t.no("a lock file that is not empty", "NB-207", linux(self, doc, "node1", "stop"), "STOP the lock file is not", 3)
            lock.rename(lock.with_name("leaf-rotation.json"))
            t.no("a node that went further", "NB-207", linux(self, doc, "node1", "stop"), "STOP this node went further", 3)
            lock.with_name("leaf-rotation.json").unlink()
            docker("create", "--name", "foreign", "-v", f"{TOP}/node1/config:/x", self.job_image)
            t.no("a foreign container on the folder", "NB-207", linux(self, doc, "node1", "stop"), "STOP another container uses", 3)
            docker("rm", "foreign")
            for label, mount in (("the folder above all nodes", f"{TOP}:/x"), ("the disk's own root", "/:/x:ro"), ("a folder deep inside", f"{TOP}/node1/config/state:/x")):
                docker("create", "--name", "foreign", "-v", mount, self.job_image)
                t.no(label, "NB-207", linux(self, doc, "node1", "stop"), "STOP another container uses", 3)
                docker("rm", "foreign")
            docker("volume", "create", "--driver", "local", "-o", "type=none", "-o", "o=bind", "-o", f"device={TOP}", "foreign-folder")
            docker("create", "--name", "foreign", "-v", "foreign-folder:/x", self.job_image)
            t.no("a volume that stands for the folder", "NB-207", linux(self, doc, "node1", "stop"), "STOP another container uses", 3)
            docker("rm", "foreign")
            docker("volume", "rm", "foreign-folder")
            docker("create", "--name", "foreign", "-v", "/var/lib/docker:/x:ro", self.job_image)
            pwsh("NB-208", pc5(self, doc, "stop"), "STOP another container uses", good=False)
            docker("rm", "foreign")
            t.no("a changed tool", "NB-207", linux(self, doc, "node1", "stop", **{TOOLPATH: HERE / "cut.py"}), "검토된 파일과", 2)
        elif number == 2:  # the first founding's number, and its containers' numbers, no longer fit
            t.no("the founding before this one", "NB-207", linux(self, doc, "node2", "stop", **{OP: self.gone["operation"]}), "STOP this node is already being kept", 3)
            t.no("a container of the founding before", "NB-207", linux(self, doc, "node2", "stop", **{fn.CID: self.gone["cid"]["node2"]}), "STOP another container was recorded", 3)
        assert states(cids) == before and {s: everything(s) for s in SLOTS} == saved
        busy = "STOP another tool is working on this node"
        if number == 1 and not TOGETHER:  # the product's own locks are really held by another process of this machine: no node changes
            running = states(cids)
            assert not (TOP / "node1/worker/leaf-rotation.lock.v4").exists()
            for lock in held(TOP / "node2/worker"):
                t.no("stop while " + lock + " is held", "NB-207", linux(self, doc, "node2", "stop"), busy, 3)
            for _ in held(VOLUME / "worker"):
                pwsh("NB-208", pc5(self, doc, "stop"), busy, good=False)
            assert states(cids) == running and {s: everything(s) for s in SLOTS} == saved and running["node2"].startswith("running")
        for slot in SLOTS[:4]:
            t.ok("NB-207", linux(self, doc, slot, "stop"), "RECOVERY_STOPPED " + slot)
        pwsh("NB-208", pc5(self, doc, "stop"), "RECOVERY_STEP_OK stop node5")
        now = states(cids)
        assert all(now[s].split()[0] == ("created" if before[s].startswith("created") else "exited") and now[s].split()[1] == "0" for s in SLOTS), now
        saved = {s: everything(s) for s in SLOTS}  # a stopped node has closed its files
        if number == 1:
            for lock in held(TOP / "node2/worker"):
                t.no("keep while " + lock + " is held", "NB-207", linux(self, doc, "node2", "keep"), busy, 3)
            for _ in held(VOLUME / "worker"):
                pwsh("NB-208", pc5(self, doc, "keep"), busy, good=False)
            assert states(cids) == now and {s: everything(s) for s in SLOTS} == saved and not any(k.exists() for k in kept.values())
        for slot, steps in (("node3", 3), ("node5", 5)):
            cut(self, doc, slot, "before")
            assert not kept[slot].exists() and cids[slot] in docker("ps", "-aq", "--no-trunc")
            cut(self, doc, slot, "after")
            assert kept[slot].exists() and cids[slot] in docker("ps", "-aq", "--no-trunc")
            if slot == "node3":
                whole = (kept[slot] / "inspect.json").read_bytes()
                (kept[slot] / "inspect.json").write_bytes(whole + b" ")
                t.no("a changed record", "NB-207", linux(self, doc, slot, "keep"), "STOP the stored record differs", 3)
                assert cids[slot] in docker("ps", "-aq", "--no-trunc")
                (kept[slot] / "inspect.json").write_bytes(whole)
                lock = TOP / slot / "worker/leaf-rotation.lock.v4"
                lock.rename(CUT / "lock")
                t.no("a recorded node without its lock", "NB-207", linux(self, doc, slot, "keep"), "STOP a lock of the recorded node is missing", 3)
                assert not lock.exists() and cids[slot] in docker("ps", "-aq", "--no-trunc")
                (CUT / "lock").rename(lock)
            for left in range(steps - 1):
                cut(self, doc, slot, "after")
                assert cids[slot] not in docker("ps", "-aq", "--no-trunc")
            moved = kept[slot] / ("worker" if slot == "node5" else "node/worker")  # the worker has left its first place: its locks went with it
            assert moved.exists()
            for _ in held(moved):
                if slot == "node5":
                    pwsh("NB-208", pc5(self, doc, "keep"), busy, good=False)
                else:
                    t.no("going on while a lock is held in the kept place", "NB-207", linux(self, doc, slot, "keep"), busy, 3)
            note("OK", slot, "lost before the record and after each of", steps, "lasting steps; the block goes on")
        for slot in SLOTS[:4]:
            t.ok("NB-207", linux(self, doc, slot, "keep"), "RECOVERY_KEPT " + slot)
        t.ok("NB-207", linux(self, doc, "node1", "keep"), "RECOVERY_KEPT node1")
        t.no("stopping what is kept", "NB-207", linux(self, doc, "node1", "stop"), "STOP this node is already being kept", 3)
    for _ in range(2):
        out = pwsh("NB-208", pc5(self, doc, "keep"), "RECOVERY_STEP_OK keep node5")
        assert "RECOVERY_KEPT node5" in out
    assert present - set(docker("ps", "-aq", "--no-trunc").split()) == set(cids.values()) and docker("volume", "ls", "-q") == volumes
    for slot in SLOTS:
        assert not (TOP / slot).exists() or slot == "node5"
        found = everything(slot, kept[slot])
        assert found == saved[slot], (slot, sorted(str(k) for k in found.keys() ^ saved[slot].keys()), [k for k in found if found[k] != saved[slot].get(k)][:5])
        key = (kept[slot] / ("config" if slot == "node5" else "node/config") / "node-key.pem")
        assert oct(key.stat().st_mode & 0o777) == "0o400" and key.stat().st_uid == 1000 and oct(kept[slot].stat().st_mode & 0o777) == "0o700"
        body = key.read_bytes().splitlines()[1]
        assert all(body not in (kept[slot] / n).read_bytes() and (kept[slot] / n).stat().st_mode & 0o777 == 0o600 for n in
                   ("target.json", "inspect.json", "stdout.log", "stderr.log", "diff.txt", "tree.json"))
    assert {n: docker("inspect", "--format", "{{.Id}} {{.State.Status}} {{.State.StartedAt}}", n) for n in self.untouched} == self.untouched and fs.ledger(self) == rows
    self.gone = dict(operation=doc["operation"], cid=cids, kept=kept, doc=json.loads(canonical(doc)))
    note("OK five nodes kept with every file, owner and mode; five containers left Docker, no volume, other container or table changed")


def names(self, doc, number):
    """The fixed hand-over folders of this founding leave their names. One machine plays PC3 and PC5 here."""
    hand, win = Path("/etc/saintvision/handover"), Path("/etc/saintvision/handover-kept") / doc["operation"]
    bundles, plan = self.field["work"] / ("bundles" if number == 1 else f"bundles-{number - 1}"), TRUST / "founding" / doc["operation"] / "plan.json"

    def fill():
        for name, files in (("plan-full", [plan]), ("history-full", [plan]), ("bundles", sorted(bundles.glob("*.tar")))):
            for path in files:
                self.r.put(hand / name / ("history.json" if name == "history-full" else path.name), path.read_bytes())
        for path in sorted(self.limits.iterdir()):
            self.r.put(hand / "limits" / path.name, path.read_bytes())
        for folder in (hand, *hand.iterdir()):
            folder.chmod(0o700)
    fill()
    if number == 2:
        with Site(pc3=True) as t:
            t.no("the plan before is still in its place", "NB-220a", plan47(self, self.founding), "PLAN47_STOP", 1)
        assert not PLANS.exists()
    with Site() as t:
        whole = (hand / "plan-full/plan.json").read_bytes()
        self.r.put(hand / "plan-full/plan.json", canonical({**json.loads(whole), "operation": "0" * 8 + doc["operation"][8:]}))
        t.no("a plan of another founding", "NB-207", linux(self, doc, "node3", "names"), "STOP the plan is of another founding", 3)
        assert len(list(hand.iterdir())) == 4 and not win.exists()
        self.r.put(hand / "plan-full/plan.json", whole)
        own = (hand / "limits/node3.json").read_bytes()
        self.r.put(hand / "limits/node3.json", own + b" ")
        t.no("other limits than the kept node had", "NB-207", linux(self, doc, "node3", "names"), "STOP the limits differ from the kept node", 3)
        assert len(list(hand.iterdir())) == 4 and not win.exists()
        self.r.put(hand / "limits/node3.json", own)
        cut(self, doc, "node3", "after", "names")
        t.ok("NB-207", linux(self, doc, "node3", "names"), "RECOVERY_NAMES_FREE node3")
        t.ok("NB-207", linux(self, doc, "node3", "names"), "RECOVERY_NAMES_FREE node3")
        assert [x.name for x in hand.iterdir()] == ['limits'] and len(list(win.iterdir())) == 3
        fill()
        t.no("both places", "NB-207", linux(self, doc, "node3", "names"), "STOP a hand-over folder is in both places", 3)
    shutil.rmtree(win)  # the same folders once more, now as PC5's
    shutil.rmtree(hand / "history-full")
    own = (hand / "limits/node5.json").read_bytes()
    self.r.put(hand / "limits/node5.json", own + b" ")
    pwsh("NB-208", pc5(self, doc, "names"), "한도 파일이 보관한 노드의 것과 다릅니다", good=False)
    assert len(list(hand.iterdir())) == 3 and not win.exists()
    self.r.put(hand / "limits/node5.json", own)
    for _ in range(2):
        pwsh("NB-208", pc5(self, doc, "names"), "RECOVERY_NAMES_FREE node5")
    assert [x.name for x in hand.iterdir()] == ['limits'] and len(list(win.iterdir())) == 2
    note("OK the fixed hand-over names are free, nothing was deleted by the blocks")


def clean(where):
    """NB-220 wants a product copy with nothing added outside fieldtrial. Say at once which step added something."""
    got = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--untracked-files=all", "--ignored", "--", ".", ":(top,exclude)fieldtrial"],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    if got:
        note("FAIL the product copy has other files", where, *got[:12])
    assert not got, where


def plan47(self, previous):
    path = REPO.parent / "plan47.py"
    self.r.put(path, (HERE / "plan47.py").read_bytes())
    return {"승인한 plan47.py의 절대 경로": path, "관리 DSN 파일의 절대 경로": self.dsn, "공개 자료 폴더의 절대 경로": self.public,
            "근거 폴더의 절대 경로": self.evidence, "요청자 UUID": self.r.person, "최초이면 none, 승계이면 앞 founding.json의 절대 경로": previous}


def succeed(self, doc, number):
    """The product's own commands, as SEQUENCE 4.4 lists them: plan, approval, six leaves, assemble, approval, succeed."""
    from importlib import import_module
    issue = import_module("contracts.proposed.fleet5-node-ca-founding.prepare_leaf")
    r, cli, previous = self.r, self.cli, self.founding
    count = self.count
    r.put(TRUST / "founding" / doc["operation"] / "approval.json", previous.read_bytes())
    prior = cli("status")["predecessor"]
    assert prior["phase"] == "switched" and prior["operation"] == doc["operation"]
    left = (datetime.fromisoformat(doc["expires"]) - datetime.now(timezone.utc)).total_seconds()
    time.sleep(max(0, left) + 2)
    note("FACT waited for the predecessor's own expiry", f"{max(0, left):.0f}s")
    begun = time.monotonic()
    self.values152[fs.FOUNDED] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conditions(self, doc, 0)
    self.initial = False
    public = r.tmp / f"public-{number}"
    shutil.copytree(self.public, public)
    common = ["--public", public, "--dsn-file", self.dsn, "--evidence", self.evidence, "--previous", previous]
    out = r.tmp / f"plan-{number}"
    if number == 1:
        tool("founding_prepare", "plan", *common, "--requester", r.person, "--out", out)
    else:
        out = HAND / "plan-full"
        with Site(pc3=True) as t:
            stray = REPO / "tools/stray.txt"
            stray.write_text("x")
            t.no("another file in the product copy", "NB-220a", plan47(self, previous), "", 2)
            stray.unlink()
            assert not PLANS.exists() and not out.exists() and (REPO / "fieldtrial/s12.py").exists()
            made = t.ok("NB-220a", plan47(self, previous), "PLAN47_READY")
        self.plan47 = dict(re.findall(r"(?m)^(OPERATION|ORIGINAL_SHA256|PLAN_SHA256) (\S+?)\r?$", made))
    plan = json.loads((out / "plan.json").read_bytes())
    if number == 1:
        plan["expires"] = (datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=12)).isoformat()
        r.put(out / "plan.json", canonical(plan))
    home = TRUST / "founding" / plan["operation"]
    for name in ("plan.json", "legacy.json", "use01b.json"):
        for folder in (public, home):
            r.put(folder / name, (out / name).read_bytes())
    doc.update(operation=plan["operation"], planDigest=digest(canonical(plan)), predecessor=prior)
    asked = cli
    if number == 2:
        source = json.loads((PLANS / plan["operation"] / "original/plan.json").read_bytes())
        end = datetime.fromisoformat(source["expires"])
        was, now = source["renewal"], plan["renewal"]
        times = [(w["controlExpiry"], *w["nodeExpiries"].values()) for w in (was, now)]
        assert self.plan47 == dict(OPERATION=plan["operation"], PLAN_SHA256=digest(canonical(plan)), ORIGINAL_SHA256=digest(canonical(source)))
        assert {datetime.fromisoformat(x) for x in times[0]} == {end + timedelta(hours=67)} and {datetime.fromisoformat(x) for x in times[1]} == {end + timedelta(hours=43)}
        assert {**source, "renewal": now} == plan and timedelta(hours=3, minutes=50) < end - datetime.now(timezone.utc) < timedelta(hours=4)
        self.original = {p.name: p.read_bytes() for p in (PLANS / plan["operation"] / "original").iterdir()}

        def asked(action, *more):
            if action != "register":
                return cli(action, *more)
            with Site(pc3=True) as t:
                given = {k: v for k, v in plan47(self, previous).items() if k in BLANKS_B}
                t.no("another digest", "NB-220b", {**given, "NB-220a의 OPERATION": plan["operation"], "대조한 PLAN_SHA256": "0" * 64}, "PLAN47_STOP")
                shown = t.ok("NB-220b", {**given, "NB-220a의 OPERATION": plan["operation"], "대조한 PLAN_SHA256": digest(canonical(plan))}, "PLAN47_REGISTERED")
            answer, = [json.loads(line) for line in shown.replace("\r", "").splitlines() if line.startswith("{") and "documentId" in line]
            assert answer["sha256"] == digest(canonical(plan))
            return answer
    proof = r.review(asked, public / "plan.json", doc, "leaf-issuance")
    for folder in (public, home):
        r.put(folder / "plan-signatures.json", proof)
    for slot, csr in self.csrs.items():
        role = "CP" if slot == "control" else slot
        cert = issue.issue_checked(self.issuer[0], role, csr, (public / "chain.pem").read_bytes(), canonical(plan), proof, TRUST, datetime.now(timezone.utc))
        r.put(public / (plan["operation"] + "-" + role + ".pem"), cert)
        x509.load_pem_x509_certificate(cert)
    time.sleep(1.05)
    final = r.tmp / f"final-{number}"
    tool("founding_prepare", "assemble", *common, "--out", final)
    path = final / "founding.json"
    value = json.loads(path.read_bytes())
    assert value["predecessor"] == prior
    doc.clear()
    doc.update(value)
    assert r.review(cli, path, doc, "founding-succeed") == b"{}"
    assert cli("status")["predecessor"] == prior  # nothing is committed until the operator says so
    cli.__closure__[cli.__code__.co_freevars.index("approval_path")].cell_contents = path
    cli("succeed")
    assert cli("switched")["ok"]
    self.initial, self.founding, self.channel_version = True, path, number + 1
    self.deadline = datetime.fromisoformat(doc["expires"])
    self.stop_end = datetime.fromisoformat(json.loads((r.window / "stopped.json").read_bytes())["expires"])
    was = self.gone["doc"]
    assert doc["controlCertificate"] != was["controlCertificate"] and all(doc["members"][s]["leaf"] != was["members"][s]["leaf"] for s in SLOTS)
    note("OK succeeded", number, "two approvals, new stop evidence", self.count - count, "times, six new leaves, channel version", number + 1, f"{time.monotonic() - begun:.0f}s without the waits")


def old_refused(self, doc):
    """A copy of the kept node1 is started by the test only, to see what both sides say about it."""
    from inv.db import Database
    from inv.node_channels import ChannelProof
    from lan_execution import NodeTLSClient, NodeChannels, NodePrincipal
    from lan_pilot import tls
    copy, was = Path("/root/old-copy"), self.gone["doc"]
    subprocess.run(["cp", "-a", str(self.gone["kept"]["node1"] / "node/config"), str(copy)], check=True)
    row, = json.loads((b"[" + (self.gone["kept"]["node1"] / "inspect.json").read_bytes() + b"]"))
    member = was["members"]["node1"]
    address = member["endpoint"].removeprefix("https://")
    docker("run", "-d", "--name", "old-copy", "--user", "1000:1000", "--read-only", "--cap-drop", "ALL", "--group-add", str(os.stat("/var/run/docker.sock").st_gid),
           "-v", f"{copy}:/config:ro", "-v", f"{copy}/state:/state", "-v", "/var/run/docker.sock:/var/run/docker.sock", "-p", address + ":8443",
           self.node_image, *row["Config"]["Cmd"])
    before = self.r.tmp / "old-control.pem"
    self.r.put(before, (TRUST / "founding" / was["operation"] / "material/control-cert.pem").read_bytes())
    files = tls(self.state)
    old, new = NodeTLSClient(**{**files, "certificate_file": str(before), "timeout": 8}), NodeTLSClient(**{**files, "timeout": 8})
    pin = ChannelProof(was["tenant"], member["id"], was["epoch"], 1, member["endpoint"], member["leaf"])
    current = NodeChannels(Database(self.r.runtime, recovery_epoch=self.r.epoch)).snapshot(NodePrincipal(was["tenant"], member["id"]), observation_only=True)  # dispatch stays stopped; this is the observer's read
    assert current.certificate_sha256 == doc["members"]["node1"]["leaf"] != member["leaf"] and current.version == 2

    def ask(client, channel):
        try:
            return "answered" if client.probe(channel, {"nonce": os.urandom(32).hex()})["nodeId"] == member["id"] else "other"
        except Exception as error:
            return f"{type(error).__name__} {getattr(error, 'code', '')}".strip()
    for _ in range(40):
        if (got := ask(old, pin)) == "answered":
            break
        time.sleep(0.25)
    note("FACT the old pair before succession:", got)
    a, b, c = got, ask(old, current), ask(new, pin)
    note("FACT old node against the database's new channel:", b, "; old node against the new server certificate:", c)
    assert a == "answered" and b != "answered" and c != "answered"
    docker("rm", "-f", "old-copy")
    shutil.rmtree(copy)
    note("OK the old node and the old certificates are refused on both sides after the succession")


def again(self, doc, number, slot=None, mode=None):
    from lan_pki import private_pem
    work, out = self.field["work"], self.field["work"] / f"bundles-{number}"
    with Site(pc3=True) as t:
        shown = t.ok("NB-149", {"창설 원문 파일의 절대 경로": self.founding, "admin.dsn이 있는 보호된 상태 폴더의 절대 경로": self.state, "새로 만들 보호 폴더의 절대 경로": out}, "NODE_BUNDLES_READY")
    sums = {m[2]: m[1] for m in re.finditer(r"([0-9a-f]{64})  (node\d)\.tar", shown)}
    self.field["cid"] = {}
    for s in SLOTS[:4]:
        with Site() as t:
            shown = t.ok("NB-150", {fn.SLOTS: s, "옮겨 온 묶음 파일의 절대 경로": out / (s + ".tar"), "PC3 화면에서 적은 이 묶음의 해시": sums[s],
                                    "이 PC에서 만든 node-key.pem의 절대 경로": work / (s + "-key.pem"), "이 PC의 public 폴더에 있는 자리.argv.json의 절대 경로": self.public / (s + ".argv.json"),
                                    IMAGE: self.node_image, "서버 설정과 같은 실행 프로필 이름": fn.PROFILE, "승인된 작업 이미지의 sha256: ID": self.job_image,
                                    "작업 이미지 안의 실행 파일 절대 경로": "/probe", "이 노드용으로 승인된 limits.json의 절대 경로": self.limits / (s + ".json"),
                                    "따로 적어 둔 limits.json의 SHA-256 64자": digest((self.limits / (s + ".json")).read_bytes()), fn.TOOLS: REPO / "tools", fn.PYTHON: PY}, "NODE_CREATED")
        self.field["cid"][s] = re.search(r"NODE_CREATED node\d \S+ ([0-9a-f]{64})", shown)[1]
    key = work / "node5-key.pem"
    self.r.put(key, private_pem(self.keys["node5"]))
    given = {fn.PYTHON: PY, "후보 저장소 폴더의 절대 경로": REPO, "새로 옮겨 온 node5.tar의 절대 경로": out / "node5.tar", "PC3 화면에서 적은 새 묶음의 해시": sums["node5"],
             "이 PC에서 만든 node-key.pem의 절대 경로": key, "이 노드용으로 승인된 limits.json의 절대 경로": self.limits / "node5.json",
             "따로 적어 둔 limits.json의 SHA-256 64자": digest((self.limits / "node5.json").read_bytes()), "따로 적어 둔 승계 원문의 SHA-256 64자": digest(canonical(doc)),
             IMAGE: self.node_image, "승인된 작업 이미지의 sha256: ID": self.job_image, "서버 설정과 같은 실행 프로필 이름": fn.PROFILE, "작업 이미지 안의 실행 파일 절대 경로": "/probe"}
    pwsh("NB-151c", self.values151, "승계한 창설은 NB-209로", good=False)
    if number == 1:  # lost at every step that lasts; the same paste goes on, or says what it found
        home, half = WIN / "SaintVisionIssuance/node5", "  Copy-Item -Force -LiteralPath $limits"
        before = docker("ps", "-aq", "--no-trunc")
        pwsh("NB-209", given, good=False, lost=half)
        assert not home.exists()
        pwsh("NB-209", given, good=False, lost="  [IO.Directory]::Move($ready, $node)")
        assert not home.exists()
        pwsh("NB-209", given, good=False, lost="Push-Location $repo")
        assert len(list(home.iterdir())) == 7 and not (VOLUME / "config").exists()
        (home / "limits.json").rename(home.parent / "limits-aside")
        pwsh("NB-209", given, "node5 폴더가 이 승계의 것이 아니거나 모자랍니다", good=False)
        (home.parent / "limits-aside").rename(home / "limits.json")
        pwsh("NB-209", given, good=False, lost="    New-Item -ItemType Directory -Path $imported")
        assert (VOLUME / "config/node-key.pem").exists()
        name = "saintvision-" + self.ids["node5"].lower()
        docker("create", "--name", name, "--network", "none", self.job_image)  # the product stops after it marked the folders
        pwsh("NB-209", given, "컨테이너를 만들지 못했습니다", good=False)
        docker("rm", name)
        assert docker("ps", "-aq", "--no-trunc") == before
        note("OK NB-209 lost half filled, before and after its folder was placed, after the import, and inside the creation; the same paste goes on")
    shown = pwsh("NB-209", given, "NODE_CREATED node5")
    self.field["cid"]["node5"] = re.search(r"(?m)^([0-9a-f]{64})\r?$", shown)[1]
    assert "CONTAINER " + self.field["cid"]["node5"] in pwsh("NB-209", given, "컨테이너가 이미 있습니다", good=False)
    assert not set(self.field["cid"].values()) & set(self.gone["cid"].values())
    start152(self, doc, self.values152, slot, mode)
    if slot and TOGETHER:
        power(self, doc, (("node1", ".peer-policy"), ("node4", ".peer-policy"), ("node4", "identity.json")))


def node(self, slot, doc, nonce):
    if not hasattr(self, "field"):
        fn.start, fn.fifth = first, fifth
        began = time.monotonic()
        clean("before the blocks")
        fn.prepare(self, doc)
        if TOGETHER:
            power(self, doc, (("node2", "identity.json"),))
        clean("after the first start")
        for number, lost in ((1, LOSSES[1]), (2, ())):
            conditions(self, doc, number)
            clean("after conditions")
            put_away(self, doc, number)
            clean("after put_away")
            names(self, doc, number)
            clean("after names")
            succeed(self, doc, number)
            clean("after succeed")
            if number == 1:
                old_refused(self, doc)
            again(self, doc, number, *lost)
            clean("after again")
            note("FACT round", number, f"ends at {time.monotonic() - began:.0f}s")
        fn.close(self, doc)
    return (self.state / "founding" / doc["operation"] / "observations" / (self.ids[slot] + ".json")).read_bytes()


def small_job(self):
    """The founding is complete here. The new server and the new nodes meet once more."""
    from inv.db import Database
    from inv.observer_worker import ObservationWorker
    from lan_execution import NodeTLSClient
    from lan_pilot import tls
    import psycopg
    ObservationWorker(Database(self.r.runtime, recovery_epoch=self.r.epoch), NodeTLSClient(**tls(self.state))).once(self.r.tenant)
    with psycopg.connect(self.r.owner) as c:
        rows = dict(c.execute("SELECT node_id,status FROM inv.nodes WHERE tenant_id=%s", (self.r.tenant,)).fetchall())
    assert {rows[i] for i in self.ids.values()} == {"online"}, rows
    place = PLANS / self.plan47["OPERATION"]
    assert {p.name: p.read_bytes() for p in (place / "original").iterdir()} == self.original and sorted(p.name for p in PLANS.iterdir()) == [place.name]
    note("OK the second succession used the 47-hour plan with the product's own four hours; the original is as it was made")
    note("OK complete, channel version", self.channel_version, "; all five registered nodes answer the server and are online")
    note("recovery PASS")


assert LOGIN
Linux.node, Linux.documents, Linux.small_job = node, documents, small_job
