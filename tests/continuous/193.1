( start || exit; umask 077
STEP='<copy, finish, verify 또는 recover>' STAGE='<S4-new, S4-api, S4 또는 S12>'
ENV_FILE='<현재 PC3 환경 파일 절대 경로>' NB193='<release_receipt.py 절대 경로>'
SERVICE='<NB-191 서비스명>' RECIPIENT='<PC4 공개 수신자>'
API_CARD='' API_CARD_SHA='' API_ENV_SHA='' API_CONTAINER='' RECEIPT_SHA=''
D='<이번 폴더 또는 none>' SET='<이번 SET 해시 또는 none>' REMOTE='<PC4에서 확인한 암호문 해시 또는 none>'
test "$(id -u)" = 0; cd "${REPO:?}"; test "$(git rev-parse HEAD)" = "$APPROVED_SHA"
files "$ENV_FILE" "$NB193"; filled "$STEP" "$STAGE" "$SERVICE" "$RECIPIENT" "$D" "$SET" "$REMOTE"
for f in "$ENV_FILE" "$NB193"; do test "$(stat -c %u:%a "$f")" = 0:600; done
printf '%s  %s\n' 6462141b4c6362ff32ea45c9ab17884340b03786404dba26fb60fcbcc755736e "$NB193" | sha256sum -c -
if [ "$STAGE" = S4-api ] && [ "$STEP" != recover ]; then
  filled "$API_CARD" "$API_CARD_SHA" "$API_ENV_SHA" "$API_CONTAINER"
  [[ $API_CARD_SHA =~ ^[0-9a-f]{64}$ && $API_CONTAINER =~ ^[0-9a-f]{64}$ ]]
  files "$API_CARD" "${NB193%/*}/NB-T0.bash" "${NB193%/*}/NB-158.bash"
  [[ $API_ENV_SHA =~ ^[0-9a-f]{64}$ && $(sha256sum <"$ENV_FILE") = "$API_ENV_SHA  -" ]]
  export API_CARD API_CARD_SHA API_ENV_SHA API_CONTAINER API_ENV="$ENV_FILE"
fi
readenv "$ENV_FILE" RECEIPT_SHA API_CARD API_CARD_SHA API_ENV_SHA API_CONTAINER API_ENV STEP STAGE NB193 SERVICE RECIPIENT D SET REMOTE PRIVATE PYTHON_BIN
export NB_MC=docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629
unset "${!PG@}"
export PGSERVICEFILE=/root/sv-backup-db/service.conf PGPASSFILE=/root/sv-backup-db/pass
case "$STEP" in
  copy) out="$(mktemp -d "${PRIVATE:?}/release.XXXXXXXX")"; echo "D $out"; "$PYTHON_BIN" -I "$NB193" copy "$out" "$STAGE" "$SERVICE" "$RECIPIENT";;
  finish) "$PYTHON_BIN" -I "$NB193" finish "$D" "$STAGE" "$SET" "$REMOTE";;
  verify) [[ $STAGE = S4-api && $RECEIPT_SHA =~ ^[0-9a-f]{64}$ ]]; "$PYTHON_BIN" -I "$NB193" verify "$D" "$RECEIPT_SHA";;
  recover) "$PYTHON_BIN" -I "$NB193" recover "$D";;
  *) exit 2;;
esac
)
