( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<look 또는 renew>'
API='<NB-230에 적은 옛 API의 전체 번호 64자>'
KEYS=/etc/saintvision/login-keys/login_keys.py; printf '%s  %s\n' '14f7b602bc20c74ab819ccd55eca6650c9e98503df616f1f4fcea7dfb04724a2' "$KEYS" | sha256sum -c --status || { echo '중단: 로그인 공개키 도구가 없거나 승인된 파일이 아닙니다. NB-198a부터 봅니다' >&2; exit 2; }
env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 "${PYTHON_BIN:?}" -IB - "$STEP" "$API" "$KEYS" "${REPO:?}" <<'PY'
import json, os, re, secrets, shutil, stat, subprocess, sys, tempfile, time
from pathlib import Path, PurePosixPath
HOURS = 72
CHECK = """import json, os, sys
from inv.identity import AccessTokens
with os.fdopen(os.open("/tmp/new", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f: f.write(sys.stdin.buffer.read())
i = json.load(open(os.environ["INV_API_CONFIG"]))["identity"]
AccessTokens(jwks_file="/tmp/new", **{k: i[k] for k in ("tenant_id", "issuer", "audience", "client_ids")}); print("BUNDLE_OK")"""
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def docker(*args, data=b"", why="Docker를 읽지 못했습니다"):
    r = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=90)
    need(r.returncode == 0, why)
    return r.stdout
def host(d, inside):
    """Where the file the old API reads is on this machine, through the one mount that covers it."""
    p = PurePosixPath(inside); need(p.is_absolute() and ".." not in p.parts, "옛 서버 설정의 파일 자리를 읽지 못했습니다")
    over = [m for m in d["Mounts"] if p == PurePosixPath(m["Destination"]) or PurePosixPath(m["Destination"]) in p.parents]
    need(over, "옛 서버의 설정이 이미지 안에 있습니다. 이 블록으로 바꾸지 않고 알립니다")
    m = max(over, key=lambda m: len(PurePosixPath(m["Destination"]).parts))
    need(m["Type"] in ("bind", "volume") and m["Source"], "옛 서버의 설정이 이 PC의 폴더나 볼륨에 있지 않습니다. 알립니다")
    top = Path(m["Source"]).resolve(strict=True); rest = p.relative_to(m["Destination"]); at = top / rest if rest.parts else top
    s = at.lstat(); need(stat.S_ISREG(s.st_mode) and at.resolve() == at and s.st_size <= 65536 and not s.st_mode & 0o022, "옛 서버의 설정이 보통 파일이 아니거나 누구나 바꿀 수 있습니다. 알립니다")
    return at, rest.parts == ()
def left(raw): return json.loads(raw)["expiresAt"] - int(time.time())
def main(step, api, tool, repo):
    need(step in ("look", "renew") and re.fullmatch("[0-9a-f]{64}", api), "STEP과 API를 고치세요")
    d, = json.loads(docker("inspect", "--type", "container", api)); need(d["Id"] == api, "옛 API의 전체 번호가 아닙니다")
    env = dict(x.split("=", 1) for x in d["Config"]["Env"] if "=" in x)
    identity = json.loads(host(d, env["INV_API_CONFIG"])[0].read_bytes())["identity"]
    at, single = host(d, identity["jwks_file"]); old = at.read_bytes(); rest = left(old)
    pin = json.loads((Path(tool).parent / "pin.json").read_bytes())
    need(identity["issuer"] == pin["issuer"], "옛 서버가 믿는 로그인 서버가 NB-198a로 고정한 로그인 서버와 다릅니다. 바꾸지 않고 알립니다")
    print("옛 서버가 로그인을 확인하는 자료:", f"{rest // 3600}시간 남음" if rest > 0 else f"기한이 {-rest // 3600}시간 전에 지남. 옛 서버가 켜지지 않습니다")
    if rest >= HOURS * 3600: print("OLD_LOGIN_ENOUGH", rest // 3600); return
    if step == "look": print("OLD_LOGIN_SHORT", "renew로 다시 붙입니다"); return
    box = Path(tempfile.mkdtemp(prefix="sv-old-login.", dir="/run"))
    try:
        r = subprocess.run([sys.executable, "-IB", tool, repo, "fetch", "166", str(box / "jwks.json")], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=90)
        need(r.returncode == 0, "새 자료를 받지 못했습니다. 옛 자료는 그대로입니다. " + r.stderr.strip()[-300:])
        new = (box / "jwks.json").read_bytes()
    finally: shutil.rmtree(box)
    said = docker("run", "--rm", "-i", "--pull=never", "--log-driver=none", "--network", "none", "--read-only", "--tmpfs", "/tmp:mode=1777", *(("--user", d["Config"]["User"]) if d["Config"]["User"] else ()),
                  "--volumes-from", api + ":ro", "-e", "INV_API_CONFIG=" + env["INV_API_CONFIG"], "--entrypoint", "python", d["Image"], "-c", CHECK, data=new, why="옛 서버의 검사가 새 자료를 받지 않았습니다. 옛 자료는 그대로입니다. 알립니다")
    need(said.strip() == b"BUNDLE_OK", "옛 서버의 검사가 새 자료를 받지 않았습니다. 옛 자료는 그대로입니다. 알립니다")
    need(at.read_bytes() == old, "그사이 옛 자료가 바뀌었습니다. 다시 look부터 봅니다")
    s = at.stat(); draft = at.with_name(f".{at.name}.{secrets.token_hex(8)}")
    try:
        with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
            f.write(new); os.fchown(f.fileno(), s.st_uid, s.st_gid); os.fchmod(f.fileno(), stat.S_IMODE(s.st_mode)); f.flush(); os.fsync(f.fileno())
        os.replace(draft, at)
    finally: draft.unlink(missing_ok=True)
    fd = os.open(at.parent, os.O_DIRECTORY); os.fsync(fd); os.close(fd)
    need(at.read_bytes() == new, "넣은 자료를 다시 읽지 못했습니다. 알립니다")
    now, = json.loads(docker("inspect", "--type", "container", api))
    if single and now["State"]["Status"] == "running": print("켜져 있는 옛 서버는 다음에 켜질 때 새 자료를 읽습니다")
    print("OLD_LOGIN_RENEWED", left(new) // 3600)
try: main(*sys.argv[1:])
except (KeyError, IndexError, TypeError, ValueError, OSError, subprocess.SubprocessError) as e: raise SystemExit(f"중단: 옛 서버의 설정을 읽거나 새 자료를 놓지 못했습니다 ({type(e).__name__}). 옛 서버를 켜지 말고 알립니다") from None
PY
)
