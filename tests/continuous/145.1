( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
OUT='<새로 만들 보호 폴더의 절대 경로. 부모는 root만 여는 폴더>'
filled "$OUT"; [[ $OUT = /* && ! -e $OUT && ! -L $OUT ]] || { echo '중단: OUT은 아직 없는 절대 경로여야 합니다' >&2; exit 2; }
PARENT="$(dirname -- "$OUT")"; [ "$(stat -c '%u:%a' -- "$PARENT")" = 0:700 ] || { echo '중단: 부모 폴더는 root 소유 0700이어야 합니다' >&2; exit 2; }
mkdir -m 0700 -- "$OUT"
"$PYTHON_BIN" -B - "${REPO:?}/tools" "$OUT" <<'PY'
import sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], str(Path(sys.argv[1]).parent / "deploy/lan")]
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from node_issuance_authority import append
from inv.single_receipt import fingerprint, read_key
out = Path(sys.argv[2])
key = Ed25519PrivateKey.generate()
append(out / "product.pem", key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
saved = read_key(out / "product.pem")
pin = fingerprint(saved)
append(out / "product.pub", saved.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
append(out / "product.spki-sha256", (pin + "\n").encode("ascii"))
print("PRODUCT_KEY_READY", pin)
PY
stat -c '%u:%a %s %n' -- "$OUT"/*
)
