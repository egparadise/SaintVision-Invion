"""Stands for Docker Desktop's engine on its named pipe. It keeps two stores apart and answers only what NB-443 asks. Nothing is really run. python pipe_engine.py <state file>"""
import _winapi, json, re, sys, threading, time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
STATE = Path(sys.argv[1]); lock = threading.Lock(); TAR = b"tar of the user's images " * 4000
def answer(method, path, body):
    s = json.loads(STATE.read_text("utf-8")); here = s[s["store"]]; u = urlsplit(path); w = [unquote(x) for x in u.path.strip("/").split("/")]; q = parse_qs(u.query); s["log"].append(method + " /" + "/".join(w[:1] + w[2:])); code, out = 404, {"message": "unknown"}
    find = lambda k: next((c for c in here["containers"] if k in (c["Id"], c["Name"][1:])), None)
    if w == ["info"]: code, out = 200, {"OSType": "linux", "OperatingSystem": "Docker Desktop", "DriverStatus": [["driver-type", "io.containerd.snapshotter.v1"]] if s["store"] == "containerd" else [["Backing Filesystem", "extfs"]]}
    elif w == ["containers", "json"]: code, out = 200, [{"Id": c["Id"]} for c in here["containers"]]
    elif w == ["v1.44", "system", "df"]: code, out = 200, {"Volumes": [dict(v, UsageData={"Size": 5000}) for v in s["volumes"]]}
    elif w == ["volumes"]: code, out = 200, {"Volumes": s["volumes"]}
    elif w == ["networks"]: code, out = 200, s["networks"]
    elif w == ["images", "json"]: code, out = 200, [{"RepoTags": [n]} for n in here["images"]]
    elif w == ["images", "get"]: code, out = 200, TAR
    elif w == ["images", "load"]: code, out = (200, b"{}") if body == TAR else (500, {}); here["images"].update({n: dict(s["classic"]["images"][n], Id="sha256:" + "e" * 64) for n in s["classic"]["images"]})
    elif w[0] == "images" and w[-1] == "json": i = here["images"].get("/".join(w[1:-1])); code, out = (200, i) if i else (404, {})
    elif w == ["containers", "create"]:
        b = json.loads(body); h = b.pop("HostConfig"); b.pop("NetworkingConfig", None); cid = ("%x" % (len(s["log"]) + 4096)).rjust(64, "a"); b.setdefault("Hostname", cid[:12]); old = next(c for c in s["classic"]["containers"] if c["Name"][1:] == q["name"][0])
        here["containers"].append(dict(old, Id=cid, Config=b, HostConfig=h, Image="sha256:" + "e" * 64, State={"Status": "created", "Running": False, "StartedAt": ""})); code, out = 201, {"Id": cid}
    elif w[0] == "containers" and find(w[1]):
        c = find(w[1])
        if w[2] == "json": code, out = 200, c
        elif w[2] in ("export", "archive"): code, out = 200, TAR
        elif w[2] == "changes": code, out = 200, c["Changes"] if s["store"] == "classic" else []
        elif w[2] in ("stop", "start"): c["State"].update(Status="running" if w[2] == "start" else "exited", Running=w[2] == "start"); code, out = 204, b""
    STATE.write_text(json.dumps(s), "utf-8"); return code, out if isinstance(out, bytes) else json.dumps(out).encode()
def serve(h):
    try:
        raw = b""
        while b"\r\n\r\n" not in raw: raw += _winapi.ReadFile(h, 65536)[0]
        head, body = raw.split(b"\r\n\r\n", 1); size = int((re.search(rb"(?i)content-length: (\d+)", head) or [0, 0])[1])
        while len(body) < size: body += _winapi.ReadFile(h, 65536)[0]
        m, p, _ = head.split(b"\r\n")[0].decode().split(" ")
        with lock: code, out = answer(m, p, body)
        if code == 204: text = b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n"
        else: text = b"HTTP/1.1 %d X\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n\r\n" % code + b"".join(b"%x\r\n%s\r\n" % (len(x), x) for x in (out[i:i + 9000] for i in range(0, len(out), 9000))) + b"0\r\n\r\n"
        _winapi.WriteFile(h, text); time.sleep(0.5)
    except OSError as e: print("pipe", e, flush=True)
    finally: _winapi.CloseHandle(h)
while True:
    h = _winapi.CreateNamedPipe(r"\\.\pipe\dockerDesktopLinuxEngine", 3, 0, 255, 1 << 20, 1 << 20, 0, 0)
    try: _winapi.ConnectNamedPipe(h)
    except OSError as e:
        if e.winerror != 535: raise
    threading.Thread(target=serve, args=(h,), daemon=True).start()
