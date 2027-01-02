( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: 이 PC의 root 창에서 붙입니다' >&2; exit 2; }
CODE='<NB-390이 보여 준 8자리 번호>'
[[ $CODE =~ ^[1-9][0-9]{7}$ ]] || { echo '중단: 번호는 여덟 자리입니다' >&2; exit 2; }
[[ ${THIS_NODE:?NB-T4를 먼저 하세요} =~ ^nod_[0-9A-HJKMNP-TV-Z]{26}$ ]]
files "${ROOT:?}/boot-container"
CID="$(cat "$ROOT/boot-container")"; [[ $CID =~ ^[0-9a-f]{64}$ ]]
CONFIG="$(docker inspect --type container --format '{{range .Mounts}}{{if eq .Destination "/config"}}{{.Source}}{{end}}{{end}}' "$CID")"
openssl x509 -in "${CONFIG:?}/node-cert.pem" -noout -ext subjectAltName | grep -qF "/node/$THIS_NODE/" || { echo '중단: 이 작업 폴더의 컨테이너가 적은 노드의 것이 아닙니다' >&2; exit 2; }
sure '이 PC의 노드를 영구히 막음. 되돌릴 수 없음' "$THIS_NODE" '영구 퇴역의 현장 정지' "$PY" -E -s "${LAN:?}/node_host_boot.py" isolate --worker-root "$ROOT"
[ "$(systemctl is-enabled saintvision-node.service 2>/dev/null || true)" = disabled ] && [ "$(systemctl is-active saintvision-node.service || true)" = inactive ] || { echo '중단: 부팅 등록이 아직 켜져 있습니다' >&2; exit 3; }
[ "$(docker inspect --type container --format '{{.State.Running}} {{.HostConfig.RestartPolicy.Name}}' "$CID")" = 'false no' ] || { echo '중단: 노드 컨테이너가 멈추지 않았거나 다시 시작하게 되어 있습니다' >&2; exit 3; }
work="$(docker ps --quiet --filter label=ai.saintvision.node)"
[ -z "$work" ] || { echo '중단: 업무 컨테이너가 아직 돕니다. 지우지 말고 알립니다' >&2; exit 3; }
echo "ONSITE_STOPPED $THIS_NODE $(printf 'onsite-stopped %s %s' "$THIS_NODE" "$CODE" | sha256sum | cut -c1-16)"
)
