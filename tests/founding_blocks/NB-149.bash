( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
APPROVAL='<창설 원문 파일의 절대 경로>'
STATE='<admin.dsn이 있는 보호된 상태 폴더의 절대 경로>'
OUT='<새로 만들 보호 폴더의 절대 경로>'
files "$APPROVAL" "$STATE/signer.pub"; filled "$OUT"; [[ $OUT = /* && ! -e $OUT && ! -L $OUT ]] || { echo '중단: OUT은 아직 없는 절대 경로여야 합니다' >&2; exit 2; }
mkdir -m 0700 -- "$OUT"
"$PYTHON_BIN" -B - "${REPO:?}/tools" "$APPROVAL" "$STATE" "$OUT" <<'PY'
import sys
from pathlib import Path
from urllib.parse import urlsplit
sys.path.insert(0, sys.argv[1])
from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from node_founding_approval import canonical, parse, SLOTS
from node_issuance_authority import append
from node_transition_approval import TRUST, digest, require, secure
approval, state, out = map(Path, sys.argv[2:])
doc = parse(secure(approval).read_bytes())
material = TRUST / "founding" / doc["operation"] / "material"
kept, original = material.parent / "founding.json", secure(approval).read_bytes()
if kept.exists() or kept.is_symlink():
    require(secure(kept).read_bytes() == original, "another founding original is kept")
else:
    append(kept, original)
signer = secure(state / "signer.pub").read_bytes()
require(digest(Ed25519PublicKey.from_public_bytes(signer).public_bytes(
    ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)) == doc["signerSpki"], "signer differs")
ca = secure(material / "ca.pem").read_bytes()
require(digest(ca) == doc["caDigest"], "chain differs")
for slot in sorted(SLOTS):
    row = doc["members"][slot]
    cert = secure(material / slot / "node-cert.pem").read_bytes()
    policy = secure(material / slot / "peer-policy.json").read_bytes()
    leaf = x509.load_pem_x509_certificates(cert)[0]
    require(digest(leaf.public_bytes(ser.Encoding.DER)) == row["leaf"] and digest(policy) == row["policy"], "material differs")
    url = urlsplit(row["endpoint"])
    home = out / slot
    home.mkdir(mode=0o700)
    if slot == "node5":  # the PC5 import command fixes these six names; the key never leaves PC5
        for name, raw in (("node-cert.pem", cert), ("ca.pem", ca), ("peer-policy.json", policy), ("signer.pub", signer), ("founding.json", approval.read_bytes())):
            append(home / name, raw)
        continue
    data = {"node-cert.pem": cert, "client-ca.pem": ca, "peer-policy.json": policy, "launch-signer.pub": signer}
    data["node.json"] = canonical(dict(operation=doc["operation"], tenant=doc["tenant"], epoch=doc["epoch"], slot=slot,
        node=row["id"], ip=url.hostname, port=url.port, expires=doc["expires"], executable=row["executable"],
        files={name: digest(raw) for name, raw in sorted(data.items())}))
    for name, raw in data.items():
        append(home / name, raw)
PY
for s in node1 node2 node3 node4 node5; do tar -C "$OUT" --owner=0 --group=0 --mtime='@0' --sort=name -cf "$OUT/$s.tar" "$s"; done
(cd "$OUT" && sha256sum -- node?.tar); echo NODE_BUNDLES_READY
)
