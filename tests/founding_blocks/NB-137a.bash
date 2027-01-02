( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
OWNER='<승인된 운영자 역할>' EPOCH='<복구 세대 UUID>' OPERATION='<본 발급 계획과 창설 원문의 작업 번호>' BACKUP='<begin 직전 백업 폴더>' PIN='<transferSha256>'
ROLLBACK='<begin_rollback.py의 절대 경로>' TOOL_PYTHON='<복원 도구 python>'
filled "$OWNER" "$EPOCH" "$OPERATION" "$BACKUP" "$PIN" "$TOOL_PYTHON" || exit 3
[[ "$TOOL_PYTHON" == /* && -f "$TOOL_PYTHON" && -x "$TOOL_PYTHON" ]] || { echo '중단: 복원 도구 python의 실행 가능한 절대 경로를 확인하세요' >&2; exit 3; }
files "$ROLLBACK" /root/sv-backup-db/service.conf /root/sv-backup-db/pass; tooldir '<승인 SHA 복원 도구 체크아웃 폴더>' "${REPO:?}"
echo '{{C19_PC3_RESTORE_SHA256}}  tools/pc3_restore.py' | sha256sum -c
echo "13bfa13505dd439e32098d899cb092b56ec71bfde360a5697eefb315fe5f3ccb  $ROLLBACK" | sha256sum -c
unset "${!PG@}"
names="$(docker ps --format '{{.Names}}')" || { echo '중단: 켜진 컨테이너를 조회하지 못했습니다' >&2; exit 2; }
! grep -Exq 'saintvision-(control-plane|worker|observer)|control-plane-approval-only' <<<"$names" || { echo '중단: 켜진 서버가 있습니다' >&2; exit 2; }
need="$(env PGSERVICEFILE=/root/sv-backup-db/service.conf PGPASSFILE=/root/sv-backup-db/pass PGSERVICE=sv_backup psql -w -X -qAt -v ON_ERROR_STOP=1 -c "SELECT pg_database_size('saintvision')*2+536870912")"
free="$(df -PB1 "$(docker info -f '{{.DockerRootDir}}')" | awk 'NR==2{print $4}')"
[[ $need =~ ^[0-9]+$ && $free =~ ^[0-9]+$ ]] || { echo '중단: 필요한 공간을 읽지 못했습니다' >&2; exit 2; }
[ "$free" -ge "$need" ] || { echo "중단: 디스크가 모자랍니다. 필요 $need, 남음 $free" >&2; exit 2; }
save begin-restore-check.json "$TOOL_PYTHON" -I -B "$ROLLBACK" check --directory "$BACKUP" --manifest-sha256 "$PIN" --ledger-owner "$OWNER" --epoch "$EPOCH" --operation "$OPERATION"
echo RESTORE_CHECK_OK
)
