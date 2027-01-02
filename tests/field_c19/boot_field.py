"""A founded node, renewed once and twice, through the product's own boot commands. Disposable hosted runner only."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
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


def all_off(linux, database=False):
    """All five PCs lose power at once. The control host's database goes with them and comes back by its own recovery."""
    docker("kill", *(linux.live[s][0] for s in linux.ids), *(["saintvision-postgres"] if database else []))
    assert all(docker("inspect", "--format", "{{.State.Status}}", linux.live[s][0]) == "exited" for s in linux.ids)
    if database:
        docker("start", "saintvision-postgres")
        for _ in range(60):
            if subprocess.run(["docker", "exec", "saintvision-postgres", "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres"], stdin=subprocess.DEVNULL).returncode == 0:
                return
            time.sleep(1)
        raise AssertionError("database")


def pc5_start(linux, refuse=False):
    """pc5_manager.py start: the product's own manual start in its own manager container. Only the clock read from PC3 over SSH is a stand-in."""
    import pc5_manager
    root, cid = linux.workers["node5"], linux.live["node5"][0]
    status = lambda: docker("inspect", "--format", "{{.State.Status}}", cid)
    mark = root / "boot-paused"  # only this shared machine needs it: a Windows PC has no service file
    kept = mark.exists()
    mark.unlink(missing_ok=True)
    cfg = dict(linux.manager_cfg, nodes={"node5": linux.ids["node5"]}, hosts={"node3": None}, previous=None,
               generation=json.loads((root / "fixed-host.json").read_bytes())["generation"])
    try:
        if refuse:
            with patch.object(pc5_manager, "clock", lambda site: f"{time.time_ns() + 8 * 10**9}\n".encode()):
                try:
                    pc5_manager.manual(cfg, "start")
                except ValueError:
                    assert status() == "exited"
                    say("PC5_REFUSED_WHEN_THE_CLOCKS_DIFFER")
                else:
                    raise AssertionError("another time was accepted")
        with patch.object(pc5_manager, "clock", lambda site: f"{time.time_ns()}\n".encode()):
            pc5_manager.manual(cfg, "status")
            assert status() == "exited"
            pc5_manager.manual(cfg, "start")
        assert status() == "running"
    finally:
        if kept:
            linux.r.put(mark, b"maintenance")


def cut(linux, number, where):
    """All five nodes go down in the middle of a renewal, before anything is installed. The same renewal then goes on."""
    begin = time.monotonic()
    all_off(linux)
    pc5_start(linux)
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
    say(number, "FIVE_RETURNED", where, "SECONDS", round(time.monotonic() - begin, 1))


def helper(linux, site, slot):
    from common import PRIVATE
    site.helper("NB-T4", {"이 PC의 노드 ID": linux.ids[slot], "노드 영구 python": sys.executable, "노드 영구 LAN 폴더": linux.r.tmp / "normal/deploy/lan", "노드 worker-root": linux.workers[slot],
                          "정기갱신 패키지 폴더": linux.r.tmp / "normal", "비공개 작업 폴더": PRIVATE})


def check_line(linux, step, **other):
    from psycopg.conninfo import conninfo_to_dict
    return {"before 또는 after": step, "DB 컨테이너의 전체 번호 또는 이름": "saintvision-postgres", "DB 이름": conninfo_to_dict(linux.r.owner)["dbname"], "DB 관리자 이름": "postgres", "조직 UUID": linux.r.tenant,
            "꺼진 노드의 번호. 여러 대면 한 칸 띄움": " ".join(linux.ids.values()), **other}


def allowed(linux, pc3):
    pc3.no("a node nobody registered", "NB-239a", check_line(linux, "before", **{"꺼진 노드의 번호. 여러 대면 한 칸 띄움": "nod_" + "0" * 26}), "켜지 않습니다", 3)
    pc3.no("assignments are not known to be closed", "NB-239a", check_line(linux, "before", **{"조직 UUID": "12345678-1234-4234-8234-123456789099"}), "배정이 막혀 있지 않습니다", 3)
    out = pc3.ok("NB-239a", check_line(linux, "before"), "RETURN_ALLOWED")
    lines = {line.split()[1]: line.strip() for line in out.splitlines() if line.startswith("RETURN_ALLOWED ")}
    return {slot: lines[linux.ids[slot]] for slot in FOUR}


def force(linux, *statements):
    """A row the product would only write with a signed approval, put there by the superuser of this disposable database."""
    from psycopg.conninfo import conninfo_to_dict
    docker("exec", "saintvision-postgres", "psql", "-U", "postgres", "-d", conninfo_to_dict(linux.r.owner)["dbname"], "-X", "-q", "-1", "-v", "ON_ERROR_STOP=1", "-c", "SET session_replication_role=replica", *(w for x in statements for w in ("-c", x)))


@contextmanager
def observing(linux, before=lambda: None):
    """The server's own observer, which goes on looking while the block waits."""
    stop = threading.Event()

    def loop():
        before()
        while not stop.is_set():
            try:
                observed(linux)
            except Exception as error:
                print("observer", type(error).__name__, flush=True)
            stop.wait(2)
    thread = threading.Thread(target=loop)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(200)
        assert not thread.is_alive()


def refused_when_gone(linux, pc3):
    """NB-239a: a node that left, a node switched off, and the same node named twice."""
    from psycopg.conninfo import conninfo_to_dict
    name, tenant, node = "꺼진 노드의 번호. 여러 대면 한 칸 띄움", linux.r.tenant, linux.ids["node2"]
    for step in ("before", "after"):
        pc3.no("the same node twice " + step, "NB-239a", check_line(linux, step, **{name: " ".join([node] * 5)}), "두 번 적었습니다", 2)
    switch = lambda on: f"UPDATE inv.node_channels SET enabled={on} WHERE tenant_id='{tenant}' AND node_id='{node}'"
    force(linux, switch("false"))
    try:
        for step in ("before", "after"):
            pc3.no("switched off " + step, "NB-239a", check_line(linux, step), "등록이 꺼졌거나", 3)
    finally:
        force(linux, switch("true"))
    there = docker("exec", "saintvision-postgres", "psql", "-U", "postgres", "-d", conninfo_to_dict(linux.r.owner)["dbname"], "-XAtc", "SELECT to_regclass('inv.renewal_departures') IS NOT NULL").strip() == "t"
    if there:
        put = ("INSERT INTO inv.renewal_departures(authorization_id,tenant,epoch,batch_sha,original_commit,removed_node,revoked_version,generation,approval,signatures,approval_sha,applied_at) "
               f"VALUES (gen_random_uuid(),'{tenant}','{linux.r.epoch}',repeat('a',64),repeat('b',64),'{node}',2,1,'x','{{}}',encode(sha256('x'),'hex'),clock_timestamp())")
        take = f"DELETE FROM inv.renewal_departures WHERE tenant='{tenant}' AND removed_node='{node}'"
    else:  # the site has this table only after the step that brings departures
        put, take = f"CREATE TABLE inv.renewal_departures AS SELECT '{tenant}'::uuid AS tenant, '{node}'::text AS removed_node", "DROP TABLE inv.renewal_departures"
    force(linux, put)
    try:
        for step in ("before", "after"):
            pc3.no("departed " + step, "NB-239a", check_line(linux, step), "이탈한 노드입니다", 3)
    finally:
        force(linux, take)
    say("DEPARTED_AND_SWITCHED_OFF_REFUSED", "REAL_TABLE" if there else "STAND_IN_TABLE")


def returned(linux, pc3):
    tenant = linux.r.tenant
    assert observed(linux) == 5
    # Five good signals, a second old, and nobody looks again: they may be older than the last start.
    pc3.no("only older signals", "NB-239a", check_line(linux, "after"), "새 신호가 오지 않습니다", 3)
    switch = lambda on: force(linux, f"UPDATE inv.tenant_controls SET kill_switch={on} WHERE tenant_id='{tenant}'")
    try:
        with observing(linux, lambda: (time.sleep(6), switch("false"))):
            out = pc3.no("assignments were opened meanwhile", "NB-239a", check_line(linux, "after"), "배정이 막혀 있지 않습니다", 3)
            assert "NODE_BACK" not in out
    finally:
        switch("true")
    with observing(linux):
        out = pc3.ok("NB-239a", check_line(linux, "after"), "NODE_BACK")
    assert sorted(x.split()[1] for x in out.splitlines() if x.startswith("NODE_BACK nod_")) == sorted(linux.ids.values())
    seen = {"볼 노드의 번호. 여러 대면 한 칸 띄움" if "꺼진" in k else k: v for k, v in check_line(linux, "after").items() if "before" not in k}
    time.sleep(3)
    pc3.no("only older signals", "NB-379", seen, "새 신호가 오지 않습니다", 3)
    pc3.no("the same node twice", "NB-379", {**seen, "볼 노드의 번호. 여러 대면 한 칸 띄움": " ".join([linux.ids["node2"]] * 2)}, "두 번 적었습니다", 2)
    for closed in ("true", "false"):  # a later renewal looks before the stop is pressed
        switch(closed)
        try:
            with observing(linux):
                out = pc3.ok("NB-379", seen, "NODE_SIGNALS_OK")
        finally:
            switch("true")
        rows = [x.split() for x in re.findall(r"NODE_SIGNAL nod_\S+ \S+ \S+ \S+ \S+", out)]
        if sum(x.startswith("NODE_SIGNAL nod_") for x in out.splitlines()) != len(rows):
            print("BOOT_FIELD SCREEN", repr(out[:400]), flush=True)
        assert sorted(x[1] for x in rows) == sorted(linux.ids.values()) and all(x[3] <= x[5] for x in rows), (rows, out)
        assert f"NODE_SIGNALS_OK {len(rows)} PC " in out


def looked(linux, slot):
    """NB-239c look: what cannot be read is never called none."""
    root, tool = linux.workers[slot], Path(__file__).with_name("node_return.py").resolve()
    given = lambda cid: {"look 또는 start": "look", "PC3 화면의 RETURN_ALLOWED 줄 전체. look이면 none": "none", "승인된 node_return.py의 절대 경로": tool, "창설 때 적은 이 노드의 컨테이너 ID 64자": cid}
    cid, record = linux.live[slot][0], root / "leaf-rotation.json"
    with Site() as node:
        helper(linux, node, slot)
        node.no("no such container", "NB-239c", given("0" * 64), "이 PC에 없습니다", 3)
        for label, raw in (("half a record", b'{"phase": "insta'), ("no phase", b"{}"), ("an empty record", b"")):
            linux.r.put(record, raw)
            try:
                out = node.no(label, "NB-239c", given(cid), "읽지 못했습니다", 3)
                assert "LAST none" not in out
            finally:
                record.unlink()
        node.paste("export DOCKER_HOST=unix:///run/nobody-answers.sock")
        node.no("docker does not answer", "NB-239c", given(cid), "Docker를 읽지 못했습니다", 3)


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
    all_off(linux)
    with Site(pc3=True) as pc3:
        for slot in FOUR:  # first only looked at: nothing is started before all of them are known
            with Site() as node:
                helper(linux, node, slot)
                out = node.ok("NB-239c", {"look 또는 start": "look", "PC3 화면의 RETURN_ALLOWED 줄 전체. look이면 none": "none",
                                          "승인된 node_return.py의 절대 경로": Path(__file__).with_name("node_return.py").resolve(), "창설 때 적은 이 노드의 컨테이너 ID 64자": linux.live[slot][0]}, "CONTAINER exited")
                assert "FIRST_START done" in out and "LAST none" in out, out
        looked(linux, "node1")
        refused_when_gone(linux, pc3)
        lines = allowed(linux, pc3)
        pc5_start(linux, refuse=True)
        for slot in FOUR:
            with Site() as node:
                helper(linux, node, slot)
                given = {"승인된 node_return.py의 절대 경로": Path(__file__).with_name("node_return.py").resolve(), "창설 때 적은 이 노드의 컨테이너 ID 64자": linux.live[slot][0]}
                step = lambda s, line: {"look 또는 start": s, "PC3 화면의 RETURN_ALLOWED 줄 전체. look이면 none": line, **given}
                other = next(s for s in FOUR if s != slot)
                node.no("another node's line", "NB-239c", step("start", lines[other]), "이 노드의 RETURN_ALLOWED", 2)
                assert status(slot) == "exited"
                node.ok("NB-239c", step("start", lines[slot]), "NODE_RETURN started")
        time.sleep(3)
        assert observe() == 5
        returned(linux, pc3)
    say(0, "FIVE_RETURNED_BY_BLOCKS")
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


CARRIED = "파일로 나르면 이 PC의 자리 node1부터 node4, 화면 글자로 옮기면 none"
ASKED = "노드 화면의 BOOT_REQUEST 뒤의 글자 전체. 파일로 나르면 그 자리 node1부터 node4"
GRANTED = "PC3 화면의 BOOT_GRANT 뒤의 글자 전체. 파일로 나르면 이 PC의 자리 node1부터 node4"
SIGNED = "PC5 화면의 BOOT_SIGNATURE 뒤의 128자. 파일로 나르면 none"


def asked_plain(node, dsn):
    return {"이번에 등록하는 노드 ID": node, "PC3 비공개 런타임 DSN 파일": dsn}


def relayed(linux, on_node, pc3, seen, signature, about, lan, step, first):
    """The same registration with the three public files carried by the real sv-round. One machine plays both hosts; the SSH between them is not here."""
    import base64
    r, etc = linux.r, Path("/etc/saintvision")
    home = etc / "sv-approval"
    home.mkdir(mode=0o700, exist_ok=True)
    r.put(home / "scope.json", json.dumps(dict(tenant=r.tenant, epoch=r.epoch, nodes=dict(linux.ids)), sort_keys=True, separators=(",", ":")).encode())
    Path("/usr/local/share/sv-access").mkdir(mode=0o755, parents=True, exist_ok=True)
    for path in (Path("/etc/sudoers.d/sv-relay"), Path("/usr/local/share/sv-access/sudoers-sv-relay-renewal")):  # what the seal leaves: the same file in both places
        path.write_text("# stand-in\n")
        path.chmod(0o440)

    def host(slot):
        (home / "slot").unlink(missing_ok=True)
        r.put(home / "slot", slot.encode())

    def relay(*args, doc=None):
        done = subprocess.run(["/usr/local/sbin/sv-round", *args], input=json.dumps(doc).encode() if doc else b"", capture_output=True, timeout=60)
        assert done.returncode == 0, (args, done.stderr)
        return json.loads(done.stdout)

    word = lambda out, name: next(line.split()[-1] for line in out.splitlines() if line.startswith(name + " "))
    on_node.ok("NB-235b", step("clear"), "BOOT_MARK_CLEARED")
    host("node1")
    on_node.no("another slot", "NB-10a", {**first, CARRIED: SLOT}, "refused: round")
    host(SLOT)
    out = on_node.ok("NB-10a", {**first, CARRIED: SLOT}, "BOOT_KEPT request " + SLOT)
    sha = word(out, "BOOT_REQUEST_SHA")
    assert word(out, "BOOT_KEPT") == sha and "BOOT_REQUEST " not in out
    sent = relay("boot-send", "request", SLOT)["files"]
    host("node3")
    asked = {ASKED: SLOT, "노드 화면의 BOOT_REQUEST_SHA 64자": sha, **about}
    pc3.no("not carried yet", "NB-10b", asked, "온 요청이 없습니다", 2, bare=lan)
    relay("boot-store", "request", SLOT, doc=sent)
    seen()
    pc3.no("another hash", "NB-10b", {**asked, "노드 화면의 BOOT_REQUEST_SHA 64자": "0" * 64}, "온 요청이 없습니다", 2, bare=lan)
    out = pc3.ok("NB-10b", asked, "BOOT_KEPT grant " + SLOT, bare=lan)
    name = word(out, "BOOT_GRANT_SHA")
    sent = relay("boot-send", "grant", SLOT)["files"]
    host(SLOT)
    relay("boot-store", "grant", SLOT, doc=sent)
    back = {GRANTED: SLOT, "PC3 화면의 BOOT_GRANT_SHA 64자": name, SIGNED: "none"}
    on_node.no("not signed yet", "NB-10c", back, "온 확인과 서명이 없습니다", 2)
    raw = base64.b64decode(sent["file"])
    relay("boot-store", "signature", SLOT, doc=dict(grant=name, signature=base64.b64encode(bytes.fromhex(signature(raw, name))).decode()))
    on_node.ok("NB-10c", back, "BOOT_REGISTERED")
    docker("kill", linux.live[SLOT][0])
    for _ in range(60):
        if docker("inspect", "--format", "{{.State.Status}}", linux.live[SLOT][0]) == "running":
            break
        time.sleep(1)
    time.sleep(3)
    assert seen() == 5
    on_node.ok("NB-235b", step("alone"), "NODE_UNSUPERVISED")
    say("RELAYED_REGISTRATION_OK")


def stays_off(linux, on_node, pc3, seen, signature, root, tools, asked_of, step, first):
    """A registered node goes down and its service cannot bring it back: this machine's clock says it is not synchronized.
    One machine has one service, so only one of the four is registered here. The other three are off and not registered."""
    import base64
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    r, cid, pin = linux.r, linux.live[SLOT][0], root / "boot-pin.json"
    word = lambda out, name: next(line.split(" ", 1)[1].strip() for line in out.splitlines() if line.startswith(name + " "))
    status = lambda: docker("inspect", "--format", "{{.State.Status}}", cid)
    kept = lambda: sorted(Path("/root/field-private").glob("node-stopped-*"))

    def register():
        on_node.ok("NB-235b", step("clear"), "BOOT_MARK_CLEARED")
        out = on_node.ok("NB-10a", {**first, CARRIED: "none"}, "BOOT_REQUEST_SHA")
        seen()
        out = pc3.ok("NB-10b", {ASKED: word(out, "BOOT_REQUEST"), "노드 화면의 BOOT_REQUEST_SHA 64자": word(out, "BOOT_REQUEST_SHA"), **asked_of}, "BOOT_GRANT_SHA", bare={"<PC3 영구 LAN 폴더>": tools})
        grant, sha = word(out, "BOOT_GRANT"), word(out, "BOOT_GRANT_SHA")
        on_node.ok("NB-10c", {GRANTED: grant, "PC3 화면의 BOOT_GRANT_SHA 64자": sha, SIGNED: signature(base64.b64decode(grant), sha)}, "BOOT_REGISTERED")

    clock = Path("/root/no-clock")
    clock.write_text("#!/bin/sh\necho no\n")
    clock.chmod(0o755)
    wrong = lambda on: subprocess.run(["mount", "--bind", str(clock), "/usr/bin/timedatectl"] if on else ["umount", "/usr/bin/timedatectl"], check=True)
    place = lambda s: {"가장 최근에 마감한 묶음에서 이 노드의 폴더. 절대 경로": LAST[0].bundle / "nodes" / linux.ids[s], "그 묶음에서 이 노드의 전환 확인서. 절대 경로": LAST[0].output / "commits" / (linux.ids[s] + ".json")}

    register()
    # A running node: alone does what it always did, and writes no reason down.
    on_node.ok("NB-235b", step("alone"), "NODE_UNSUPERVISED")
    assert not kept() and status() == "running" and not pin.exists()
    register()
    wrong(True)
    try:
        all_off(linux)
        time.sleep(25)
        assert status() == "exited" and pin.exists()
        out = on_node.ok("NB-235b", step("look"), "노드=exited no 자동=enabled")
        assert "등록=있음 멈춤표시=없음" in out, out
        say("REGISTERED_AND_STAYS_OFF")
        registered = pin.read_bytes()
        line = allowed(linux, pc3)
        on_node.no("still registered", "NB-239d", {"PC3 화면의 RETURN_ALLOWED 줄 전체": line[SLOT], **place(SLOT)}, "등록이 살아 있는 노드", 3)
        same = lambda: status() == "exited" and pin.read_bytes() == registered and not (root / "boot-paused").exists() and subprocess.run(["systemctl", "is-enabled", "--quiet", UNIT]).returncode == 0

        box = root / "boot-container"
        box.write_bytes(linux.live["node1"][0].encode())
        on_node.no("another container than the registered one", "NB-235b", step("alone"), "등록한 컨테이너가 아닙니다", 3)
        box.write_bytes(cid.encode())
        assert same()
        leaf_file = Path(json.loads((root / "fixed-host.json").read_bytes())["configSource"]) / "node-cert.pem"
        raw, key, now = leaf_file.read_bytes(), ec.generate_private_key(ec.SECP256R1()), datetime.now(timezone.utc)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "ended")])
        ended = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1).not_valid_before(now - timedelta(days=2)).not_valid_after(now - timedelta(minutes=1)).sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)
        for content in (ended, raw):
            with leaf_file.open("r+b") as stream:
                stream.write(content)
                stream.truncate()
            if content is ended:
                on_node.no("the certificate has ended", "NB-235b", step("alone"), "인증서의 기한 밖", 3)
        assert leaf_file.read_bytes() == raw and same()
        pin.write_bytes(b"{}")
        on_node.no("the registration cannot be read", "NB-235b", step("alone"), "등록을 그대로 두었습니다", 3)
        pin.write_bytes(registered)
        for state in ("restarting", "created", "dead", "paused"):
            on_node.paste('docker() { case "$*" in *State.Status*) echo "' + state + ' no";; *) command docker "$@";; esac; }')
            on_node.no("the node is " + state, "NB-235b", step("alone"), "꺼져 있습니다", 3)
            on_node.paste("unset -f docker")
        on_node.paste("docker() { return 1; }")
        on_node.no("docker does not answer", "NB-235b", step("alone"), "컨테이너를 읽지 못했습니다", 3)
        on_node.paste("unset -f docker")
        assert same()
        say("STAYS_OFF_REFUSALS_LEFT_THE_REGISTRATION")
        count = len(kept())
        out = on_node.ok("NB-235b", step("alone"), "NODE_UNSUPERVISED")
        for part in ("꺼진 까닭. 본시각", "종료값=137", "시각 맞춤 no", "NRestarts=", "감독의 마지막 기록", "노드의 마지막 기록", "인증서 기한(UTC)", "저장: ", "다음: 53-node-return.md"):
            assert part in out, (part, out[-1500:])
        assert len(kept()) == count + 1 and all(p.stat().st_mode & 0o777 == 0o600 for p in kept())
        assert status() == "exited" and not pin.exists() and (root / "boot-paused").read_bytes() == b"maintenance" and subprocess.run(["systemctl", "is-enabled", "--quiet", UNIT]).returncode
        say("STAYS_OFF_REGISTRATION_TAKEN_AWAY")
    finally:
        wrong(False)
    pc5_start(linux)
    for slot in [SLOT, *(s for s in FOUR if s != SLOT)]:
        with Site() as one:
            helper(linux, one, slot)
            one.ok("NB-239d", {"PC3 화면의 RETURN_ALLOWED 줄 전체": line[slot], **place(slot)}, "NODE_RESUMED_FROM_BUNDLE")
    time.sleep(3)
    assert seen() == 5
    with observing(linux):
        out = pc3.ok("NB-239a", check_line(linux, "after"), "NODE_BACK")
    assert out.count("NODE_BACK nod_") == 5
    register()
    docker("kill", cid)
    for _ in range(60):
        if status() == "running":
            break
        time.sleep(1)
    time.sleep(3)
    assert status() == "running" and seen() == 5
    # The service starts the node between the look and the change: the registration goes, the node stays on.
    wrong(True)
    try:
        docker("kill", cid)
        time.sleep(12)
        assert status() == "exited"
        on_node.paste('journalctl() { command docker start ' + cid + ' >/dev/null; command journalctl "$@"; }')
        out = on_node.ok("NB-235b", step("alone"), "NODE_UNSUPERVISED")
        on_node.paste("unset -f journalctl")
        assert "그사이 노드가 켜졌습니다" in out and status() == "running" and not pin.exists(), out[-1200:]
    finally:
        wrong(False)
    assert seen() == 5
    say("STAYS_OFF_RETURNED_AND_REGISTERED_AGAIN")


def unread(linux, on_node, root, step):
    """NB-235b: what cannot be read, is starting again or is no plain file is never taken for off or absent."""
    shim = lambda text: on_node.paste(text)
    state = lambda active, sub, file="disabled", pid="0": ("systemctl() { [ \"$1\" = show ] && printf '%s\\n' LoadState=loaded ActiveState=" + active + " SubState=" + sub + " UnitFileState=" + file + " MainPID=" + pid + " ControlPID=0; }")
    for name in ("look", "clear", "alone"):
        shim("docker() { return 1; }")
        on_node.no("docker does not answer: " + name, "NB-235b", step(name), "컨테이너를 읽지 못했습니다", 3)
        shim("unset -f docker; systemctl() { return 1; }")
        on_node.no("systemd does not answer: " + name, "NB-235b", step(name), "감독의 상태를 읽지 못했습니다", 3)
        shim("unset -f systemctl")
    for label, text in (("waits to start again", state("activating", "auto-restart")), ("is stopping", state("deactivating", "stop-sigterm", pid="77")), ("failed", state("failed", "failed")),
                        ("still has a process", state("inactive", "dead", pid="77")), ("starts with the PC", state("inactive", "dead", "enabled"))):
        shim(text)
        on_node.no(label, "NB-235b", step("clear"), "감독이 꺼져 있지 않거나", 3)
        shim("unset -f systemctl")
    for name in ("boot-pin.json", "boot-paused", "boot-isolated"):
        path = root / name
        assert not os.path.lexists(path)
        path.symlink_to("/nowhere/at-all")
        try:
            on_node.no("a broken link: " + name, "NB-235b", step("clear"), "보통 파일이 아닙니다: " + name, 3)
        finally:
            path.unlink()
    for name in ("boot-isolated", "boot-retired"):
        linux.r.put(root / name, b"full-stop")
        try:
            on_node.no("blocked for good: " + name, "NB-235b", step("clear"), "격리했거나 회수한 노드", 3)
        finally:
            (root / name).unlink()
    on_node.ok("NB-235b", step("look"), "노드=running no")
    say("UNREAD_IS_NOT_OFF")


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
            unread(linux, on_node, root, step)
            on_node.paste("id() { echo 1000; }")
            on_node.no("not root", "NB-10a", {**first, CARRIED: "none"}, "root 셸에서", 2)
            on_node.no("not root", "NB-10c", {GRANTED: "node2", "PC3 화면의 BOOT_GRANT_SHA 64자": "0" * 64, SIGNED: "none"}, "root 셸에서", 2)
            on_node.paste("unset -f id")
            out = on_node.ok("NB-10a", {**first, CARRIED: "none"}, "BOOT_REQUEST_SHA")
            seen()
            asked = {ASKED: word(out, "BOOT_REQUEST"), "노드 화면의 BOOT_REQUEST_SHA 64자": word(out, "BOOT_REQUEST_SHA"), **asked_plain(node, dsn)}
            lan = {"<PC3 영구 LAN 폴더>": tools}
            plain = pc3.ok
            pc3.paste("id() { echo 1000; }")
            pc3.no("not root", "NB-10b", asked, "root 셸에서", 2, bare=lan)
            pc3.paste("unset -f id")
            pc3.no("another node", "NB-10b", {**asked, "이번에 등록하는 노드 ID": linux.ids["node1"]}, "다른 노드의 요청", 2, bare=lan)
            pc3.no("another hash", "NB-10b", {**asked, "노드 화면의 BOOT_REQUEST_SHA 64자": "0" * 64}, "화면의 해시와 다릅니다", 2, bare=lan)
            out = plain("NB-10b", asked, "BOOT_GRANT_SHA", bare=lan)
            grant, sha = word(out, "BOOT_GRANT"), word(out, "BOOT_GRANT_SHA")
            import base64
            back = {GRANTED: grant, "PC3 화면의 BOOT_GRANT_SHA 64자": sha, SIGNED: signature(base64.b64decode(grant), sha)}
            on_node.no("another signature", "NB-10c", {**back, SIGNED: "0" * 128})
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
            all_off(linux, database=True)
            refused_when_gone(linux, pc3)
            lines = allowed(linux, pc3)
            pc5_start(linux)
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
                    word = lines[slot].split()
                    for label, at in (("another organisation", 2), ("another recovery epoch", 3)):
                        one.no(label, "NB-239d", {"PC3 화면의 RETURN_ALLOWED 줄 전체": " ".join([*word[:at], "00000000-0000-4000-8000-000000000000", *word[at + 1:]]), **place(slot)}, "PC3의 확인과 다릅니다")
                    one.no("another bundle", "NB-239d", {**line(slot), **place(other)}, "마지막에 마감한 묶음이 아닙니다")
                    one.ok("NB-239d", {**line(slot), **place(slot)}, "NODE_RESUMED_FROM_BUNDLE")
            time.sleep(3)
            assert seen() == 5
            returned(linux, pc3)
            say("FIVE_AND_THE_DATABASE_RETURNED")
            relayed(linux, on_node, pc3, seen, signature, {**asked_plain(node, dsn)}, lan, step, first)
            stays_off(linux, on_node, pc3, seen, signature, root, tools, asked_plain(node, dsn), step, first)
    finally:
        print(STEPS.read_text(encoding="utf-8") if STEPS.exists() else "no steps", flush=True)
    say("BLOCKS_DONE")
