"""Stand-in for the owner's window, which needs systemd and a terminal. Same socket, same questions, only the fleet check and the roster.

note BATCH NODE DEPARTURE | serve BATCH
"""
import json, os, socket, sys, time
from pathlib import Path
sys.path[:0] = ["/opt/saintvision/repo/fieldtrial"]
import departure_note as d
os.umask(0o077)
if sys.argv[1] == "note":
    batch, node, home = sys.argv[2:]
    d.put(d.HOME / (batch + ".json"), d.canonical(dict(batch=batch, node=node, departure=home, revocations=home, tenant="t", epoch="e",
                                                       approval=d.digest((Path(home) / "approval.json").read_bytes()))))
    sys.exit()
d.folder(d.RUN)
with socket.socket(socket.AF_UNIX) as door:
    door.bind(str(d.RUN / "window"))
    door.listen(4)
    while True:
        line = door.accept()[0]
        with line:
            raw = b""
            while not raw.endswith(b"\n") and (part := line.recv(4096)):
                raw += part
            q = json.loads(raw)
            listed = Path("/etc/saintvision/trial-roster", q["value"]) if q["kind"] == "roster" else None
            ok = q["batch"] == sys.argv[2] and listed.exists() if listed else q["kind"] == "fleet" and q["batch"] == sys.argv[2] and len(list((d.PROOFS / q["value"]).iterdir())) == 4
            out = listed.read_bytes() if ok and listed else json.dumps(dict(body=dict(kind="fleet", issued=time.time(), batch=q["batch"]), signature="2" * 128)).encode()
            line.sendall(d.canonical(dict(ok=ok, out=out.hex() if ok else "")))
