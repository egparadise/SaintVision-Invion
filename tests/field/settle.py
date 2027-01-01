"""Paste NB-47 after a real recovery whose database record was lost, and NB-44r beside it."""
from datetime import datetime, timezone
import inspect as source
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

sys.path[:0] = [os.environ["FIELD_PRODUCT"] + "/tests", os.environ["FIELD_PRODUCT"] + "/tools"]
from terminal import Terminal, block, expect, last_json, note, where  # noqa: E402


def overlap_account(*args):
    """The existing pinned loopback account, restricted to the packaged overlap receiver instead."""
    import contribution_split_transport as transport
    text = source.getsource(transport)
    assert text.count('"node_contribution_receiver.py"') == 1
    space = {"__name__": "overlap_transport"}
    exec(compile(text.replace('"node_contribution_receiver.py"', '"node_overlap_receiver.py"'),
                 "overlap_transport", "exec"), space)
    return space["split_transport"](*args)


def save(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(value if isinstance(value, bytes) else json.dumps(value).encode())


def stage():
    from cryptography.hazmat.primitives import serialization
    from first_release_two_hosts import committed, issuance_hosts, issue_for_node
    from fixed_overlap_publication import signed_attempt, voters
    from fixed_renewal_interruptions import Scenario
    from five_fleet_regular_cycle import publish_json
    from node_overlap_recovery import canonical
    from node_transition_approval import TRUST, digest
    import peer_policy_phase as phase

    request = dict(json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes()), overlapPublicationTest=True)
    cycle, commits = committed(request)
    s = Scenario(request, "node2", cycle.bundle, cycle.output)
    other = request["nodes"]["node3"]["nodeId"]
    manifest = phase.strict((s.bundle / "rotation.json").read_bytes())
    until = datetime.fromisoformat(manifest["overlapExpiresAt"])
    person, signers = voters()
    issuer = serialization.load_pem_private_key((s.home / "offline/approval.key").read_bytes(),
                                                (s.home / "offline/approval.password").read_bytes().strip())
    origin = digest(canonical(dict(
        purpose="saintvision/committed-fleet/v1", tenant=s.tenant, epoch=manifest["recoveryEpoch"],
        batchSha256=digest((cycle.bundle / "batch.json").read_bytes()),
        commits=[dict(nodeId=n, receiptSha256=digest((commits / (n + ".json")).read_bytes()))
                 for n in sorted(cycle.workers)])))
    password = secrets.token_hex(20)
    with psycopg.connect(s.dsn) as conn:
        oid, = conn.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()
        login = f"sv_overlap_operator_{oid}"
        conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(login), sql.Literal(password)))
    normal = s.home / "normal"
    inbox = s.home / "overlap-inbox"
    private = s.home / "field-private"
    for folder in (inbox, private):
        folder.mkdir(mode=0o700)
    command = [sys.executable, str(normal / "deploy/lan/node_overlap_command.py")]

    def archived(attempt):
        with psycopg.connect(s.dsn) as conn:
            return conn.execute("SELECT archive_sha FROM sv_transition.overlap_attempts WHERE attempt_id=%s",
                                (attempt,)).fetchone()

    with issuance_hosts(request, cycle, commits) as hosts, \
            overlap_account(Path(sys.executable), normal / "deploy/lan/node_overlap_receiver.py", s.identity,
                            s.home / "ssh-overlap") as account:
        time.sleep(max(0, (until - datetime.now(timezone.utc)).total_seconds()) + 0.2)
        permit = dict(zip(*[iter(map(str, issue_for_node(hosts, cycle, "node2")))] * 2))
        save(TRUST / "overlap-worker.json", dict(
            worker=str(s.worker), workerSha256=digest(s.worker.read_bytes()), workerRoot=str(s.root),
            bundle=str(s.bundle), commit=str(commits / (s.identity + ".json")), inbox=str(inbox),
            first=dict(operation=permit["--first-operation"], batch=permit["--first-batch-manifest"],
                       release=permit["--first-release"], signature=permit["--first-release-signature"])))
        save(TRUST / "overlap-cp.json", dict(
            state=str(cycle.state), batch=str(cycle.bundle), commits=str(commits),
            recoveryDSN=make_conninfo(s.dsn, user=login, password=password), hosts={s.identity: account}))
        grant, signature = signed_attempt(s, issuer, person, signers, origin, commits, ttl=290)
        attempt = json.loads(grant.read_bytes())["attemptId"]
        done = s.root / "overlap-recovery" / ("ATTEMPT-" + attempt) / "completed.json"
        log = private / "apply.log"
        with log.open("wb") as out:
            apply = subprocess.Popen([*command, "apply", "--node", s.identity, "--grant", str(grant),
                                      "--signature", str(signature)], stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, start_new_session=True)
        # The worker finished and only the control host's own record is missing.
        while not done.is_file():
            if apply.poll() is not None:
                note("apply stopped early:", log.read_text(errors="replace")[-300:])
                raise AssertionError("the recovery did not finish on the node")
            time.sleep(0.01)
        os.killpg(apply.pid, signal.SIGKILL)
        apply.wait()
        assert archived(attempt) == (None,), "the interrupted command already settled"
        note("real recovery finished on the node, unsettled on the control host")

        hidden = (password, conninfo_to_dict(s.dsn)["password"])
        with Terminal("/", hide=hidden) as t:
            t.helper("T0")
            text = block("T1", {"후보 저장소 폴더": request["repository"],
                                "최종 승인 SHA 40자": os.environ["FIELD_SHA"], "비공개 작업 폴더": private})
            code, out, _ = t.paste(text.replace("/opt/saintvision/venv/bin/python", sys.executable))
            assert code == 0 and "중단" not in out, out
            t.helper("T2", {"대조한 정기갱신 패키지 폴더": normal, "state 폴더": cycle.state,
                            "이번 묶음 폴더": cycle.bundle}, "BUNDLE=")
            t.helper("P", wanted="GUARD_P_OK")

            def settle(label, code, *words, node=s.identity, signed=signature):
                return expect("NB-47 " + label, t.paste(block("NB-47", {
                    "남은 노드 ID": node, "복구 승인서": grant, "승인 서명": signed})), code, *words, asked=0)
            broken = private / "changed.sig"
            value = json.loads(signature.read_bytes())
            value["issuer"] = ("0" if value["issuer"][0] != "0" else "1") + value["issuer"][1:]
            save(broken, canonical(value))
            settle("with a changed signature", 1, "Overlap recovery failed", signed=broken)
            settle("for another node", 1, "Overlap recovery failed", node=other)
            expect("NB-47 with the blank left in", t.paste(block("NB-47", {
                "남은 노드 ID": None, "복구 승인서": grant, "승인 서명": signature})), 2, "채우지 않은 값", asked=0)
            assert archived(attempt) == (None,)
            before = (s.root / "leaf-rotation.json").read_bytes()
            result = last_json(settle("", 0, "archiveSHA256"))
            assert result == {"attemptId": attempt,
                              "archiveSHA256": json.loads(done.read_bytes())["archiveSHA256"]}
            assert archived(attempt) == (result["archiveSHA256"],)
            assert last_json(settle("again", 0)) == result
            assert (s.root / "leaf-rotation.json").read_bytes() == before

            expect("NB-44r without DIR", t.paste(block("NB-44r")), 1, asked=0)
            folder = private / "departure"
            folder.mkdir(mode=0o700)
            for name in ("approval.json", "signatures.json", "kept.json"):
                save(folder / name, name.encode())
            assert t.paste(f"export DIR='{folder}'")[0] == 0
            out = expect("NB-44r", t.paste(block("NB-44r")), 0, "옮긴 곳: ", asked=0)
            moved = Path(out.split("옮긴 곳: ")[1].splitlines()[0])
            assert {p.name for p in moved.iterdir()} == {"approval.json", "signatures.json"}
            assert [p.name for p in folder.iterdir()] == ["kept.json"]
            expect("NB-44r again with nothing to move", t.paste(block("NB-44r")), 0, "옮긴 곳: ", asked=0)
    s.verify_preserved()
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), {"case": "overlap-publication", "result": "PASS"})
    note("settle PASS")


def main():
    import fixed_renewal_runner as runner
    original = runner.Harness.run_external

    def run_external(self, key, *args, **kwargs):
        if key == "three-renew":
            self.commands[key] = [sys.executable, str(Path(__file__).resolve()), "_stage"]
        return original(self, key, *args, **kwargs)
    with patch.object(runner.Harness, "run_external", run_external):
        runner.main()


if __name__ == "__main__":
    with where():
        stage() if sys.argv[1:2] == ["_stage"] else main()
