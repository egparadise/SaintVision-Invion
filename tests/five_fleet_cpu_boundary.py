"""Hosted-only driver that invokes the CPU command on return from the real preflight."""
import dis
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys


def run_after_preflight(program, args, contract, execute):
    original = Path(program).resolve()
    preflight = original.with_name("node_work_preflight.py")
    calls = 0

    def returned(frame, event, arg):
        nonlocal calls
        if (event == "return" and frame.f_code.co_name == "before_regular_batch"
                and frame.f_code.co_filename == str(preflight)
                and dis.opname[frame.f_code.co_code[frame.f_lasti]] in ("RETURN_VALUE", "RETURN_CONST")):
            if calls:
                raise RuntimeError("unexpected repeated ordinary renewal preflight")
            calls += 1
            execute(contract)

    sys.argv = [str(original), *args]
    sys.path.insert(0,str(original.parent))
    sys.setprofile(returned)
    try:
        runpy.run_path(str(original),run_name="__main__")
    finally:
        sys.setprofile(None)
    if calls != 1:
        raise RuntimeError("required CPU start after ordinary renewal preflight was not reached")


def expect_busy(program, args):
    """Return 1 only if the packaged CLI actually failed its database work check."""
    original = Path(program).resolve()
    sys.path.insert(0, str(original.parent))
    import node_work_preflight as checks

    if Path(checks.__file__).resolve() != original.with_name("node_work_preflight.py"):
        raise RuntimeError("unexpected packaged preflight")
    checked = checks.before_regular_batch
    refused = False

    def observe(*values, **options):
        nonlocal refused
        try:
            return checked(*values, **options)
        except checks.PendingWorkError:
            refused = True
            raise

    checks.before_regular_batch = observe
    sys.argv = [str(original), *args]
    try:
        runpy.run_path(str(original), run_name="__main__")
    except SystemExit as exc:
        if exc.code == 1 and refused:
            return 1
    finally:
        checks.before_regular_batch = checked
    return 2


def launch(contract):
    input_path, output_path = map(Path, (contract["inputPath"],contract["outputPath"]))
    if (contract["command"],contract["callAfter"],contract["callBefore"]) != (
            "cpu-start","five-rerenew-preflight","any node restart"):
        raise ValueError("unexpected CPU callback boundary")
    spec = json.loads(input_path.read_bytes())
    if (spec.get("schemaVersion") != "node-five-fleet-cpu-input:1" or spec.get("command") != "cpu-start"
            or input_path.name != "start-input.json" or output_path != input_path.with_name("start-output.json")
            or output_path.exists() or spec["renewalStage"] != "five-rerenew" or spec["preflightCompleted"] is not True):
        raise ValueError("unexpected CPU callback receipt paths or stage")
    # Only the repository's fixed synthetic CPU helper is executable.
    if contract["argv"] != ["{python}","tests/five_fleet_cpu.py","cpu-start"]:
        raise ValueError("unexpected CPU callback command")
    env = dict(os.environ,NODE_FIVE_FLEET_INPUT=str(input_path),NODE_FIVE_FLEET_OUTPUT=str(output_path))
    subprocess.run([sys.executable,str(Path(__file__).with_name("five_fleet_cpu.py")),"cpu-start"],
                   env=env,check=True,timeout=40)
    receipt = json.loads(output_path.read_bytes())
    if (receipt.get("schemaVersion") != "node-five-fleet-cpu-output:1"
            or receipt.get("status") != "STARTED" or receipt.get("proofPath") != spec["proofPath"]
            or not isinstance(receipt.get("jobId"), str) or not receipt["jobId"]
            or not Path(spec["proofPath"]).is_file()):
        raise ValueError("CPU workload did not start")


if __name__ == "__main__":
    contract_file,program,*args = sys.argv[1:]
    if contract_file == "--expect-busy":
        try:
            raise SystemExit(expect_busy(program, args))
        except Exception:
            raise SystemExit(2) from None
    run_after_preflight(program,args,json.loads(Path(contract_file).read_bytes()),launch)
