( start || exit
PRIVATE='<이 서버의 비공개 작업 폴더>'; APPROVED_SHA='<최종 승인 SHA 40자>'; ready PRIVATE APPROVED_SHA
MODE='<no-ledger 또는 migration-only>'; case "$MODE" in no-ledger|migration-only) ;; *) echo '중단: MODE는 no-ledger 또는 migration-only만 적습니다' >&2; exit 2;; esac
PIN='<백업이 준 transferSha256>' IMAGE='<sha256:으로 시작하는 원본 PG16 이미지 ID>' TOOL_PYTHON='<복원 도구 python>'
OWNER='<이미 있는 원장 운영자 역할. 없으면 비움>'; LEDGER=(); [ -z "$OWNER" ] || LEDGER=(--ledger-owner "$OWNER")
[ "$MODE" = no-ledger ] || filled "$OWNER"
tooldir '<승인 SHA 복원 도구 체크아웃 폴더>'
echo '{{C19_PC3_RESTORE_SHA256}}  tools/pc3_restore.py' | sha256sum -c
out="$(save restore-result.json "$TOOL_PYTHON" tools/pc3_restore.py restore --directory '<옮긴 백업 사본 폴더>' --image "$IMAGE" --manifest-sha256 "$PIN" --expect-renewal "$MODE" "${LEDGER[@]}")"; echo "$out"
restored "$TOOL_PYTHON" "${out#저장: }"
)
