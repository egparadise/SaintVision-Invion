( start || exit
ACTION=restore
SERVICE='<원본 DB의 PGSERVICE>' SERVICE_FILE='<서비스 파일>' PASS_FILE='<암호 파일>'
OWNER='<승인된 운영자 역할>' EPOCH='<복구 세대 UUID>' OPERATION='<본 발급 계획과 창설 원문의 작업 번호>' BACKUP='<begin 직전 백업 폴더>' PIN='<transferSha256>'
ROLLBACK='<begin_rollback.py의 절대 경로>' TOOL_PYTHON='<복원 도구 python>'
filled "$SERVICE" "$OWNER" "$EPOCH" "$OPERATION" "$BACKUP" "$PIN"; files "$SERVICE_FILE" "$PASS_FILE" "$ROLLBACK"; tooldir '<승인 SHA 복원 도구 체크아웃 폴더>' "${REPO:?}"
echo '{{C19_PC3_RESTORE_SHA256}}  tools/pc3_restore.py' | sha256sum -c
echo "e887d461c2b0108b9d1cada989fc7777ecde7eff510abb5a4e2c4c1abece556c  $ROLLBACK" | sha256sum -c
names="$(docker ps --format '{{.Names}}')" || { echo '중단: 켜진 컨테이너를 조회하지 못했습니다' >&2; exit 2; }
! grep -Exq 'saintvision-(control-plane|worker|observer)|control-plane-approval-only' <<<"$names" || { echo '중단: 켜진 서버가 있습니다' >&2; exit 2; }
unset "${!PG@}"; export PGSERVICEFILE="$SERVICE_FILE" PGPASSFILE="$PASS_FILE"
need="$(PGSERVICE="$SERVICE" psql -X -qAt -v ON_ERROR_STOP=1 -c "SELECT pg_database_size('saintvision')*2+536870912")"
free="$(df -PB1 "$(docker info -f '{{.DockerRootDir}}')" | awk 'NR==2{print $4}')"
[ "$free" -ge "$need" ] || { echo "중단: 디스크가 모자랍니다. 필요 $need, 남음 $free" >&2; exit 2; }
export PGSERVICE="$SERVICE"
sure 'begin 직전 백업으로 운영 DB를 교체합니다. 지금의 DB는 보관합니다' saintvision '새 노드와 등록 명령을 모두 끄고 새 상태 폴더를 격리했습니다' true
save begin-rollback.json "$TOOL_PYTHON" "$ROLLBACK" "$ACTION" --directory "$BACKUP" --manifest-sha256 "$PIN" --ledger-owner "$OWNER" --epoch "$EPOCH" --operation "$OPERATION"
echo BEGIN_ROLLBACK_OK
)
