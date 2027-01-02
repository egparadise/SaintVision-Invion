( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
STEP='<look, stop, back 가운데 하나>'
PIN='<look이 낸 OLD_NODE_PIN의 64자. look과 back에서는 none>'
[[ $STEP =~ ^(look|stop|back)$ && $PIN =~ ^(none|[0-9a-f]{64})$ ]] || { echo '중단: STEP이나 PIN을 고치세요' >&2; exit 2; }
W=/var/lib/sv-old-node; R="$W/record"; BAD=(); ROWS=''
power() { # Docker를 조작할 수 있는 컨테이너인가
  local s p; p="$(docker inspect --type container --format '{{.HostConfig.Privileged}}' "$1")" || return 2
  [ "$p" = false ] || return 0
  s="$(docker inspect --type container --format '{{range .Mounts}}{{println .Source}}{{end}}' "$1")" || return 2
  while IFS= read -r p; do [ -n "$p" ] || continue
    case "$(realpath -m -- "$p")" in /|/run|/run/docker.sock|/run/containerd|/run/containerd/*) return 0;; esac; done <<<"$s"
  return 1; }
scan() { local ids id row program running policy name rc
  ROWS=''; BAD=(); ids="$(docker ps -aq --no-trunc)" || return 2
  for id in $ids; do
    row="$(docker inspect --type container --format '{{.Path}}|{{.State.Running}}|{{.HostConfig.RestartPolicy.Name}}:{{.HostConfig.RestartPolicy.MaximumRetryCount}}|{{.Name}}' "$id")" || return 2
    IFS='|' read -r program running policy name <<<"$row"
    if [ "${program##*/}" = inv-node ]; then ROWS+="$id|$running|$policy|$name"$'\n'
    elif [ "$running" = true ]; then rc=0; power "$id" || rc=$?; case "$rc" in 0) BAD+=("Docker를 조작할 수 있는 다른 컨테이너: $name");; 1) ;; *) return 2;; esac; fi
  done; ROWS="$(sort <<<"$ROWS" | sed '/^$/d')"; }
units() { local u text all; all="$(systemctl list-unit-files --type=service,timer --no-legend --plain | awk '$2 ~ /^enabled/ {print $1}')"; [ -n "$all" ] || return 2
  for u in $all; do case "$u" in *@.*) continue;; esac; text="$(systemctl cat -- "$u" 2>/dev/null || true)"
    if grep -Eq 'inv-node|node_host_boot|start-node\.sh' <<<"$text"; then BAD+=("노드를 다시 켜는 서비스: $u"); fi; done; }
scan && units || { echo '중단: 컨테이너나 자동 시작 목록을 읽지 못했습니다. 아무것도 바꾸지 않았습니다' >&2; exit 2; }
NOW="$(sha256sum <<<"$ROWS" | cut -d' ' -f1)"
echo '옛 노드(번호 앞 12자, 켜짐, 재시작 설정, 이름):'; [ -z "$ROWS" ] || sed -E 's/^(.{12})[0-9a-f]*\|/  \1 | /' <<<"$ROWS"
if [ "$STEP" = back ]; then
  files "$R"; for d in /etc/saintvision/founding-node /etc/saintvision/founding-server /var/lib/saintvision-issuance; do
    [ ! -d "$d" ] || [ -z "$(find "$d" -type f -print -quit)" ] || { echo "중단: 이 PC에 새 키가 있습니다($d). 옛 노드를 켜지 않고 알립니다" >&2; exit 3; }; done
  sure '옛 노드를 원래대로 되돌림' "$(hostname)" '창설을 그만둠' true
  while IFS='|' read -r id running policy name; do [ -n "$id" ] || continue
    policy="${policy%:0}"; docker update --restart "${policy:-no}" "$id" >/dev/null; [ "$running" != true ] || docker start "$id" >/dev/null; done <"$R"
  sleep 5; scan; [ "$ROWS" = "$(cat -- "$R")" ] || { echo '중단: 적어 둔 상태와 다릅니다. 기록은 그대로 두었습니다' >&2; exit 3; }
  mv -nT -- "$R" "$R.back-$(date +%s)"; [ ! -e "$R" ] || exit 3; echo "OLD_NODE_RESTORED $(date -u +%FT%TZ)"; exit 0
fi
[ "${#BAD[@]}" = 0 ] || { printf '  %s\n' "${BAD[@]}" >&2; echo '중단: 위의 것을 먼저 알립니다. 아무것도 바꾸지 않았습니다' >&2; exit 3; }
if [ "$STEP" = look ]; then echo "OLD_NODE_PIN $NOW"; exit 0; fi
if [ ! -e "$R" ]; then
  [ "$NOW" = "$PIN" ] || { echo '중단: look 뒤에 달라졌습니다. look부터 다시 합니다' >&2; exit 3; }
  sure '이 PC의 옛 노드를 멈춥니다. 새 노드를 만들거나 되돌릴 때까지 이 PC에서는 작업을 실행할 수 없습니다' "$(hostname)" '서명 키를 다루기 전 정지' true
  install -d -o root -g root -m 0700 -- "$W"; T="$(mktemp "$W/.record.XXXXXX")"; printf '%s\n' "$ROWS" >"$T"; sync -- "$T"; mv -nT -- "$T" "$R"; [ ! -e "$T" ] || exit 2; sync -- "$W"
else echo '앞에서 멈추던 것을 이어 갑니다'; fi
[ "$(cut -d'|' -f1 <<<"$ROWS")" = "$(cut -d'|' -f1 "$R")" ] || { echo '중단: 적어 둔 노드와 지금 노드가 다릅니다' >&2; exit 3; }
while IFS='|' read -r id _; do [ -n "$id" ] || continue; docker update --restart no "$id" >/dev/null; docker stop -t 60 "$id" >/dev/null; done <"$R"
scan; ! grep -Eqv '\|false\|(no)?:0\|' <<<"$ROWS" || [ -z "$ROWS" ] || { echo '중단: 아직 켜져 있거나 스스로 켜질 수 있는 노드가 있습니다' >&2; exit 3; }
! pgrep -x inv-node >/dev/null || { echo '중단: 노드 프로그램이 아직 돌고 있습니다' >&2; exit 3; }
echo "OLD_NODE_STOPPED $(grep -c . "$R" || true) $(date -u +%FT%TZ)"
)
