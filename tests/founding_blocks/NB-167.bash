( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
STEP='<hold, check, release 가운데 하나>'
ACCESS='<이 PC의 sv-access 폴더의 절대 경로>'
[[ $STEP =~ ^(hold|check|release)$ ]] || { echo '중단: STEP을 고치세요' >&2; exit 2; }
files "$ACCESS/sv-keytime.sh"; TOOL="$(mktemp -d)/sv-keytime.sh"
install -m 0500 -- "$ACCESS/sv-keytime.sh" "$TOOL"
[ "$(sha256sum <"$TOOL")" = '2021408a9b48fe555882fc6e07aaf98d10d970f6359ee1094385a30047af6544  -' ] || { echo '중단: sv-keytime.sh가 승인된 파일과 다릅니다. 실행하지 않았습니다' >&2; exit 2; }
RC=0; bash "$TOOL" "$STEP" || RC=$?
rm -r -- "${TOOL%/*}"; exit "$RC"
)
