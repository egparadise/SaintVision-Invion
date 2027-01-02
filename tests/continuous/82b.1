( start || exit
NAME='<NB-82a의 NAME>' BACKUP='<NB-82a의 BACKUP>' SHA256='<NB-82a의 SHA256>'
TENANT='<조직 UUID>' ACTOR='<담당자 사용자 번호 usr_>' KEEP='<PC3 보관 폴더>' MAP='<승인된 위치 지도 파일>'
FAR_HOST='<계정@복원 PC>' FAR='<복원 PC의 보관 폴더>' SEEN='<PC3의 빈 연결 폴더>'
filled "$TENANT" "$ACTOR" "$BACKUP" "$FAR_HOST"; files "$MAP" "$KEEP/$NAME"; ready PYTHON_BIN REPO SEEN; : "${PYTHON_BIN:?}" "${REPO:?}" "${SEEN:?}"
[[ $SHA256 =~ ^[0-9a-f]{64}$ && $NAME =~ ^[A-Za-z0-9][A-Za-z0-9._-]*\.tar\.age$ && $FAR =~ ^/[A-Za-z0-9._/-]+$ ]] || { echo '중단: 이름, SHA256이나 복원 PC 폴더의 형식이 다릅니다' >&2; exit 2; }
! findmnt -M "$SEEN" >/dev/null && [ -z "$(ls -A -- "$SEEN")" ] || { echo "중단: 연결 폴더가 비어 있지 않습니다: $SEEN" >&2; exit 2; }
echo "$SHA256  $KEEP/$NAME" | sha256sum -c
ssh -o BatchMode=yes "$FAR_HOST" "set -eu; umask 077; cd '$FAR'; if [ ! -e '$NAME' ]; then cat >'$NAME.partial'; sync '$NAME.partial'; echo '$SHA256  $NAME.partial' | sha256sum -c --quiet; mv -n '$NAME.partial' '$NAME'; sync .; fi; echo '$SHA256  $NAME' | sha256sum -c" <"$KEEP/$NAME"
askdsn
clean() { rc=$?; trap "" INT TERM HUP; set +e
  for _ in 1 2 3 4 5; do findmnt -M "$SEEN" >/dev/null || break; fusermount3 -u -- "$SEEN" || sleep 1; done
  if findmnt -M "$SEEN" >/dev/null; then [ $rc != 0 ] || rc=3; echo "주의: 연결을 풀지 못했습니다: $SEEN" >&2; fi; echo "종료 코드 $rc"; exit $rc; }
trap clean EXIT; trap 'exit 130' INT TERM HUP
sshfs -o ro,nosuid,nodev,BatchMode=yes "$FAR_HOST:$FAR" "$SEEN"
offsite() { INV_OFFSITE_RECORD_DSN="$INV_PROVISION_DSN" PYTHONDONTWRITEBYTECODE=1 "$PYTHON_BIN" "$REPO/tools/record_off_site_backup.py" --tenant "$TENANT" --actor "$ACTOR" --failure-domains "$MAP" --json "$@"; }
out="$(offsite record --source-backup-id "$BACKUP" --location-ref "restore-host/base/$NAME")" || { echo "$out"; exit 2; }; echo "$out"
COPY="$("$PYTHON_BIN" -I -c 'import json, sys; print(json.loads(sys.argv[1])["backupId"])' "$out")"
out="$(offsite verify --backup-id "$COPY")" || { echo "$out"; exit 2; }; echo "$out"
echo "OFFSITE_OK 원본 $BACKUP 장비 밖 사본 $COPY"
)
