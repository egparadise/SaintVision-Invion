( start || exit
EVERY='<기준 백업을 며칠마다 만드는지. 예: 7>'
[[ $EVERY =~ ^[1-9][0-9]?$ ]] || { echo '중단: 며칠마다인지 숫자로 적으세요' >&2; exit 2; }
ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }
rc=0; tool check || rc=$?
size=0; tool capacity --backup-every-days "$EVERY" || size=$?
[ $rc = 0 ] && echo CHECK_OK || echo 'CHECK_NOT_READY: problems에 적힌 것을 먼저 고칩니다' >&2
[ $size = 0 ] && echo CAPACITY_OK || echo 'CAPACITY_NOT_CONFIRMED: 디스크가 모자라거나 아직 재지 못했습니다' >&2
exit $rc
)
