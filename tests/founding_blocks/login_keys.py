"""The login server's public keys for the running server: read what is left, replace only when it is too short.

pin     ISSUER CA KEYS_SHA   keep the approved address, TLS root and key set (KEYS_SHA none: only show the key set)
fetch   HOURS OUT            a new bundle in a new file, for a configuration that is not in use yet
file    HOURS PATH           the same rule for the bundle of a configuration folder before its volume is made
need    HOURS                the running server: change nothing when HOURS are left, otherwise put a new bundle
check   HOURS                the running server: change nothing at all, refuse when fewer than HOURS are left
"""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import ssl
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, build_opener

HOME, NAME, ROOT = Path("/etc/saintvision/login-keys"), "saintvision-control-plane", "/run/saintvision"
WRITER = "sv-login-keys-put"
SELF = Path(__file__).resolve()


class Stop(Exception):
    pass


def need(ok, text):
    if not ok:
        raise Stop(text)


def owned(path, *, folder=False):
    info = path.lstat()
    need((stat.S_ISDIR if folder else stat.S_ISREG)(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022, "root만 바꿀 수 있는 자리가 아닙니다")
    return path


def docker(*args, data=b"", why="서버나 설정 볼륨을 읽거나 쓰지 못했습니다"):
    done = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=60)
    need(not done.returncode, why)
    return done.stdout


def keyset(bundle):
    rows = sorted([k["kid"], k["n"], k["e"]] for k in bundle["keys"])
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def until(bundle):
    return datetime.fromtimestamp(bundle["expiresAt"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def left(bundle):
    need(set(bundle) == {"issuer", "expiresAt", "keys"} and type(bundle["expiresAt"]) is int, "공개키 묶음의 형식이 다릅니다")
    rest = (bundle["expiresAt"] - time.time()) / 3600
    need(rest <= 168, "공개키 묶음의 기한이 7일을 넘습니다. 쓰지 않습니다. 총괄에게 알립니다")
    return rest


def replace(path, raw, mode=0o600):
    draft = path.with_name("." + path.name + ".new")
    with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode), "wb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    os.replace(draft, path)
    at = os.open(path.parent, os.O_RDONLY)
    os.fsync(at)
    os.close(at)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Stop("로그인 서버가 다른 주소로 보냈습니다")


def product(repo):
    """The product's own rules for a bundle, from the approved checkout."""
    spec = importlib.util.spec_from_file_location("bundle_rules", owned(Path(repo) / "tools/make_oidc_trust_bundle.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def receive(issuer, ca, repo):
    """Only the pinned TLS root, no proxy, no redirect; the server must itself name this issuer and this key address."""
    need(issuer.startswith("https://") and not issuer.endswith("/") and not urlsplit(issuer).username, "로그인 서버 주소는 끝 빗금 없는 https 주소여야 합니다")
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(ca))), NoRedirect())

    def get(url):
        try:
            with opener.open(url, timeout=10) as answer:
                raw = answer.read(262145)
                need(answer.status == 200 and len(raw) <= 262144, "로그인 서버의 답이 다릅니다")
                return json.loads(raw)
        except Stop:
            raise
        except Exception as error:
            raise Stop(f"로그인 서버를 고정한 인증서로 확인하지 못했습니다 ({type(error).__name__})") from None
    keys = issuer + "/protocol/openid-connect/certs"
    said = get(issuer + "/.well-known/openid-configuration")
    need(isinstance(said, dict) and said.get("issuer") == issuer and said.get("jwks_uri") == keys, "로그인 서버가 알리는 주소나 발급자가 승인한 것과 다릅니다")
    rules = product(repo)
    try:
        return rules.build_bundle(get(keys), issuer=issuer, now=datetime.now(timezone.utc), ttl_seconds=7 * 86400)
    except rules.BundleRefused as error:
        raise Stop("제품이 받지 않는 공개키입니다: " + str(error)[:120]) from None


def pinned():
    row = json.loads(owned(HOME / "pin.json").read_bytes())
    ca = owned(HOME / "ca.pem")
    need(set(row) == {"issuer", "caSHA256", "keysSHA256"} and hashlib.sha256(ca.read_bytes()).hexdigest() == row["caSHA256"], "고정한 인증서가 기록과 다릅니다. 고정하다가 끊겼으면 NB-198a를 처음부터 다시 붙입니다. 서버의 공개키는 바꾸지 않았습니다")
    return row, ca


def fresh(hours, repo):
    row, ca = pinned()
    bundle = receive(row["issuer"], ca, repo)
    need(keyset(bundle) == row["keysSHA256"], "로그인 서버의 서명 공개키가 승인한 것과 다릅니다. 넣지 않았습니다. 총괄에게 알립니다")
    need(left(bundle) >= hours, "새 묶음도 필요한 시간만큼 남지 않습니다")
    return bundle, (json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def same_login(bundle, row):
    need(bundle["issuer"] == row["issuer"], "지금 묶음의 발급자가 승인한 로그인 서버와 다릅니다")
    need(keyset(bundle) == row["keysSHA256"], "지금 묶음의 서명 공개키가 승인한 것과 다릅니다. 총괄에게 알립니다")


def ended(mark):
    """Only the container with this call's own random label, removed by its ID. A failed removal never counts as an end."""
    for _ in range(5):
        rows = docker("ps", "-aq", "--no-trunc", "--filter", f"label={WRITER}={mark}").decode().split()
        if not rows:
            return
        subprocess.run(["docker", "rm", "-f", *rows], capture_output=True, timeout=60)
        time.sleep(1)
    raise Stop("쓰기가 끝나지 않았습니다")


class Server:
    def __init__(self):
        self.read_state()
        volumes = [m["Name"] for m in self.now["Mounts"] if m["Destination"] == ROOT and m["Type"] == "volume"]
        need(len(volumes) == 1, "서버의 설정 볼륨이 하나가 아닙니다")
        self.volume, self.image = volumes[0], self.now["Image"]
        self.identity = json.loads(self.read("api.json"))["identity"]
        folder, self.file = self.identity["jwks_file"].rsplit("/", 1)
        need(folder == ROOT and self.identity["issuer"] == pinned()[0]["issuer"], "서버 설정의 로그인 서버 주소가 승인한 것과 다릅니다")

    def read_state(self):
        self.now = json.loads(docker("inspect", "--type", "container", NAME, why="서버 컨테이너가 없습니다"))[0]
        return self.now["State"]

    def inside(self, code, *args, data=b"", write=False, name=()):
        mount = f"type=volume,source={self.volume},target={ROOT}" + ("" if write else ",readonly")
        # No log driver: what a helper prints goes to this process only, never to the engine's own records.
        return docker("run", "--rm", "-i", *name, "--log-driver=none", "--pull=never", "--network", "none", "--read-only", "--user", "65532:65532", "--mount", mount, "--entrypoint", "python", self.image, "-c", code, *args, data=data)

    def read(self, name):
        return self.inside("import sys; sys.stdout.buffer.write(open(sys.argv[1], 'rb').read())", ROOT + "/" + name)

    def put(self, raw, mark):
        """Written beside the old file, read by the server's own verifier, and only then renamed over the old one."""
        self.inside("""import json, os, sys
from inv.identity import AccessTokens
raw, at = sys.stdin.buffer.read(), sys.argv[1]
new = at + ".new"
with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "wb") as out:
    out.write(raw); out.flush(); os.fsync(out.fileno())
i = json.load(open("/run/saintvision/api.json"))["identity"]
AccessTokens(jwks_file=new, **{k: i[k] for k in ("tenant_id", "issuer", "audience", "client_ids")})
os.replace(new, at)
fd = os.open(os.path.dirname(at), os.O_RDONLY); os.fsync(fd)""", ROOT + "/" + self.file, data=raw, write=True, name=("--label", WRITER + "=" + mark))

    def publish(self, old, raw):
        """After any failure this call's own writer is proved gone first, then the file itself says which bundle is in place."""
        need(not docker("ps", "-q", "--filter", "label=" + WRITER), "앞에서 넣다가 끊긴 쓰기가 아직 돌고 있습니다. 1분 뒤 같은 블록을 다시 붙입니다")
        mark = secrets.token_hex(16)
        try:
            self.put(raw, mark)
            return
        except (Stop, subprocess.TimeoutExpired):
            try:
                ended(mark)
            except (Stop, subprocess.TimeoutExpired):
                raise Stop("새 묶음을 넣다가 멈췄고 그 쓰기가 끝났는지 확인하지 못했습니다. 지금 어느 묶음인지 미확인입니다. 서버를 다시 켜지 말고 총괄에게 알립니다") from None
        try:
            now = self.read(self.file)
        except (Stop, subprocess.TimeoutExpired):
            raise Stop("새 묶음을 넣다가 멈췄고 지금 어느 묶음인지 읽지 못했습니다. 서버를 다시 켜지 말고 NB-198b를 check로 붙여 확인합니다") from None
        if now == raw:
            return
        need(now == old, "지금 묶음이 앞의 것도 새것도 아닙니다. 서버를 다시 켜지 말고 총괄에게 알립니다")
        raise Stop("새 묶음을 넣지 못했습니다. 앞의 묶음은 그대로입니다. 까닭을 고친 뒤 같은 블록을 다시 붙입니다")


def running(hours, repo, *, change):
    row, _ = pinned()
    server = Server()
    state = server.now["State"]
    old = server.read(server.file)
    held = json.loads(old)
    same_login(held, row)
    rest = left(held)
    print("로그인 공개키의 기한", until(held), "남은 시간", round(rest, 1), "필요한 시간", hours)
    if rest >= hours:
        print("LOGIN_KEYS_ENOUGH")
        return
    need(change, "로그인 공개키가 필요한 시간보다 먼저 끝납니다. 시작하지 않습니다. NB-198b로 새로 넣은 뒤 다시 확인합니다")
    _, raw = fresh(hours, repo)
    server.publish(old, raw)
    after = server.read_state()
    word = "서버는 꺼져 있습니다" if not after["Running"] else "서버는 다시 켜지 않았습니다" if after["StartedAt"] == state["StartedAt"] else "서버가 그 사이에 다시 켜졌습니다"
    print("LOGIN_KEYS_RENEWED", until(json.loads(raw)), word)


def main(words):
    need(os.geteuid() == 0 and SELF == HOME / "login_keys.py", "root로 정해진 자리의 도구를 쓰세요")
    owned(HOME, folder=True)
    need(len(words) >= 3, "인자가 다릅니다")
    repo, step, *rest = words
    need(len(rest) == {"pin": 3, "fetch": 2, "file": 2, "need": 1, "check": 1}.get(step, -1), "인자가 다릅니다")
    lock = os.open(HOME, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise Stop("다른 창에서 같은 작업이 돌고 있습니다") from None
    if step == "pin":
        issuer, ca, wanted = rest
        raw = Path(ca).read_bytes()
        bundle = receive(issuer, ca, repo)
        print("서명 공개키 번호", *(k["kid"] for k in bundle["keys"]))
        print("KEYS_SHA256", keyset(bundle))
        if wanted == "none":
            print("아직 고정하지 않았습니다. 로그인 서버 관리 화면의 서명 키 번호와 대조한 뒤 이 값으로 다시 붙입니다")
            return
        need(wanted == keyset(bundle), "적은 KEYS_SHA256과 다릅니다. 고정하지 않았습니다")
        if (HOME / "pin.json").exists() and json.loads((HOME / "pin.json").read_bytes())["issuer"] != issuer:
            raise Stop("이미 다른 로그인 서버가 고정돼 있습니다. 바꾸지 않았습니다")
        replace(HOME / "ca.pem", raw)
        replace(HOME / "pin.json", json.dumps(dict(issuer=issuer, caSHA256=hashlib.sha256(raw).hexdigest(), keysSHA256=wanted), sort_keys=True).encode())
        print("LOGIN_KEYS_PINNED")
        return
    need(rest[0].isdigit() and 1 <= int(rest[0]) <= 166, "필요한 시간은 1부터 166까지입니다")
    hours = int(rest[0])
    if step in ("need", "check"):
        running(hours, repo, change=step == "need")
        return
    path = Path(rest[1])
    need(path.is_absolute() and path == path.resolve(), "절대 경로를 적으세요")
    owned(path.parent, folder=True)
    if step == "fetch":
        need(not os.path.lexists(path), "OUT이 이미 있습니다")
    else:
        held = json.loads(owned(path).read_bytes())
        same_login(held, pinned()[0])
        if left(held) >= hours:
            print("LOGIN_KEYS_ENOUGH", until(held))
            return
    bundle, raw = fresh(hours, repo)
    replace(path, raw)
    print("LOGIN_KEYS_READY", until(bundle))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Stop as error:
        raise SystemExit("중단: " + str(error)) from None
    except Exception as error:
        raise SystemExit("중단: 로그인 공개키를 확인하지 못했습니다 (" + type(error).__name__ + ")") from None
