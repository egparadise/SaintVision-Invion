( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
TENANT='<조직 UUID>' STATE='<admin.dsn이 있는 보호된 상태 폴더의 절대 경로>' OUT='<새로 만든 빈 보호 폴더의 절대 경로>'
filled "$TENANT" "$STATE" "$OUT"
[ -d "$OUT" ] && [ -z "$(ls -A -- "$OUT")" ] || { echo '중단: OUT은 이미 있는 빈 폴더여야 합니다' >&2; exit 2; }
run "$PYTHON_BIN" "${REPO:?}/tools/node_writer_evidence.py" capture --tenant "$TENANT" --state "$STATE" --out "$OUT"
)
