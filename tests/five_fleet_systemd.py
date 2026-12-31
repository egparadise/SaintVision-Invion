"""Only run on a fresh hosted runner. Restart the real daemon after final renewal."""
from pathlib import Path
import os
import json
import hashlib
from datetime import datetime, timedelta, timezone
import subprocess
import sys
import time
import traceback

import psycopg
from psycopg.conninfo import make_conninfo
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from inv.observation import NodeObservation
from inv.db import Database
from inv.tooling import NodePrincipal

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_five_fleet_harness as fleet
from node_host_boot import PURPOSE, UNIT, admission, canonical, pin, pinned
from node_host_container import stopped, require_paused


def evidence(message):
    with Path(os.environ["BOOT_EVIDENCE"]).open("a") as output:
        print(message, file=output)


def exercise(h):
    slot = "node2"
    home = h.work/"operator"
    root = home/"workers"/slot
    evidence("eight-stages-complete")
    assert (root/"leaf-rotation.json").is_file()
    previous = h.docker("inspect", "-f", "{{.Id}}", h.containers[slot]+"-previous")
    key = load_pem_private_key((home/"offline/approval.key").read_bytes(),
                               (home/"offline/approval.password").read_bytes())
    # Reissue only the validity interval after regular rotation. Wait for real
    # wall-clock expiry without shortening the fleet's earlier maintenance window.
    cutoff = datetime.now(timezone.utc)+timedelta(seconds=40)
    def reissue(base, **updates):
        path = base.with_suffix(".json")
        doc = json.loads(path.read_bytes())
        raw = canonical(dict(doc,expires=cutoff.isoformat(),**updates))
        path.write_bytes(raw)
        base.with_suffix(".sig").write_bytes(key.sign(doc["purpose"].encode()+b"\0"+raw))
        return hashlib.sha256(raw).hexdigest()
    layout = reissue(h.work/"nodes"/slot/"config/transition-layout/layout")
    reissue(root/"fixed-host",layout=layout)
    facts, original = pin(root, previous)
    cid = facts["container"]
    boot = [sys.executable, str(home/"normal/deploy/lan/node_host_boot.py")]
    common = ["--worker-root", str(root)]
    def heartbeat():
        endpoint = make_conninfo((home/"workload.dsn").read_text(), port=h.host_port(h.pg, "5432/tcp"))
        service = NodeObservation(Database(endpoint, recovery_epoch=h.epoch), h.client(h.work/"control/current"))
        service.poll(NodePrincipal(h.tenant, h.node_ids[slot]))
        with psycopg.connect(endpoint) as conn:
            return admission(conn, facts)

    evidence("pin-checked")
    request = subprocess.check_output([*boot,"request",*common,"--previous",previous])
    assert request.strip() == canonical(facts)
    (root/"request.json").write_bytes(request)
    heartbeat()
    raw = subprocess.check_output([*boot,"admit","--document",root/"request.json",
                                   "--dsn-file",home/"workload.dsn"])
    evidence("db-heartbeat-accepted")
    raw = canonical(dict(json.loads(raw),expires=cutoff.isoformat()))
    (root/"admit.json").write_bytes(raw)
    (root/"admit.sig").write_bytes(key.sign(PURPOSE.encode()+b"\0"+raw))
    subprocess.run([*boot,"enable",*common,"--document",root/"admit.json","--signature",root/"admit.sig"],check=True)
    evidence("renewed-registered-enabled")
    def returned(before):
        deadline = time.monotonic()+80
        while time.monotonic()<deadline:
            current, entry = pinned(root)
            assert current == facts
            if entry["running"] and entry["started"] != before:
                stopped(previous)
                evidence("same-id-started-with-previous-stopped")
                return entry["started"]
            time.sleep(1)
        raise TimeoutError("automatic node recovery")
    try:
        try:
            require_paused(root)
        except ValueError:
            evidence("live-service-refused-transition")
        else:
            raise AssertionError("live service allowed transition")
        time.sleep(max(0,cutoff.timestamp()-time.time()+1))
        for grant in (root/"created-start.json", root/"fixed-host.json",
                      h.work/"nodes"/slot/"config/transition-layout/layout.json", root/"admit.json"):
            assert datetime.fromisoformat(json.loads(grant.read_bytes())["expires"]) < datetime.now(timezone.utc)
        try:
            pin(root,previous)
        except ValueError as exc:
            assert "expired" in str(exc)
        else:
            raise AssertionError("ordinary admission accepted expiry")
        assert pinned(root)[0] == facts
        evidence("initial-host-layout-activation-expired")
        assert h.docker("info","-f","{{.LiveRestoreEnabled}}") == "false"
        subprocess.run(["systemctl","restart","docker.service"],check=True,timeout=120)
        after = returned(original["started"])
        if h.docker("inspect","-f","{{.State.Running}}",h.pg) == "false":
            h.docker("start",h.pg)
        for _ in range(45):
            if h.docker("exec",h.pg,"pg_isready","-U","postgres",check=False).endswith("accepting connections"):
                break
            time.sleep(1)
        heartbeat()
        evidence("docker-restart-authenticated-heartbeat")
        h.docker("kill",cid)
        recovered = returned(after)
        time.sleep(1)
        heartbeat()
        evidence("abnormal-exit-authenticated-heartbeat")
        for action in ("pause","isolate"):
            if action == "isolate":
                # Fixture only. Make a real failed unit with no restart pending,
                # leaving the admitted Docker container alive.
                drop = Path("/run/systemd/system",UNIT+".d")
                drop.mkdir(exist_ok=False)
                (drop/"failure.conf").write_text("[Service]\nRestart=no\n")
                subprocess.run(["systemctl","daemon-reload"],check=True)
                subprocess.run(["systemctl","kill","--kill-who=main","--signal=SIGKILL",UNIT],check=True)
                for _ in range(50):
                    if subprocess.run(["systemctl","is-failed","--quiet",UNIT]).returncode == 0:
                        break
                    time.sleep(.2)
                else:
                    raise AssertionError("failed supervisor fixture missing")
                assert h.docker("inspect","-f","{{.State.Running}}",cid) == "true"
                evidence("failed-supervisor-live-node")
            result = json.loads(subprocess.check_output([*boot,action,*common]))
            assert result == dict(hostBoot="inactive-disabled",action=action,containerStopped=True)
            stopped(cid)
            stamp = h.docker("inspect","-f","{{.State.StartedAt}}",cid)
            subprocess.run(["systemctl","restart","docker.service"],check=True,timeout=120)
            time.sleep(14)
            stopped(cid)
            stopped(previous)
            assert h.docker("inspect","-f","{{.State.StartedAt}}",cid) == stamp
            evidence(action+"-remains-stopped-after-docker-restart")
            if action == "pause":
                subprocess.run([*boot,"resume",*common],check=True)
                returned(recovered)
            else:
                assert subprocess.run([*boot,"resume",*common]).returncode != 0
        subprocess.run([*boot,"retire",*common],check=True)
        refused = subprocess.run([*boot,"watch",*common],timeout=20)
        assert refused.returncode != 0
        stopped(cid)
        stopped(previous)
        evidence("retired-stopped")
    finally:
        if Path("/etc/systemd/system", UNIT).exists():
            subprocess.run(["systemctl","disable","--now",UNIT],check=True)


class Hosted(fleet.Harness):
    def result(self, status, error=None):
        try:
            if error is not None:
                raise error
            if status == "PASS":
                exercise(self)
        except Exception as exc:
            evidence(type(exc).__name__+" "+" ".join(Path(t.filename).name+"-"+str(t.lineno)
                     for t in traceback.extract_tb(exc.__traceback__)[-10:]))
            raise
        return super().result(status,error)


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("SV_DISPOSABLE_BOOT") != "hosted-only":
        raise SystemExit("requires a dedicated disposable hosted runner")
    fleet.Harness = Hosted
    raise SystemExit(fleet.main())
