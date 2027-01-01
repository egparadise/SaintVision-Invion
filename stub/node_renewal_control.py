"""Stand-in for the database side of a stop permit. Remembers one phase per attempt."""
import json, sys, time
from pathlib import Path
operation, a = sys.argv[1], sys.argv[2:]
at = lambda k: a[a.index("--" + k) + 1]
home = Path("/run/trial-phase"); home.mkdir(exist_ok=True)
mark = home / at("attempt")
assert at("dsn-file") == "/etc/saintvision/stop-permit/worker.dsn"
if operation == "status":
    answer = {"phase": mark.read_text() if mark.exists() else None}
elif operation == "hold":
    answer = "restarting"; mark.write_text(answer)
else:
    q = json.loads(Path(at("request")).read_text())
    now = int(time.time())
    reply = {"body": dict(q, issuedAt=now, expiresAt=now + 20), "signature": "4" * 128}
    (Path(at("exchange")) / (q["nonce"] + ".reply.json")).write_text(json.dumps(reply, sort_keys=True, separators=(",", ":")))
    answer = "issued"; mark.write_text("verified")
print(json.dumps({"result": answer}))
