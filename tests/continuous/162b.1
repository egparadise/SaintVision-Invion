( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
RESTORE='<result.json과 witness.json만 있는 root 전용 폴더의 절대 경로>'
RESULT_SHA='<PC4 화면에서 적은 result.json 해시>'
WITNESS_SHA='<PC4 화면에서 적은 witness.json 해시>'
files "$RESTORE/result.json" "$RESTORE/witness.json"; [ "$(stat -c '%u:%a' -- "$RESTORE")" = 0:700 ] || { echo '중단: 폴더는 root 소유 0700이어야 합니다' >&2; exit 2; }
[ "$(ls -A -- "$RESTORE" | LC_ALL=C sort | tr '\n' ' ')" = 'result.json witness.json ' ] || { echo '중단: 두 파일만 있어야 합니다' >&2; exit 2; }
for f in result.json witness.json; do [ "$(stat -c '%u:%a' -- "$RESTORE/$f")" = 0:600 ] || { echo "중단: $f는 root 소유 0600이어야 합니다" >&2; exit 2; }; done
printf '%s  %s\n' "$RESULT_SHA" "$RESTORE/result.json" "$WITNESS_SHA" "$RESTORE/witness.json" | sha256sum -c -
echo "RESTORE_FILES_READY $RESTORE"
)
