"""Read the observation guard on an ephemeral Linux runner with synthetic public keys."""
import hashlib
import json
import re
import time
from pathlib import Path

from common import PRIVATE, Site, run
from login_keys import API, AT, NAME, LoginServer, into, put
from server_config import IMAGE, jwks

src = Path(__file__).with_name("NB-202.bash").read_bytes()
pin = hashlib.sha256(src).hexdigest()
assert pin == "f41204909078d379c6c6a907f16531efa2aba3ef8cb11ea093b072eb66bf7d99"
vol = "observation-test"
box = PRIVATE / "observation"
server = LoginServer(box, jwks(6)["keys"])
home = box / "config"
home.mkdir(mode=0o700)
put(home / "api.json", dict(identity=dict(issuer=server.issuer, jwks_file=API + "/jwks.json")))
assert vol not in run("docker", "volume", "ls", "-q").splitlines()
assert NAME not in run("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()
cid = None
run("docker", "volume", "create", vol)


def snapshot():
    state = json.loads(run("docker", "inspect", cid))[0]
    assert state["State"]["Running"] and state["Name"] == "/" + NAME
    data = run("docker", "exec", cid, "sha256sum", API + "/api.json", API + "/jwks.json")
    return state["State"]["StartedAt"], data


def probe(why=None):
    before = snapshot()
    start = int(time.time())
    code, out, questions = t.paste(src.decode())
    assert not questions and before == snapshot()
    if why:
        assert code and why in out and "LOGIN_KEYS_CHECKED" not in out and "LOGIN_KEYS_ENOUGH" not in out
        print("REFUSED", why, code, flush=True)
    else:
        assert code == 0 and "LOGIN_KEYS_ENOUGH" in out and "종료 코드 0" in out
        stamp, = re.findall(r"LOGIN_KEYS_CHECKED (\S+)", out)
        import calendar
        assert start <= calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")) <= time.time()
        print("LOGIN_KEYS_ENOUGH LOGIN_KEYS_CHECKED", stamp, flush=True)


try:
    with Site(pc3=True, login=True) as t:
        server.pinned(t)
        for hours in (47, 49):
            put(home / "jwks.json", dict(issuer=server.issuer, expiresAt=int(time.time()+hours*3600), keys=server.keys))
            into(vol, IMAGE, home)
            if not cid:
                cid = run("docker", "run", "-d", "--name", NAME, "--network", "none", "--user", "65532:65532",
                          "--mount", f"type=volume,source={vol},target={API},readonly",
                          "--entrypoint", "python", IMAGE, "-c", "import time; time.sleep(600)")
                probe("시작하지 않습니다")
            else:
                probe()
                original = Path(AT).read_bytes()
                try:
                    Path(AT).write_bytes(original + b"\n")
                    probe("승인된 파일이 아닙니다")
                finally:
                    Path(AT).write_bytes(original)
                probe()
finally:
    server.server.shutdown()
    if cid:
        run("docker", "rm", "-f", cid)
    run("docker", "volume", "rm", vol)
assert vol not in run("docker", "volume", "ls", "-q").splitlines()
assert NAME not in run("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()
print("OWNER_OK 202", pin)
