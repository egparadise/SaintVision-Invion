( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
SLOT='<node1, node2, node3, node4 중 이 PC의 자리>'
TAR='<옮겨 온 묶음 파일의 절대 경로>'
TAR_SHA='<PC3 화면에서 적은 이 묶음의 해시>'
KEY='<이 PC에서 만든 node-key.pem의 절대 경로>'
ARGV='<이 PC의 public 폴더에 있는 자리.argv.json의 절대 경로>'
IMAGE='<승인된 노드 이미지의 sha256: ID>'
PROFILE='<서버 설정과 같은 실행 프로필 이름>'
WORK_IMAGE='<승인된 작업 이미지의 sha256: ID>'
WORK_EXECUTABLE='<작업 이미지 안의 실행 파일 절대 경로>'
LIMITS='<이 노드용으로 승인된 limits.json의 절대 경로>'
LIMITS_SHA='<따로 적어 둔 limits.json의 SHA-256 64자>'
TOOLS='<root 소유의 후보 tools 폴더>'
PY='<승인된 Python의 절대 경로>'
[[ $SLOT =~ ^node[1-4]$ ]] || { echo '중단: 이 블록은 node1~node4에만 씁니다' >&2; exit 2; }
files "$TAR" "$KEY" "$ARGV" "$LIMITS" "$TOOLS/node_host_container.py"; [[ $PY = /* && -x $PY ]] || { echo '중단: PY를 고치세요' >&2; exit 2; }
[[ $PROFILE =~ ^[A-Za-z0-9][A-Za-z0-9_.:-]*$ && $WORK_EXECUTABLE =~ ^/[A-Za-z0-9/._-]+$ && $WORK_IMAGE = sha256:* && $IMAGE = sha256:* ]] || { echo '중단: 프로필, 작업 이미지, 실행 파일을 고치세요' >&2; exit 2; }
for v in "$TAR_SHA" "$LIMITS_SHA" "${IMAGE#sha256:}" "${WORK_IMAGE#sha256:}"; do [[ $v =~ ^[0-9a-f]{64}$ ]] || { echo '중단: 해시는 소문자 16진수 64자입니다' >&2; exit 2; }; done
for i in "$IMAGE" "$WORK_IMAGE"; do [ "$(docker image inspect --format '{{.Id}}' "$i")" = "$i" ] || { echo "중단: 이미지가 이 PC에 없습니다: $i" >&2; exit 2; }; done
[ "$(sha256sum <"$TAR")" = "$TAR_SHA  -" ] || { echo '중단: 묶음의 해시가 적은 값과 다릅니다' >&2; exit 2; }
[ "$(sha256sum <"$LIMITS")" = "$LIMITS_SHA  -" ] || { echo '중단: 한도 파일의 해시가 적은 값과 다릅니다' >&2; exit 2; }
WANT="$(printf '%s\n' "$SLOT/" "$SLOT/client-ca.pem" "$SLOT/founding.json" "$SLOT/launch-signer.pub" "$SLOT/node-cert.pem" "$SLOT/node.json" "$SLOT/peer-policy.json")"
[ "$(tar -tf "$TAR" | LC_ALL=C sort)" = "$WANT" ] || { echo '중단: 묶음 안의 파일 목록이 다릅니다' >&2; exit 2; }
TOP=/srv/saintvision-node; BASE="$TOP/$SLOT"
[ "$(stat -c '%u' /srv)" = 0 ] && [ ! -L /srv ] && [ ! -L "$TOP" ] && [ ! -e "$BASE" ] && [ ! -L "$BASE" ] || { echo "중단: $BASE가 이미 있습니다. 지우지 말고 확인하세요" >&2; exit 2; }
[ -d "$TOP" ] || install -d -o root -g root -m 0755 -- "$TOP"; [ "$(stat -c '%u:%a' "$TOP")" = 0:755 ] || { echo "중단: $TOP은 root 소유 0755여야 합니다" >&2; exit 2; }
SOCK=/var/run/docker.sock; [ -S "$SOCK" ] && [ ! -L "$SOCK" ] && [ "$(stat -c %g "$SOCK")" -gt 0 ] || { echo '중단: Docker 소켓의 종류나 그룹이 다릅니다' >&2; exit 2; }
NEW="$(mktemp -d "$TOP/.new.XXXXXX")"; tar -C "$NEW" --no-same-owner --no-same-permissions -xf "$TAR"; SRC="$NEW/$SLOT"
VALUES="$("$PY" -I - "$SRC" "$SLOT" "$ARGV" "$NEW/create.json" "$IMAGE" "$PROFILE" "$WORK_IMAGE" "$WORK_EXECUTABLE" <<'PY'
import hashlib, ipaddress, json, pathlib, re, sys
src, slot, argv, plan = pathlib.Path(sys.argv[1]), sys.argv[2], json.load(open(sys.argv[3])), sys.argv[4]
image, profile, work, executable = sys.argv[5:]
doc = json.loads((src / "node.json").read_bytes())
path = ["--client-ca", "/config/client-ca.pem", "--tls-cert", "/config/node-cert.pem", "--tls-key", "/config/node-key.pem", "--peer-policy", "/state/peer-policy.json"]
if argv != path: raise SystemExit("중단: S3에서 적은 경로 인자와 이 블록의 경로 인자가 다릅니다")
uid = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
if doc["slot"] != slot or not re.fullmatch(uid, doc["tenant"]) or not re.fullmatch(uid, doc["epoch"]) or not re.fullmatch(r"nod_[0-9A-HJKMNP-TV-Z]{26}", doc["node"]): raise SystemExit("중단: 묶음의 자리나 번호가 다릅니다")
if str(ipaddress.IPv4Address(doc["ip"])) != doc["ip"] or type(doc["port"]) is not int or not 1 <= doc["port"] <= 65535: raise SystemExit("중단: 주소나 포트가 다릅니다")
for name, want in doc["files"].items():
    if hashlib.sha256((src / name).read_bytes()).hexdigest() != want: raise SystemExit("중단: 묶음 안의 파일이 다릅니다: " + name)
command = ["--serve", "--tenant", doc["tenant"], "--node", doc["node"], "--epoch", doc["epoch"], "--state", "/state/journal", *path[6:], *path[2:6], *path[:2],
           "--public-key", "/config/launch-signer.pub", "--profile", profile, "--image", work, "--executable", executable,
           "--socket", "/var/run/docker.sock", "--listen", "0.0.0.0:8443", "--limits", "/config/limits.json"]
with open(plan, "x") as out: json.dump(dict(slot=slot, address=doc["ip"], port=doc["port"], image=image, command=command), out)
print(doc["node"], doc["ip"], doc["port"], doc["executable"])
PY
)"
read -r NODE IP PORT EXECUTABLE <<<"$VALUES"
[ "$(openssl pkey -in "$KEY" -pubout)" = "$(openssl x509 -in "$SRC/node-cert.pem" -pubkey -noout)" ] || { echo '중단: 이 PC의 키와 인증서가 짝이 아닙니다' >&2; exit 2; }
ADDRESSES="$(ip -4 -o addr show)"; grep -Fq " $IP/" <<<"$ADDRESSES" || { echo "중단: 이 PC에 $IP 주소가 없습니다" >&2; exit 2; }
LISTENING="$(ss -Hltn "sport = :$PORT")"; [ -z "$LISTENING" ] || { echo "중단: 포트 $PORT를 쓰는 프로그램이 있습니다. 옛 노드부터 확인하세요" >&2; exit 2; }
O="$NEW/out"; install -d -o root -g root -m 0755 -- "$O"; install -d -o root -g root -m 0700 -- "$O/worker" "$O/record"
install -d -o root -g 1000 -m 0750 -- "$O/config"; install -d -o 1000 -g 1000 -m 0700 -- "$O/config/state" "$O/config/state/journal"
install -o root -g root -m 0444 -- "$SRC/node-cert.pem" "$SRC/client-ca.pem" "$SRC/launch-signer.pub" "$O/config/"; install -o root -g root -m 0444 -- "$LIMITS" "$O/config/limits.json"
install -o root -g root -m 0444 -- "$SRC/peer-policy.json" "$O/config/state/"; install -o 1000 -g 1000 -m 0400 -- "$KEY" "$O/config/node-key.pem"
install -o root -g root -m 0600 -- "$SRC/node.json" "$NEW/create.json" "$O/record/"; install -o root -g root -m 0600 -- "$ARGV" "$O/record/founding-argv.json"
ID="$(stat -c %d:%i -- "$O")"; sync -f -- "$O"; mv -T -n -- "$O" "$BASE"; sync -- "$TOP"; [ ! -e "$O" ] && [ "$(stat -c %d:%i -- "$BASE")" = "$ID" ] || { echo '중단: 설정을 제자리에 놓지 못했습니다' >&2; exit 1; }
CID="$("$PY" -B "$TOOLS/node_host_container.py" --founding-first --plan "$BASE/record/create.json")"
[[ $CID =~ ^[0-9a-f]{64}$ ]] || { echo '중단: 컨테이너 번호를 받지 못했습니다' >&2; exit 1; }
docker cp "$CID:/inv-node" "$NEW/inv-node" >/dev/null; [ "$(sha256sum <"$NEW/inv-node")" = "$EXECUTABLE  -" ] || { echo '중단: 실행 파일이 창설 원문과 다릅니다. 켜지 마세요' >&2; exit 1; }
printf '%s\n' "$CID" >"$NEW/container"; sync -- "$NEW/container"; mv -T -n -- "$NEW/container" "$BASE/record/container"; [ ! -e "$NEW/container" ] && [ "$(cat -- "$BASE/record/container")" = "$CID" ] || { echo '중단: 컨테이너 번호를 적지 못했습니다. 켜지 마세요' >&2; exit 1; }; sync -- "$BASE/record"; rm -r -- "$NEW"; echo "NODE_CREATED $SLOT $NODE $CID"
)
