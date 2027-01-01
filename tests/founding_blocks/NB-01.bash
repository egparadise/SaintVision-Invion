( start || exit
ENV_FILE='<이전 판 환경 파일. S0의 NB-184가 만든 보완본이 있으면 그 파일의 절대 경로>'
RECEIPT='<3-2번에서 정한 유효한 영수증>'
MANIFEST='<이전 4서비스 manifest>'
RECREATE='<none, postgres, minio, postgres minio 중 하나>'
case "$RECREATE" in none|postgres|minio|'postgres minio') ;; *) echo '중단: RECREATE 값이 허용한 네 가지가 아닙니다' >&2; exit 2;; esac
files "$ENV_FILE" "$RECEIPT" "$MANIFEST"; cd "${REPO:?}"
readenv "$ENV_FILE" RECEIPT MANIFEST RECREATE
PATH="${PYTHON_BIN%/*}:$PATH"; [ "$(command -v python)" = "$PYTHON_BIN" ] || { echo '중단: python이 PYTHON_BIN과 다릅니다' >&2; exit 2; }
unset INV_WORKSPACE_BACKUP_DIR INV_RECREATE_DATA; export INV_UPLOAD_TLS=0
export INV_RELEASE_EXECUTE=1 INV_RELEASE_SOURCE_SHA="${APPROVED_SHA:?}" INV_RELEASE_APPROVED_SHA="${APPROVED_SHA:?}"
export INV_RELEASE_BACKUP_RECEIPT="$RECEIPT" INV_RELEASE_ROLLBACK_MANIFEST="$MANIFEST" INV_RELEASE_LEGACY_FOUR=1
pf_out="$(bash deploy/release/pc3-services.sh preflight 2>&1)" || { printf '%s\n' "$pf_out" >&2; exit 2; }
printf '%s\n' "$pf_out"
if [ "$RECREATE" = none ]; then want='Data recreation not required.'; else want="INV_RECREATE_DATA='$RECREATE'"; export INV_RECREATE_DATA="$RECREATE"; fi
grep -Fq "$want" <<<"$pf_out" || { echo 'preflight 재생성 목록 불일치. rollback 중단' >&2; exit 2; }
bash deploy/release/pc3-services.sh rollback
unset INV_RELEASE_LEGACY_FOUR INV_RELEASE_ROLLBACK_MANIFEST INV_RECREATE_DATA
bash deploy/release/pc3-services.sh ps
echo '01b-1 되돌리기 4번 복귀 완료'
)
