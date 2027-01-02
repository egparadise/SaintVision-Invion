"""A founded node, renewed once and twice, through the product's own boot commands. Disposable hosted runner only."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from founding_linux import docker
from inv.db import Database
from inv.observer_worker import ObservationWorker
from lan_execution import NodeTLSClient
from lan_pilot import tls
from node_host_boot import PURPOSE, UNIT

SLOT = "node2"


def say(*words):
    print("BOOT_FIELD", *words, flush=True)


def check(linux, number):
    r, root = linux.r, linux.workers[SLOT]
    tools, box = r.tmp / "normal/deploy/lan", r.tmp / f"boot-{number}"
    box.mkdir(mode=0o700)
    cid = linux.live[SLOT][0]
    common = ["--worker-root", str(root)]

    def boot(*args):
        done = subprocess.run([sys.executable, str(tools / "node_host_boot.py"), *map(str, args)], capture_output=True, stdin=subprocess.DEVNULL, timeout=150)
        return done.returncode, done.stdout, done.stderr.decode()[-300:].strip()

    def ok(*args):
        code, out, err = boot(*args)
        assert code == 0, (number, args[0], code, err)
        return out

    def no(label, *args):
        code, out, err = boot(*args)
        assert code, (number, label, "was accepted")
        say(number, "REFUSED", label)

    def state():
        return docker("inspect", "--format", "{{.State.Status}} {{.State.StartedAt}}", cid).split(" ")

    def seen():
        db = Database(r.runtime, recovery_epoch=r.epoch)
        return ObservationWorker(db, NodeTLSClient(**{**tls(linux.state), "timeout": 35})).once(r.tenant)["observed"]

    def put(name, raw):
        path = box / name
        path.unlink(missing_ok=True)
        r.put(path, raw)
        return path

    def admitted(tag):
        """Request on the node, admission on the control host, the operator's signature."""
        request = put(tag + "-request", ok("request", *common, "--founding-first"))
        say(number, "OBSERVED", seen())
        document = put(tag + "-grant", ok("admit", "--document", request, "--dsn-file", put(tag + "-dsn", r.runtime.encode())))
        return document, signed(tag, document.read_bytes())

    def signed(tag, raw):
        return put(tag + "-sig", r.operator.sign(PURPOSE.encode() + b"\0" + raw))

    def source():
        done = subprocess.run([sys.executable, str(tools / "worker_leaf_rotation.py"), "inspect-source", *common, "--nonce", secrets.token_hex(32)], capture_output=True, stdin=subprocess.DEVNULL, timeout=90)
        return done.returncode

    def active():
        return subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode == 0

    host = json.loads((root / "fixed-host.json").read_bytes())
    say(number, "GENERATION", host["generation"], "SAME_CONTAINER", host["container"] == cid, "ROTATION", json.loads((root / "leaf-rotation.json").read_bytes())["phase"])
    assert source() == 0
    if number == 2:  # still paused from the first round, as the next renewal requires
        ok("unpause", *common)
        assert source()
        say(number, "RENEWAL_REFUSED_AFTER_UNPAUSE_WITHOUT_ADMISSION")
        ok("pause", *common, "--supervision-only")
        assert source() == 0
        ok("unpause", *common)
    with patch.dict(os.environ), patch("node_fixed_backup.datetime") as clock:
        clock.now.side_effect = lambda zone=None: datetime.fromisoformat(host["expires"]) + timedelta(seconds=1)
        clock.fromisoformat.side_effect = datetime.fromisoformat
        from node_host_boot import pin
        from node_fixed_runtime import context
        for label, call in (("request after the layout approval ended", lambda: pin(root, None)), ("renewal context after the layout approval ended", lambda: context(root))):
            try:
                call()
            except ValueError as error:
                assert "expired" in str(error), error
                say(number, "REFUSED", label)
            else:
                raise AssertionError(label)
    no("lineage of a replaced node", "request", *common, "--previous", "a" * 64)
    document, signature = admitted("first")
    say(number, "READMITTED")
    changed = json.loads(document.read_bytes())
    changed["target"]["node"] = linux.ids["node1"]
    other = put("other-grant", json.dumps(changed, sort_keys=True, separators=(",", ":")).encode())
    no("another node's request", "enable", *common, "--document", other, "--signature", signed("other", other.read_bytes()))
    edited = put("edited-grant", document.read_bytes().replace(b'"purpose"', b' "purpose"', 1))
    no("edited after signing", "enable", *common, "--document", edited, "--signature", signature)
    if number == 1:
        time.sleep(max(0, (datetime.fromisoformat(json.loads(document.read_bytes())["expires"]) - datetime.now(timezone.utc)).total_seconds() + 1))
        no("five minutes passed", "enable", *common, "--document", document, "--signature", signature)
        document, signature = admitted("again")
    ok("enable", *common, "--document", document, "--signature", signature)
    assert active() and state()[0] == "running"
    say(number, "ENABLED")
    say(number, "INSPECT_SOURCE_UNDER_SUPERVISION", "accepted" if source() == 0 else "refused")
    before = state()
    assert json.loads(ok("pause", *common)) == {"hostBoot": "inactive-disabled", "action": "pause", "containerStopped": True}
    assert state()[0] == "exited" and not active()
    # What a reboot would do: the unit's own program, the only thing that could start the node.
    no("start while paused", "watch", *common)
    assert subprocess.run(["systemctl", "is-enabled", "--quiet", UNIT]).returncode and docker("inspect", "--format", "{{.HostConfig.RestartPolicy.Name}}", cid) in ("no", "")
    assert state()[0] == "exited"
    say(number, "PAUSED_STAYS_STOPPED")
    ok("resume", *common)
    for _ in range(60):
        if state()[0] == "running":
            break
        time.sleep(1)
    assert state()[0] == "running" and state()[1] != before[1] and active()
    time.sleep(3)
    say(number, "RESUMED_SAME_CONTAINER OBSERVED", seen())
    assert json.loads(ok("pause", *common, "--supervision-only"))["containerStopped"] is False
    assert source() == 0 and state()[0] == "running"
    say(number, "SUPERVISION_ONLY_OBSERVED_AGAIN", seen())
    if number == 2:
        # The power goes between the second observation and the import: the container is down, nothing supervises it.
        docker("stop", cid)
        no("resume after a power loss without supervision", "resume", *common)
        ok("unpause", *common)
        no("request after a power loss without supervision", "request", *common, "--founding-first")
        say(number, "POWER_LOSS_WITHOUT_SUPERVISION_HAS_NO_PRODUCT_WAY_BACK")
        docker("start", cid)
        time.sleep(3)
        final, sig = admitted("last")
        ok("enable", *common, "--document", final, "--signature", sig)
        docker("kill", cid)
        for _ in range(60):
            if state()[0] == "running":
                break
            time.sleep(1)
        assert state()[0] == "running"
        say(number, "SUPERVISED_NODE_CAME_BACK")
        ok("pause", *common, "--supervision-only")
    assert seen() == 5
    say(number, "DONE")
    if number == 2:
        blocks(linux, root, tools, cid, seen)


def blocks(linux, root, tools, cid, seen):
    """The same turn with the site's own blocks. The PC5 screen and key are answered here; NB-235a itself runs on Windows."""
    import argparse
    from types import SimpleNamespace
    import boot_sign
    from common import PRIVATE, Site
    from node_transition_approval import digest
    from terminal import STEPS
    r, node = linux.r, linux.ids[SLOT]
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    dsn = PRIVATE / "runtime.dsn"
    r.put(dsn, r.runtime.encode())
    word = lambda out, name: next(line.split(" ", 1)[1].strip() for line in out.splitlines() if line.startswith(name + " "))
    step = lambda s: {"look, pause, resume, alone, clear 가운데 하나": s}
    first = {"첫 창설 노드면 founding, 교체한 노드면 이전 컨테이너 ID 64자": "founding"}

    def signature(raw, sha):
        folder = Path(tempfile.mkdtemp(dir=PRIVATE))
        r.put(folder / "grant.json", raw)
        evidence = SimpleNamespace(digest=digest, operator_key=lambda: r.operator, exclusive=lambda path, data: r.put(path, data))
        args = argparse.Namespace(folder=folder, pc3_sha256=sha, slot=SLOT, tenant=r.tenant, epoch=r.epoch, node=node, container=cid)
        with patch("builtins.input", lambda _: "SIGN " + SLOT):
            boot_sign.sign(args, evidence, lambda path, **kw: path, Path("/root/no-key-here"))
        return (folder / "grant.sig").read_bytes().hex()

    try:
        with Site() as on_node, Site(pc3=True) as pc3:
            on_node.helper("NB-T4", {"이 PC의 노드 ID": node, "노드 영구 python": sys.executable, "노드 영구 LAN 폴더": tools, "노드 worker-root": root,
                                     "정기갱신 패키지 폴더": r.tmp / "normal", "비공개 작업 폴더": PRIVATE})
            on_node.no("not registered", "NB-235b", step("pause"), "멈추지 않았습니다", 3)
            on_node.ok("NB-235b", step("clear"), "BOOT_MARK_CLEARED")
            out = on_node.ok("NB-10a", first, "BOOT_REQUEST_SHA")
            seen()
            asked = {"노드 화면의 BOOT_REQUEST 뒤의 글자 전체": word(out, "BOOT_REQUEST"), "노드 화면의 BOOT_REQUEST_SHA 64자": word(out, "BOOT_REQUEST_SHA"),
                     "이번에 등록하는 노드 ID": node, "PC3 비공개 런타임 DSN 파일": dsn}
            lan = {"<PC3 영구 LAN 폴더>": tools}
            plain = pc3.ok
            pc3.no("another node", "NB-10b", {**asked, "이번에 등록하는 노드 ID": linux.ids["node1"]}, "다른 노드의 요청", 2, bare=lan)
            pc3.no("another hash", "NB-10b", {**asked, "노드 화면의 BOOT_REQUEST_SHA 64자": "0" * 64}, "화면의 해시와 다릅니다", 2, bare=lan)
            out = plain("NB-10b", asked, "BOOT_GRANT_SHA", bare=lan)
            grant, sha = word(out, "BOOT_GRANT"), word(out, "BOOT_GRANT_SHA")
            import base64
            back = {"PC3 화면의 BOOT_GRANT 뒤의 글자 전체": grant, "PC3 화면의 BOOT_GRANT_SHA 64자": sha, "PC5 화면의 BOOT_SIGNATURE 뒤의 128자": signature(base64.b64decode(grant), sha)}
            on_node.no("another signature", "NB-10c", {**back, "PC5 화면의 BOOT_SIGNATURE 뒤의 128자": "0" * 128})
            on_node.ok("NB-10c", back, "BOOT_REGISTERED")
            on_node.no("still registered", "NB-235b", step("clear"), "아직 등록된 노드", 3)
            on_node.ok("NB-235b", step("pause"), "NODE_PAUSED")
            on_node.no("stopped", "NB-235b", step("alone"), "꺼져 있습니다", 3)
            on_node.ok("NB-235b", step("look"), "노드=exited no 자동=disabled")
            on_node.ok("NB-235b", step("resume"), "NODE_RESUMED")
            time.sleep(3)
            assert seen() == 5
            on_node.ok("NB-235b", step("alone"), "NODE_UNSUPERVISED")
            on_node.ok("NB-235b", step("clear"), "BOOT_MARK_CLEARED")
            assert seen() == 5
    finally:
        print(STEPS.read_text(encoding="utf-8") if STEPS.exists() else "no steps", flush=True)
    say("BLOCKS_DONE")
