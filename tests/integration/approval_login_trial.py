import json
from pathlib import Path
checks = {}
def invoke(stage, expected=True):
    import subprocess
    src = Path(__file__).with_name("approval_steps.json")
    snippets = json.loads(src.read_bytes())
    result = subprocess.run(["bash", "--noprofile", "--norc", "-s"],
                            input=snippets[stage].encode(),
                            capture_output=True, timeout=240)
    if expected != (result.returncode == 0):
        import re
        for match in re.findall(rb'(?:File "<stdin>", line |STOP )(\d+)', result.stderr):
            checks['line_' + str(int(match))] = False
        checks["failed_" + stage.replace("-", "_")] = True
        raise AssertionError(stage)
