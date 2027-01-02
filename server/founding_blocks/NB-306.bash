( start || exit
set +x
KEY='<PC5 창이 낸 여덟 줄. 줄바꿈이 있는 그대로>'
CODE='<PC5 창의 열쇠 확인 글자 열두 자. 그 창을 보고 손으로 적음>'
[[ $(id -u) = 0 ]] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
filled "${PYTHON_BIN-}"; KEY="$(printf '%s' "$KEY" | tr -d ' \t\r\n')"; [[ $KEY =~ ^[A-Za-z0-9+/]{512}$ ]] || { echo '중단: KEY에 PC5가 낸 여덟 줄을 모두 붙입니다' >&2; exit 2; }
[[ $CODE =~ ^[0-9a-f]{12}$ ]] || { echo '중단: CODE에 PC5 창의 열쇠 확인 글자 열두 자를 적습니다' >&2; exit 2; }
export KEY CODE; PATH=/usr/bin:/bin "$PYTHON_BIN" -I -B - <<'PY'
import base64, hashlib, json, os, re, subprocess
from pathlib import Path
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
raw = base64.b64decode(os.environ.pop("KEY")); n = int.from_bytes(raw, "big")
need(n.bit_length() == 3072 and n % 2, "PC5가 낸 열쇠가 아닙니다")
# 사람이 PC5 창에서 보고 적은 글자와 같을 때만 비밀값을 읽고 잠근다
need(hashlib.sha256(raw).hexdigest()[:12] == os.environ.pop("CODE"), "KEY가 PC5 창의 열쇠 확인 글자와 맞지 않습니다. 아무것도 잠그지 않았습니다. PC5 창의 여덟 줄과 글자를 다시 봅니다")
F = Path("/root/sv-observer-client/secret")
need(os.path.lexists(F), "NB-305가 만든 비밀값 파일이 없습니다")
d, s = F.parent.lstat(), F.lstat(); need((d.st_mode, d.st_uid) == (0o40700, 0) and (s.st_mode, s.st_uid, s.st_nlink) == (0o100600, 0, 1), "비밀값 파일이 NB-305가 만든 모양이 아닙니다")
secret = F.read_text("ascii"); need(re.fullmatch(r"[\x21-\x7e]{16,300}", secret), "비밀값 파일의 내용이 이상합니다")
# 지금 켜져 있는 서버가 받아 주는 계정과 프로젝트만 보낸다
code = "import json;i=json.load(open('/run/saintvision/api.json'))['identity'];print(json.dumps([i['issuer'],i.get('node_observer')]))"
try: done = subprocess.run(["docker", "exec", "saintvision-control-plane", "python", "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
except (OSError, subprocess.TimeoutExpired): done = None
need(done and done.returncode == 0, "지금 서버의 설정을 읽지 못했습니다")
issuer, given = json.loads(done.stdout)
need(type(given) is dict and given.get("client_id") == "inv-node-observer", "지금 서버가 관측 계정을 받지 않습니다. NB-307과 서버를 다시 켜는 일을 먼저 합니다")
need(re.fullmatch(r"https://([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}/realms/[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", issuer) and re.fullmatch("prj_[0-9A-HJKMNP-TV-Z]{26}", given["project_id"]), "서버 설정의 로그인 주소나 프로젝트가 이상합니다")
body = json.dumps({"c": given["client_id"], "i": issuer, "p": given["project_id"], "s": secret}, separators=(",", ":")).encode("ascii")
need(len(body) <= 318, "보낼 값이 너무 깁니다. 알려 주세요")
sealed = base64.b64encode(rsa.RSAPublicNumbers(65537, n).public_key().encrypt(body, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode()
print("로그인 서버", issuer); print("프로젝트", given["project_id"]); print("열쇠 확인 글자가 PC5의 것과 같습니다")
print("아래 여덟 줄을 복사해 기다리고 있는 PC5 창에 붙입니다. 그 창만 풀 수 있습니다")
for i in range(0, 512, 64): print(sealed[i:i + 64])
print("SEALED 8")
PY
)
