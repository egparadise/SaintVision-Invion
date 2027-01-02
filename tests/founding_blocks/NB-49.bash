( start || exit
WITHDRAW_NODE='<퇴역할 노드 ID>'
echo "퇴역 문서를 만들 노드: $WITHDRAW_NODE"
run "$PYTHON_BIN" "${NORMAL:?}/tools/node_withdrawal_command.py" prepare --state "${STATE:?}" --commits '<COMMITS 폴더>' --roster '<명단 JSON>' --node "$WITHDRAW_NODE" --requester '<요청자 UUID>' --isolated-at '<격리 UTC 시각>' --first-probe '<첫 접속 확인 JSON>' --second-probe '<두 번째 접속 확인 JSON>' --onsite-evidence '<현장 정지 증거 JSON>' --output '<새 퇴역 문서 경로>'
)
