( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
NODE='<이번 노드 ID>' OPERATION='<창설 작업 번호 UUID>' BATCH='<따로 적어 둔 batch.json의 SHA-256 64자>'
LAYOUT='<NB-176이 만든 이 노드의 폴더>' BACKUPS='<첫 갱신 전 백업 폴더>'
IDENTITY='<PC4의 age 복구 신원 절대 경로>' OUT="/etc/saintvision/s14-files/$BATCH/permits"
ISOLATED='<이번 갱신에서 이탈한 노드가 있으면 그 격리 영수증 번호. 없으면 none>'
CP_HOST='<PC3의 주소>' CP_PORT='<PC3의 SSH 포트>' CP_USER='<NB-175c의 ACCOUNT>'
PY='<승인된 Python의 절대 경로>'
TOOL=/opt/saintvision/normal/deploy/lan/node_first_release_cli.py; X=/etc/saintvision/first-release-exchange; T=/etc/saintvision/node-transition-approval
filled "$CP_HOST" "$CP_PORT" "$CP_USER" "$OUT"
[[ $NODE =~ ^nod_[0-9A-HJKMNP-TV-Z]{26}$ && $OPERATION =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ && $BATCH =~ ^[0-9a-f]{64}$ && $PY = /* && -x $PY && $OUT = /* ]] || { echo '중단: 번호나 경로를 고치세요' >&2; exit 2; }
GONE=(); case "$ISOLATED" in none) ;; *[!A-Za-z0-9_.:-]*|"") echo '중단: ISOLATED를 고치세요' >&2; exit 2;; *) GONE=(--isolated-receipt "$ISOLATED");; esac
files "$TOOL" "$LAYOUT/layout.json" "$LAYOUT/layout.sig" "$BACKUPS/backup.json" "$BACKUPS/backup.sig" "$IDENTITY" "$T/release-cp.identity" "$T/release-cp.known_hosts"
for d in /etc/saintvision/s14-files "${OUT%/permits}" "$OUT"; do [ -d "$d" ] || install -d -o root -g root -m 0700 -- "$d"; done
[ -d "$X" ] || install -d -o root -g root -m 0700 -- "$X"; [ "$(stat -c '%u:%a' -- "$X")" = 0:700 ] || { echo "중단: $X는 root 소유 0700이어야 합니다" >&2; exit 2; }
run "$PY" -B "$TOOL" issue --cp-host "$CP_HOST" --cp-port "$CP_PORT" --cp-user "$CP_USER" --operation "$OPERATION" --node "$NODE" --batch-digest "$BATCH" --layout "$LAYOUT/layout.json" --layout-signature "$LAYOUT/layout.sig" --inventory "$BACKUPS/backup.json" --inventory-signature "$BACKUPS/backup.sig" --backup-directory "$BACKUPS" --age-identity "$IDENTITY" --output-root "$OUT" --sign-exchange "$X" "${GONE[@]}" --confirm finalize-fixed-v4
)
