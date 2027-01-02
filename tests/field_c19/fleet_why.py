"""The relay says only that the fleet check refused. On this disposable machine, note the product's own reason next to it. Nothing is changed:
the check runs and ends as before; only an uncaught error of this one tool is also written down."""
import os
import re
import sys
import time

WHERE = os.environ.get("FLEET_WHY", "/var/tmp/fleet-why")


def hook(kind, error, trace, old=sys.excepthook):
    try:
        words = [kind.__name__, re.sub(r"[^A-Za-z0-9 ;:_.-]", "?", str(error))[:160]]
        while trace:
            frame = trace.tb_frame
            words.append(f"{frame.f_code.co_name}:{trace.tb_lineno}")
            offsets = frame.f_locals.get("offsets")
            if isinstance(offsets, list) and frame.f_code.co_name == "verify_all":
                words.append("offsets " + " ".join(f"{float(value):.3f}" for value in offsets))
                words.append("at node " + str(frame.f_locals.get("node", "none yet"))[-1:])
                proof = frame.f_locals.get("proof")
                if isinstance(proof, dict) and type(proof.get("observedAt")) is int:
                    words.append(f"seen {time.time() - proof['observedAt']:.1f} s ago")
            trace = trace.tb_next
        with open(WHERE, "a") as out:
            out.write("FLEET_CHECK_REFUSED " + " | ".join(words) + "\n")
    except Exception as problem:
        with open(WHERE, "a") as out:
            out.write("FLEET_CHECK_REFUSED unreadable " + type(problem).__name__ + "\n")
    old(kind, error, trace)


if any(str(word).endswith("/node_fleet_preflight.py") for word in getattr(sys, "orig_argv", [])):
    sys.excepthook = hook


def install():
    import pathlib
    import subprocess
    places = {sys.executable, "/usr/bin/python3"}
    for python in places:
        where = subprocess.run([python, "-c", "import site; print(site.getsitepackages()[0])"], capture_output=True, text=True, check=True).stdout.strip()
        pathlib.Path(where).mkdir(parents=True, exist_ok=True)
        pathlib.Path(where, "fleet_why.py").write_bytes(pathlib.Path(__file__).read_bytes())
        pathlib.Path(where, "fleet_why.pth").write_text("import fleet_why\n")
        trial = subprocess.run([python, "-c", "import sys; sys.exit('fleet_why' not in sys.modules)"])
        assert trial.returncode == 0, python
