"""Control-side commands shared by the eight-stage disposable fleet run."""
import json
import signal
import subprocess
import sys
from pathlib import Path

from five_fleet_regular_cycle import publish_json, retain_control_certificate


class FleetCommands:
    """All command paths use one installed CP state and one private synthetic workspace."""

    def __init__(self, workspace, normal_tools, adapter):
        self.home = Path(workspace) / "operator"
        self.state = self.home / "state"
        self.normal_tools = Path(normal_tools)
        self.adapter = Path(adapter)
        self.transition_bundle = self.home / "transition-bundle"

    def call(self, program, *args):
        result = subprocess.run([sys.executable, str(program), *map(str, args)],
                                capture_output=True, timeout=180, stdin=subprocess.DEVNULL)
        if result.returncode != 0:
            raise RuntimeError(f"{program.name} exited {result.returncode}")
        return result.stdout

    def transition(self, action, approval, *args):
        return self.call(self.adapter, action, "--state", self.state, "--bundle", self.transition_bundle,
                         "--approval", approval / "approval.json", "--signature", approval / "approval.sig",
                         *args)

    def switch_three(self, approval, install):
        self.transition("begin", approval)
        self.transition("prepare", approval)
        for slot in ("node2", "node3", "node4"):
            # Installation returns a live receipt produced by the new serving image.
            receipt = install(slot)
            self.transition("stage", approval, "--node-receipt", receipt)
        retain_control_certificate(self.state, self.home / "retired-control")
        self.transition("commit", approval, "--output", self.home / "transition-commits")

    def close_three(self, approval, collect_floor):
        args = ("--state", self.state, "--approval", approval / "approval.json",
                "--signature", approval / "approval.sig")
        tool = self.normal_tools / "node_transition_closure.py"
        nonce = self.call(tool, "challenge", *args).decode("ascii").strip()
        if len(nonce) != 64 or any(c not in "0123456789abcdef" for c in nonce):
            raise ValueError("invalid closure challenge")
        folder = self.home / "closure-floors"
        for slot in ("node2", "node3", "node4"):
            identity, observation = collect_floor(slot, nonce)
            if observation["nodeId"] != identity or observation["nonce"] != nonce:
                raise ValueError("closure proof differs from live challenge")
            publish_json(folder / (identity + ".json"), observation)
        return self.call(tool, "close", *args, "--observations", folder)

    def add(self, slot, approval, grant, until, *, resume=False, renewal=(), interrupt=None):
        if slot not in ("node1", "node5") or until not in ("enrolled", "handed-over"):
            raise ValueError("invalid fleet enrollment stage")
        base = self.home / "initial-delivery" / slot
        args = ["--state", self.state, "--adapter", self.adapter,
                "--membership", grant / "approval.json", "--membership-signature", grant / "approval.sig",
                "--approval", approval / "approval.json", "--signature", approval / "approval.sig",
                "--bundle", self.transition_bundle, "--slot", slot, "--csr", base / "request.pem",
                "--leaf", base / "leaf.pem", "--delivery", base / "delivery.pem", "--until", until]
        if resume:
            args.append("--resume")
        if renewal:
            args.extend(["--", *renewal])
        program = self.normal_tools / "node_fleet_handover.py"
        if interrupt is not None:
            if interrupt not in ("enrollment", "handover"):
                raise ValueError("unsupported interruption")
            boundary = Path(__file__).with_name("five_fleet_interrupt_command.py")
            result = subprocess.run([sys.executable, str(boundary), interrupt, str(program), *map(str, args)],
                                    capture_output=True, timeout=180, stdin=subprocess.DEVNULL)
            if result.returncode != -signal.SIGKILL:
                raise ValueError("operator did not stop at expected process boundary")
            return
        response = self.call(program, *args)
        if response.strip().splitlines()[-1:] != [until.encode("ascii")]:
            raise ValueError("operator enrollment did not confirm its terminal phase")

    def succeed_expired(self, approval, predecessor, sign_checkpoint):
        raw = self.transition("checkpoint", approval, "--predecessor", predecessor)
        checkpoint = json.loads(raw)
        if not isinstance(checkpoint, dict):
            raise ValueError("invalid measured succession checkpoint")
        successor = sign_checkpoint(checkpoint)
        self.transition("supersede", successor)
        return successor
