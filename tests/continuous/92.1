( start || exit
CONTAINER='<운영 PostgreSQL 컨테이너 이름>' RESTART='<01b-1 전이면 no, 지금 DB를 재시작하면 yes>'
[[ $RESTART = no || $RESTART = yes ]] || { echo '중단: RESTART는 no 또는 yes입니다' >&2; exit 2; }
filled "$CONTAINER"; ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }
"$PYTHON_BIN" -I -c 'import json, sys; raise SystemExit(json.load(open("/etc/saintvision/pitr.json"))["container"] != sys.argv[1])' "$CONTAINER" || { echo '중단: 설정 파일의 컨테이너와 다릅니다' >&2; exit 2; }
"$PYTHON_BIN" -I -c 'import json, os; raise SystemExit(os.path.ismount(json.load(open("/etc/saintvision/pitr.json"))["offsite"] or ""))' || { echo '중단: offsite가 연결 지점 자체입니다. 켜지 말고 NB-90b부터 다시 하세요' >&2; exit 2; }
tool check
if [ $RESTART = yes ]; then sure 'WAL 보관을 켜고 운영 DB를 지금 재시작합니다. 접속이 끊기고 이전 백업 영수증을 못 쓰게 됩니다.' "$CONTAINER" '시점 복구 준비' tool enable --restart
else sure 'WAL 보관 설정을 저장합니다. 다음에 DB가 시작될 때 켜집니다.' "$CONTAINER" '시점 복구 준비' tool enable; fi
echo "ENABLE_DONE RESTART=$RESTART"
)
