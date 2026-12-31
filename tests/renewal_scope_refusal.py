"""Name the fixed reason when the renewal scope command refuses in a disposable fleet.

The command itself answers with a bounded code. After a refusal only, its read-only check runs once
more with a reporting guard, and nothing except sentences written in the public sources is printed.
"""
import ast
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys

NAME = "provision_renewal_scope.py"
MARK = "renewal-scope-reason "


def public_sentences(root):
    return {node.value for folder in ("tools", "deploy/lan") for path in (root / folder).glob("*.py")
            for node in ast.walk(ast.parse(path.read_bytes()))
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "\n" not in node.value}


def check_only(argv):
    """The same request without its write options."""
    rest, result = iter(argv), []
    for item in rest:
        if item in ("--confirm", "--reason", "--receipt"):
            next(rest)
        elif item not in ("--apply", "--check"):
            result.append(item)
    return [*result, "--check"]


def report(program, argv, stdout, env):
    argv = [str(item) for item in argv]
    program = Path(program).resolve(strict=True)
    known = public_sentences(program.parents[1])
    try:
        code = json.loads(stdout)["refused"]
    except (ValueError, KeyError, TypeError):
        code = "no answer"
    fixed = code in known or code == "no answer" or re.fullmatch("[A-Z][A-Z_]{2,50}", str(code))
    reasons = [code if fixed else "text not public"]
    try:
        again = subprocess.run([sys.executable, __file__, str(program), *check_only(argv)],
                               env=env, capture_output=True, timeout=30)
        found = [line.removeprefix(MARK) for line in again.stderr.decode("utf-8", "replace").splitlines()
                 if line.startswith(MARK)]
        reasons += ([line if line in known else "text not public" for line in found[-1:]]
                    or ["check repeated without a guard refusal"])
    except subprocess.TimeoutExpired:
        reasons.append("check timed out")
    print("joined-refusal scope", "apply" if "--apply" in argv else "check", ": ".join(reasons),
          file=sys.stderr, flush=True)


def main():
    target = Path(sys.argv[1]).resolve(strict=True)
    if target.name != NAME or "--check" not in sys.argv or "--apply" in sys.argv:
        raise ValueError("only the read-only scope check may be repeated")
    sys.argv = [str(target), *sys.argv[2:]]
    sys.path[0] = str(target.parent)
    import node_transition_approval as approval

    def require(condition, message):
        if not condition:
            print(MARK + str(message), file=sys.stderr)
            raise ValueError(message)

    approval.require = require
    runpy.run_path(str(target), run_name="__main__")


if __name__ == "__main__":
    main()
