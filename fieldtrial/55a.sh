( start || exit
MODE='<no-ledger 또는 migration-only>'; case "$MODE" in no-ledger|migration-only) ;; *) echo '중단: MODE는 no-ledger 또는 migration-only만 적습니다' >&2; exit 2;; esac
SERVICE='<원본 DB의 PGSERVICE>' SERVICE_FILE='<서비스 파일>' PASS_FILE='<암호 파일>'
OWNER='<이미 있는 원장 운영자 역할. 없으면 비움>'; LEDGER=(); [ -z "$OWNER" ] || LEDGER=(--ledger-owner "$OWNER")
[ "$MODE" = no-ledger ] || filled "$OWNER"
filled "$SERVICE"; files "$SERVICE_FILE" "$PASS_FILE"; tooldir '<승인 SHA 복원 도구 체크아웃 폴더>' "${REPO:?}"
echo '{{C19_PC3_RESTORE_SHA256}}  tools/pc3_restore.py' | sha256sum -c
unset "${!PG@}"; echo "백업할 서비스: $SERVICE, 상태: $MODE"
PGSERVICE="$SERVICE" PGSERVICEFILE="$SERVICE_FILE" PGPASSFILE="$PASS_FILE" run '<복원 도구 python>' tools/pc3_restore.py backup --directory '<아직 없는 새 백업 폴더>' --revision 0091_single_operator_approval --expect-renewal "$MODE" "${LEDGER[@]}"
)
