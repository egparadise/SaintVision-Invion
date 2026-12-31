"""Hosted only. Reach the installed withdrawal prepare in both orders without the one-hour wait.

No observation is backdated. The two real probes are seconds apart, so a correct prepare must
refuse with the observation interval, which it checks after every batch, roster, channel and
lineage check. The database rehearsal behind that check is not reached here.
"""
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import joined_departure_stage as stage
import five_fleet_joined_departure as journey

INTERVAL = "Device withdrawal refused: failure observation interval differs.\n"
EARLY = journey.EARLY.decode()


class Reached(Exception):
    pass


def public(result, normal):
    """Only fixed sentences from the public sources, exception class names and module names."""
    text = result.stderr.decode("utf-8", errors="replace")
    if result.returncode == 0:
        return "accepted"
    found = re.fullmatch(r"Device withdrawal refused: (.+)\.\n", text)
    if found:
        fixed = {node.value for folder in ("tools", "deploy/lan") for path in (normal / folder).glob("*.py")
                 for node in ast.walk(ast.parse(path.read_bytes()))
                 if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        return "refused: " + found[1] if found[1] in fixed else "refused: sentence not public"
    found = re.fullmatch(r"Device withdrawal refused \(([A-Za-z]+)\)\.\n", text)
    if found:
        return "refused by " + found[1]
    found = re.search(r"\nModuleNotFoundError: No module named '([a-z_.]+)'\n\Z", text)
    return "module missing " + found[1] if found else "other failure"


class Probe(journey.Retirement):
    failures = []

    def invoke(self, action, early=False):
        assert action == "prepare"
        normal = self.cycle.pilot.parents[1]
        output = self.root / "approval.json"
        command = [sys.executable, self.program, action, "--state", self.cycle.state, "--commits", self.commits]
        for key in ("first-probe", "second-probe", "onsite-evidence"):
            command.extend(("--" + key, self.root / (key + ".json")))
        command.extend(("--roster", self.root / "roster.json", "--node", self.node, "--requester", self.people[0],
                        "--isolated-at", self.isolated, "--output", output))
        bare = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        repo = journey.ROOT
        # The same order as the field procedure.
        field = os.pathsep.join(map(str, (normal / "deploy/lan", normal / "tools", repo, repo / "src",
                                          repo / "services/control-plane/src")))
        step = "before-departure" if early else "after-departure"
        for label, env, wanted in (("no-path", bare, None), ("field-path", dict(bare, PYTHONPATH=field),
                                                             EARLY if early else INTERVAL)):
            result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=60, env=env)
            print("withdrawal-probe", step, label, public(result, normal), file=sys.stderr, flush=True)
            if wanted is not None and (result.returncode, result.stdout, result.stderr) != (1, b"", wanted.encode()):
                self.failures.append(step)
            assert not output.exists()

    def record(self):
        self.invoke("prepare")
        raise Reached


if __name__ == "__main__":
    journey.Retirement = Probe
    journey.time = SimpleNamespace(sleep=lambda _: time.sleep(2))
    try:
        stage.main()
    except Reached:
        pass
    assert not Probe.failures, "withdrawal prepare refused for another reason"
    order = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())["extra"]["joinedOrder"]
    journey.publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), {"case": order, "result": "PASS"})
