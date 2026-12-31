"""Run only reviewed, pinned lines on a private hosted fixture."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
data = Path(__file__).with_name("shell_cases.json").read_bytes()
if hashlib.sha256(data).hexdigest() != "519be46532f6711a16ec876e0d0def3593a2130c478dc9410e40c8079f206707":
    raise ValueError("unreviewed lines")
rows = json.loads(data)
bindings = {}
seen = set()


def event(key, status, code=0):
    row = rows[key]
    with (ROOT / "trace.txt").open("a", encoding="ascii") as out:
        print("case", row["step"], row["block"], row["line"], key, status, code, file=out)


def bind(**values):
    bindings.update({k: str(v) for k, v in values.items()})


def render(key, values):
    row = rows[key]
    if set(row["fields"]) != set(values):
        raise ValueError("input table differs")
    text = row["text"]
    for field, value in values.items():
        value = str(value)
        if not re.fullmatch(r"[a-zA-Z0-9_./:+-]+", value):
            raise ValueError("unexpected synthetic input")
        if key == "retire" and field == "second":
            receipts = value.split(":")
            if len(receipts) != 3:
                raise ValueError("expected four surviving receipts")
            # Repeat the second receipt argument once per additional survivor.
            text = text.replace("<second>", row["text"].split("<first>")[1].split("<second>")[0].join(receipts))
        else:
            text = text.replace("<" + field + ">", value)
    return text


def execute(key, *, environment=None, **values):
    if not (os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.geteuid() == 0 and not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")):
        raise RuntimeError("private hosted fixture only")
    event(key, "start")
    code = 125
    try:
        command = render(key, values)
        if key == "path":
            command += '\nprintf "%s" "$PYTHONPATH"'
        if key in ("repo", "normal"):
            command += '\nprintf "%s" "$' + key.upper() + '"'
        env = dict(os.environ if environment is None else environment)
        env.update(bindings)
        proc = subprocess.run(["bash", "-euo", "pipefail", "-c", command], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=900)
        code = proc.returncode
        if code:
            raise RuntimeError("line refused")
        code = 126
        if key in ("repo", "normal", "path"):
            bindings["PYTHONPATH" if key == "path" else key.upper()] = proc.stdout.decode()
            result = None
        elif key == "mask":
            os.umask(0o077)
            result = None
        elif key in ("inspect", "restore", "fleet", "permit"):
            output = {"inspect": lambda: Path(bindings["DIR"]) / "approval.json",
                      "restore": lambda: Path(bindings["RESULT"]),
                      "fleet": lambda: Path(bindings["PRIVATE"]) / "checked.json",
                      "permit": lambda: Path(bindings["PRIVATE"]) / (bindings["SURVIVOR_NODE"] + ".permit")}
            result = json.loads(output[key]().read_bytes())
        else:
            result = json.loads(proc.stdout)
        seen.add(key)
        event(key, "pass")
        return result
    except Exception:
        event(key, "fail", code)
        raise RuntimeError("shell trial stopped") from None


def begin(cycle, target, registry, person):
    execute("repo", repo=ROOT)
    execute("normal", normal=cycle.pilot.parents[1])
    execute("path")
    bind(STATE=cycle.state, NODE=target.identity, BUNDLE=cycle.bundle, DIR=cycle.output / "commits",
         REG=registry, REQUESTER=person, PREV_BUNDLE=cycle.previous_bundle, RESTORE_TOOLS_DIR=ROOT)


def complete():
    skipped = {"handoff", "settle", "fleet", "permit", "stage", "commit"}
    if set(rows) - seen != skipped:
        raise RuntimeError("unexpected coverage")
    for key in sorted(skipped):
        event(key, "not-applicable")
