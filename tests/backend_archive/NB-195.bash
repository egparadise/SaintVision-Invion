( start || exit
[[ $EUID == 0 ]]; umask 077
STEP=''; T=/etc/saintvision/node-transition-approval
P=/etc/saintvision/founding-public
safe_dir() {
  [[ -d $1 && ! -L $1 && $(realpath -e -- "$1") == "$1" && $(stat -c '%u:%a' -- "$1") == 0:700 ]]
}
new_dir() {
  if [[ ! -e $1 && ! -L $1 ]]; then mkdir -m700 -- "$1"; fi
  safe_dir "$1"
}
verify_file() {
  files "$1"
  [[ -f $1 && ! -L $1 && $(realpath -e -- "$1") == "$1" && $(stat -c %h -- "$1") == 1 && $2 =~ ^[a-f0-9]{64}$ ]]
  [[ $(sha256sum <"$1") == "$2  -" ]]
}
copy_new() {
  local tmp
  verify_file "$1" "$2"
  safe_dir "$(dirname -- "$3")"
  if [[ ! -e $3 && ! -L $3 ]]; then
    tmp=$(mktemp /etc/saintvision/.input-XXXXXXXX)
    cat -- "$1" >"$tmp"
    verify_file "$tmp" "$2"
    sync -- "$tmp"
    mv -nT -- "$tmp" "$3"
    [[ ! -e $tmp ]]
    sync -- "$(dirname -- "$3")"
  fi
  verify_file "$3" "$2"
  [[ $(stat -c '%u:%a' -- "$3") == 0:600 ]]
}
case "$STEP" in
server)
  CP_ID=''; CP_SHA=''; CP_IP=''
  [[ $CP_ID =~ ^sha256:[0-9a-f]{64}$ && $CP_SHA =~ ^[0-9a-f]{64}$ && $APPROVED_SHA =~ ^[0-9a-f]{40}$ ]]
  filled "$CP_IP"
  [[ $(docker image inspect --format '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}' "$CP_ID") == "$CP_ID $APPROVED_SHA" ]]
  CP_REVIEW=''
  safe_dir "$T"
  new_dir "$T/executables"
  if [[ ! -e $T/executables/cp && ! -L $T/executables/cp ]]; then
    temp="$(mktemp /etc/saintvision/.cp-XXXXXXXX)"
    docker run --rm --pull=never --read-only --network none --entrypoint /usr/local/bin/python3 "$CP_ID" -IBc 'import sys,shutil; shutil.copyfileobj(open("/proc/self/exe","rb"),sys.stdout.buffer)' > "$temp"
    verify_file "$temp" "$CP_SHA"
    sync -- "$temp"
    mv -nT -- "$temp" "$T/executables/cp"
    [[ ! -e $temp ]]
    sync -- "$T/executables"
  fi
  verify_file "$T/executables/cp" "$CP_SHA"
  [[ $(stat -c '%u:%a' -- "$T/executables/cp") == 0:600 ]]
  D=/etc/saintvision/founding-server
  if [[ -e $D || -L $D ]]; then
    safe_dir "$D"; safe_dir "$D/public"
    for f in "$D"/{control-key.pem,signer-key.pem,signer.pub} "$D"/public/{CP.json,CP.csr,signer.pub}; do
      [[ -f $f && ! -L $f && $(stat -c '%u:%g:%a:%h' -- "$f") == 0:0:600:1 ]]
    done
    [[ $CP_REVIEW =~ ^[a-f0-9]{64}$ ]]
    "$PYTHON_BIN" -IB - "$REPO" "$D" "$CP_REVIEW" "$CP_SHA" "$CP_IP" <<'PY'
import sys, socket
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1])/"tools"))
import founding_prepare as f
from cryptography.hazmat.primitives import serialization as ser
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
d=Path(sys.argv[2])
p=d/"public"
def check(ok):
    if not ok: raise SystemExit(2)
check({a.name for a in d.iterdir()}=={"control-key.pem","signer-key.pem","signer.pub","public"})
check({a.name for a in p.iterdir()}=={"CP.json","CP.csr","signer.pub"})
check(f.bundle(p,"CP")==sys.argv[3])
check(f.read(p/"CP.json")==f.canonical(dict(id="control-plane",ip=sys.argv[5],executable=sys.argv[4])))
with socket.socket() as sock: sock.bind((sys.argv[5],0))
def public(name):
    key=ser.load_pem_private_key(f.read(d/(name+"-key.pem")),password=None)
    check(isinstance(key,Ed25519PrivateKey))
    return key.public_key().public_bytes_raw()
csr=x509.load_pem_x509_csr(f.read(p/"CP.csr"))
check(csr.is_signature_valid and csr.subject==x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,"control-plane")]))
check(csr.public_key().public_bytes_raw()==public("control"))
check(f.read(d/"signer.pub")==f.read(p/"signer.pub")==public("signer"))
print("Review CP",sys.argv[3])
PY
  else
    [[ -z $CP_REVIEW ]]
    "$PYTHON_BIN" -B "$REPO/tools/founding_prepare.py" server --ip "$CP_IP" --executable "$T/executables/cp" --out "$D"
  fi
  ;;
evidence)
  SEARCH=''; SEARCH_SHA=''; RESTORE=''; LEGACY_DIR=''; CA_SHA=''; DEV_SHA=''; SIGN_SHA=''
  NODE_EXE=''; NODE_SHA=''; LOGIN_CA=''; LOGIN_SHA=''
  files "$SEARCH" "$RESTORE/result.json" "$RESTORE/witness.json" "$NODE_EXE" "$LOGIN_CA"
  filled "$LEGACY_DIR"
  safe_dir "$T"; safe_dir "$T/executables"; safe_dir "$P"
  verify_file "$SEARCH" "$SEARCH_SHA"
  [[ $(stat -c %s "$LEGACY_DIR/signer.pub") == 32 ]]
  copy_new "$LEGACY_DIR/ca.pem" "$CA_SHA" "$P/old-chain.pem"
  copy_new "$LEGACY_DIR/devices.pem" "$DEV_SHA" "$P/old-devices.pem"
  copy_new "$LEGACY_DIR/signer.pub" "$SIGN_SHA" "$P/old-signer.pub"
  for slot in node1 node2 node3 node4 node5; do
    [[ $(jq -er .executable "$P/$slot.json") == "$NODE_SHA" ]]
    copy_new "$NODE_EXE" "$NODE_SHA" "$T/executables/$slot"
  done
  copy_new "$LOGIN_CA" "$LOGIN_SHA" "$T/login-ca.pem"
  D=/etc/saintvision/founding-evidence
  stage="$(mktemp -d /etc/saintvision/.evidence-XXXXXXXX)"
  "$PYTHON_BIN" -B "$REPO/tools/founding_prepare.py" evidence --search "$SEARCH" --confirm-not-found "$SEARCH_SHA" --legacy "$LEGACY_DIR" --restore "$RESTORE" --out "$stage/result"
  new_dir "$D"
  names=(backup.json provenance.json restore.json search.json search.md sources.json)
  for path in "$D"/* "$D"/.[!.]* "$D"/..?*; do
    if [[ -e $path || -L $path ]]; then
      name="$(basename -- "$path")"
      case "$name" in backup.json|provenance.json|restore.json|search.json|search.md|sources.json) ;; *) exit 2;; esac
      [[ -f $path && ! -L $path ]]
      cmp -s -- "$path" "$stage/result/$name"
    fi
  done
  for name in "${names[@]}"; do
    hash=$(sha256sum <"$stage/result/$name")
    copy_new "$stage/result/$name" "${hash%% *}" "$D/$name"
  done
  ;;
*) exit 2;;
esac
echo "FOUNDING_INPUT_OK $STEP"
)
