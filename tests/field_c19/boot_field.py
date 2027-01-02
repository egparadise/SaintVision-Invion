"""A founded node, renewed once and twice, through the product's own boot commands. Disposable hosted runner only."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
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
    else:
        ok("unpause", *common)
    assert seen() == 5
    say(number, "DONE")
