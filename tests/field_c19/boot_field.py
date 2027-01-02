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

from common import Site
from founding_linux import docker
from inv.db import Database
from inv.observer_worker import ObservationWorker
from lan_execution import NodeTLSClient
from lan_pilot import tls
from node_host_boot import PURPOSE, UNIT

SLOT, FOUR, LAST = "node2", ["node1", "node2", "node3", "node4"], []


def say(*words):
    print("BOOT_FIELD", *words, flush=True)


def leaf(linux, slot):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    binding = json.loads((linux.workers[slot] / "fixed-host.json").read_bytes())
    return x509.load_pem_x509_certificate((Path(binding["configSource"]) / "node-cert.pem").read_bytes()).fingerprint(hashes.SHA256()).hex()


def again(linux, slot, action, **other):
    """The field tool on one node PC."""
    import node_return
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    given = {**dict(node=linux.ids[slot], tenant=linux.r.tenant, epoch=linux.r.epoch, container=linux.live[slot][0], checked=now), **other}
    given.setdefault("certificate", leaf(linux, slot))
    done = subprocess.run([sys.executable, "-I", node_return.__file__, action, "--lan", str(linux.r.tmp / "normal/deploy/lan"), "--worker-root", str(linux.workers[slot]),
                           *(w for k, v in given.items() for w in ("--" + k, v))], capture_output=True, stdin=subprocess.DEVNULL, timeout=150)
    return done.returncode, done.stdout.decode() + done.stderr.decode()


def publish(linux, cycle, slot):
    """The product's own way to start a stopped node whose last renewal is finished."""
    node = linux.ids[slot]
    done = subprocess.run([sys.executable, str(linux.r.tmp / "normal/deploy/lan/worker_leaf_rotation.py"), "resume-publication", "--worker-root", str(linux.workers[slot]), "--bundle", str(cycle.bundle / "nodes" / node),
                           "--commit-receipt", str(cycle.output / "commits" / (node + ".json"))], capture_output=True, stdin=subprocess.DEVNULL, timeout=150)
    if done.returncode:
        print(slot, done.stdout.decode()[-300:], done.stderr.decode()[-300:], flush=True)
    return done.returncode


def observed(linux):
    r = linux.r
    return ObservationWorker(Database(r.runtime, recovery_epoch=r.epoch), NodeTLSClient(**{**tls(linux.state), "timeout": 35})).once(r.tenant)["observed"]


def cut(linux, number, where):
    """All four Linux nodes go down in the middle of a renewal, before anything is installed. The same renewal then goes on."""
    begin = time.monotonic()
    docker("kill", *(linux.live[s][0] for s in FOUR))
    for slot in FOUR:
        if number == 1:
            code, out = again(linux, slot, "start")
            assert code == 0 and "NODE_RETURN started" in out, out
        else:
            code, out = again(linux, slot, "start")
            assert code and "resume-publication" in out, out
            assert publish(linux, LAST[0], slot) == 0
    time.sleep(3)
    assert observed(linux) == 5
    say(number, "FOUR_RETURNED", where, "SECONDS", round(time.monotonic() - begin, 1))


def helper(linux, site, slot):
    from common import PRIVATE
    site.helper("NB-T4", {"이 PC의 노드 ID": linux.ids[slot], "노드 영구 python": sys.executable, "노드 영구 LAN 폴더": linux.r.tmp / "normal/deploy/lan", "노드 worker-root": linux.workers[slot],
                          "정기갱신 패키지 폴더": linux.r.tmp / "normal", "비공개 작업 폴더": PRIVATE})


def check_line(linux, step, **other):
    from psycopg.conninfo import conninfo_to_dict
    return {"before 또는 after": step, "DB 컨테이너의 전체 번호 또는 이름": "saintvision-postgres", "DB 이름": conninfo_to_dict(linux.r.owner)["dbname"], "DB 관리자 이름": "postgres", "조직 UUID": linux.r.tenant,
            "꺼진 노드의 번호. 여러 대면 한 칸 띄움": " ".join(linux.ids[s] for s in FOUR), **other}


def allowed(linux, pc3):
    pc3.no("a node nobody registered", "NB-239a", check_line(linux, "before", **{"꺼진 노드의 번호. 여러 대면 한 칸 띄움": "nod_" + "0" * 26}), "켜지 않습니다", 3)
    pc3.no("assignments are not known to be closed", "NB-239a", check_line(linux, "before", **{"조직 UUID": "12345678-1234-4234-8234-123456789099"}), "배정이 막혀 있지 않습니다", 3)
    out = pc3.ok("NB-239a", check_line(linux, "before"), "RETURN_ALLOWED")
    lines = {line.split()[1]: line.strip() for line in out.splitlines() if line.startswith("RETURN_ALLOWED ")}
    return {slot: lines[linux.ids[slot]] for slot in FOUR}


def returned(linux, pc3):
    assert pc3.ok("NB-239a", check_line(linux, "after"), "NODE_BACK").count("NODE_BACK nod_") == 4


def before_first_renewal(linux):
    """Founded, serving, never renewed. The power goes on all four Linux PCs at once; the field tool looks and starts."""
    r, tools, slots = linux.r, linux.r.tmp / "normal/deploy/lan", FOUR
    box = r.tmp / "return"
    box.mkdir(mode=0o700)

    leaf_of, turn = (lambda slot: leaf(linux, slot)), (lambda slot, action, **other: again(linux, slot, action, **other))
    status = lambda slot: docker("inspect", "--format", "{{.State.Status}}", linux.live[slot][0])
    observe = lambda: ObservationWorker(Database(r.runtime, recovery_epoch=r.epoch), NodeTLSClient(**{**tls(linux.state), "timeout": 35})).once(r.tenant)["observed"]

    def ok(slot, action, word):
        code, out = turn(slot, action)
        assert code == 0 and "NODE_RETURN " + word in out, (slot, action, out)

    def no(slot, label, **other):
        code, out = turn(slot, "start", **other)
        assert code and status(slot) == "exited", (slot, label, out)
        say(0, "RETURN_REFUSED", label, out.strip())

    def lost(*which):
        docker("kill", *(linux.live[s][0] for s in which))
        assert all(status(s) == "exited" for s in which)

    def admitted(slot):
        boot = lambda *args: subprocess.run([sys.executable, str(tools / "node_host_boot.py"), *map(str, args)], check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=150).stdout
        common, name = ("--worker-root", linux.workers[slot]), lambda end: box / f"{slot}-{secrets.token_hex(4)}-{end}"
        request, grant, sig, dsn = (name(x) for x in ("request", "grant", "sig", "dsn"))
        r.put(request, boot("request", *common, "--founding-first"))
        assert observe() == 5
        r.put(dsn, r.runtime.encode())
        r.put(grant, boot("admit", "--document", request, "--dsn-file", dsn))
        r.put(sig, r.operator.sign(PURPOSE.encode() + b"\0" + grant.read_bytes()))
        return boot, common, grant, sig

    assert observe() == 5
    ok("node1", "look", "running")
    ok("node1", "start", "running")
    lost("node1")
    no("node1", "another node", node=linux.ids["node2"])
    no("node1", "another container", container=linux.live["node2"][0])
    no("node1", "another generation", epoch=r.tenant)
    no("node1", "the control host looked eleven minutes ago", checked=(datetime.now(timezone.utc) - timedelta(minutes=11)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    no("node1", "another certificate", certificate="0" * 64)
    root = linux.workers["node1"]
    binding = json.loads((root / "fixed-host.json").read_bytes())
    for label, path in (("isolated", root / "boot-isolated"), ("retired", root / "boot-retired"), ("registered", root / "boot-pin.json"), ("a renewal has begun", root / "leaf-rotation.json")):
        r.put(path, b"{}")
        no("node1", label)
        path.unlink()
    done = root / "founding-start.done"
    done.rename(root / "kept")
    no("node1", "first start not confirmed")
    (root / "kept").rename(done)
    config, kept = Path(binding["configSource"]), Path(binding["stateSource"])
    other = Path(json.loads((linux.workers["node2"] / "fixed-host.json").read_bytes())["configSource"]) / "node-cert.pem"
    mine = leaf_of("node1")
    for label, path in (("certificate file changed", config / "node-cert.pem"), ("policy changed", kept / "peer-policy.json"),
                        ("record floor changed", kept / "journal/.peer-policy"), ("record identity changed", kept / "journal/identity.json")):
        raw = path.read_bytes()
        half = len(raw) // 2
        for content in (other.read_bytes() if "certificate" in label else raw[:half] + b"#" + raw[half + 1:], raw):
            with path.open("r+b") as stream:  # the same file, so only its content differs
                stream.write(content)
                stream.truncate()
            if content != raw:
                no("node1", label, certificate=mine)
        assert path.read_bytes() == raw
    ok("node1", "look", "exited")
    assert status("node1") == "exited"
    ok("node1", "start", "started")
    time.sleep(3)
    assert observe() == 5
    say(0, "ONE_RETURNED")
    lost(*slots)
    down = observe()
    for slot in slots:
        ok(slot, "start", "started")
    time.sleep(3)
    say(0, "FOUR_RETURNED OBSERVED", observe(), "WHILE_DOWN", down)
    # Registered before the first renewal. One machine has one service name, so the next PC starts with it removed.
    for slot in ["node1", "node3", "node4", SLOT]:
        Path("/etc/systemd/system", UNIT).unlink(missing_ok=True)
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        boot, common, grant, sig = admitted(slot)
        boot("enable", *common, "--document", grant, "--signature", sig)
        docker("kill", linux.live[slot][0])
        for _ in range(60):
            if status(slot) == "running":
                break
            time.sleep(1)
        assert status(slot) == "running"
        code, out = turn(slot, "start")
        assert code, out
        boot("pause", *common, "--supervision-only")
        say(0, "REGISTERED_BEFORE_FIRST_RENEWAL_AND_CAME_BACK", slot)
    lost(*slots)
    for slot in slots:
        ok(slot, "start", "started")
    time.sleep(3)
    assert observe() == 5
    say(0, "FOUR_RETURNED_AFTER_SUPERVISION_WAS_TURNED_OFF")
    lost(*FOUR)
    with Site(pc3=True) as pc3:
        lines = allowed(linux, pc3)
        for slot in FOUR:
            with Site() as node:
                helper(linux, node, slot)
                given = {"승인된 node_return.py의 절대 경로": Path(__file__).with_name("node_return.py").resolve(), "창설 때 적은 이 노드의 컨테이너 ID 64자": linux.live[slot][0]}
                step = lambda s, line: {"look 또는 start": s, "PC3 화면의 RETURN_ALLOWED 줄 전체. look이면 none": line, **given}
                out = node.ok("NB-239c", step("look", "none"), "CONTAINER exited")
                assert "FIRST_START done" in out and "LAST none" in out, out
                other = next(s for s in FOUR if s != slot)
                node.no("another node's line", "NB-239c", step("start", lines[other]), "이 노드의 RETURN_ALLOWED", 2)
                assert status(slot) == "exited"
                node.ok("NB-239c", step("start", lines[slot]), "NODE_RETURN started")
        time.sleep(3)
        assert observe() == 5
        returned(linux, pc3)
    say(0, "FOUR_RETURNED_BY_BLOCKS")
    # Node 5 is a Windows PC and has no such service. Here it shares the one service file, and the product asks every folder for a mark.
    for slot in linux.ids:
        if slot not in FOUR:
            linux.r.put(linux.workers[slot] / "boot-paused", b"maintenance")
    say(0, "DONE")


def check(linux, number, cycle):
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
    if number:  # still paused from before this renewal, as the product requires
        ok("unpause", *common)
        assert source()
        say(number, "RENEWAL_REFUSED_AFTER_UNPAUSE_WITHOUT_ADMISSION")
        ok("pause", *common, "--supervision-only")
        assert source() == 0
        ok("unpause", *common)

    docker("kill", *(linux.live[s][0] for s in FOUR))
    assert publish(linux, cycle, SLOT)  # registered once, its mark removed: the product asks for the mark again
    say(number, "RESUME_PUBLICATION_REFUSED_WITHOUT_THE_PAUSE_MARK")
    ok("pause", *common, "--supervision-only")
    assert all(publish(linux, cycle, s) == 0 for s in FOUR)
    ok("unpause", *common)
    time.sleep(3)
    say(number, "FOUR_RETURNED_BY_RESUME_PUBLICATION OBSERVED", seen())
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
        docker("stop", cid)
        no("resume after a power loss without supervision", "resume", *common)
        ok("unpause", *common)
        no("request after a power loss without supervision", "request", *common, "--founding-first")
        assert publish(linux, cycle, SLOT)
        say(number, "REPUBLISH_REFUSED_WITHOUT_THE_PAUSE_MARK")
        marker = root / "boot-paused"
        r.put(marker, b"maintenance")
        assert publish(linux, cycle, SLOT) == 0
        marker.unlink()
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
    LAST[:] = [cycle]
    say(number, "DONE")
    if number == 2:
        blocks(linux, root, tools, cid, seen)


def blocks(linux, root, tools, cid, seen):
    """The same turn with the site's own blocks. The PC5 screen and key are answered here; NB-235a itself runs on Windows."""
    import argparse
    from types import SimpleNamespace
    import boot_sign
    from common import PRIVATE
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
        folder = Path(tempfile.mkdtemp(dir=PRIVATE)) / ("boot-" + sha)
        folder.mkdir(mode=0o700)
        r.put(folder / "grant.json", raw)
        evidence = SimpleNamespace(digest=digest, operator_key=lambda: r.operator, exclusive=lambda path, data: r.put(path, data))
        args = argparse.Namespace(folder=folder, pc3_sha256=sha, slot=SLOT, tenant=r.tenant, epoch=r.epoch, node=node, container=cid)
        with patch("builtins.input", lambda _: "SIGN " + SLOT):
            boot_sign.sign(args, evidence, lambda path, **kw: path, folder.parent)
        return (folder / "grant.sig").read_bytes().hex()

    try:
        with Site() as on_node, Site(pc3=True) as pc3:
            helper(linux, on_node, SLOT)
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
            # The power goes before the node is registered again: the mark is gone, nothing supervises it.
            docker("kill", *(linux.live[s][0] for s in FOUR))
            lines = allowed(linux, pc3)
            bundle = LAST[0]
            for slot in FOUR:
                with Site() as one:
                    helper(linux, one, slot)
                    place = lambda s: {"가장 최근에 마감한 묶음에서 이 노드의 폴더. 절대 경로": bundle.bundle / "nodes" / linux.ids[s], "그 묶음에서 이 노드의 전환 확인서. 절대 경로": bundle.output / "commits" / (linux.ids[s] + ".json")}
                    line = lambda s: {"PC3 화면의 RETURN_ALLOWED 줄 전체": lines[s]}
                    if slot == SLOT:
                        one.no("the mark is gone", "NB-239d", {**line(slot), **place(slot)}, "alone을 붙인 뒤", 3)
                        one.ok("NB-235b", step("alone"), "NODE_UNSUPERVISED")
                    other = next(s for s in FOUR if s != slot)
                    one.no("another node's line", "NB-239d", {**line(other), **place(slot)}, "이 노드의 RETURN_ALLOWED", 2)
                    one.no("another bundle", "NB-239d", {**line(slot), **place(other)}, "마지막에 마감한 묶음이 아닙니다")
                    one.ok("NB-239d", {**line(slot), **place(slot)}, "NODE_RESUMED_FROM_BUNDLE")
            time.sleep(3)
            assert seen() == 5
            returned(linux, pc3)
    finally:
        print(STEPS.read_text(encoding="utf-8") if STEPS.exists() else "no steps", flush=True)
    say("BLOCKS_DONE")
