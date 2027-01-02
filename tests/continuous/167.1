( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
STEP='<hold, check, release 가운데 하나>'
ACCESS='<이 PC의 sv-access 폴더의 절대 경로>'
[[ $STEP =~ ^(hold|check|release)$ ]] || { echo '중단: STEP을 고치세요' >&2; exit 2; }
files "$ACCESS/sv-keytime.sh"; TOOL="$(mktemp -d)/sv-keytime.sh"
install -m 0500 -- "$ACCESS/sv-keytime.sh" "$TOOL"
[ "$(sha256sum <"$TOOL")" = '2021408a9b48fe555882fc6e07aaf98d10d970f6359ee1094385a30047af6544  -' ] || { echo '중단: sv-keytime.sh가 승인된 파일과 다릅니다. 실행하지 않았습니다' >&2; exit 2; }
if [ "$STEP" != release ]; then # Docker를 조작할 수 있는 컨테이너가 켜져 있으면 키를 읽을 수 있다
  on() { echo "NOT CLEAR: Docker나 이 PC를 조작할 수 있는 컨테이너가 켜져 있습니다: $1. 아무것도 멈추지 않았습니다" >&2; exit 3; }
  IDS="$(docker ps -q --no-trunc)" || { echo '중단: 켜진 컨테이너를 읽지 못했습니다' >&2; exit 2; }
  for id in $IDS; do
    row="$(docker inspect --type container --format '{{.Name}}|{{.HostConfig.Privileged}}|{{.HostConfig.PidMode}}{{range .Mounts}}{{println}}{{.Source}}{{end}}' "$id")" || { echo '중단: 컨테이너를 읽지 못했습니다' >&2; exit 2; }
    IFS='|' read -r name power pid <<<"$(head -n1 <<<"$row")"; [ "$power:$pid" = false: ] || on "$name"
    while IFS= read -r src; do [ -n "$src" ] || continue
      case "$(realpath -m -- "$src")" in /|/run|/run/docker.sock|/run/containerd|/run/containerd/*) on "$name";; esac; done <<<"$(tail -n +2 <<<"$row")"
  done
  ! pgrep -x inv-node >/dev/null || on inv-node
fi
RC=0; bash "$TOOL" "$STEP" || RC=$?
rm -r -- "${TOOL%/*}"; exit "$RC"
)
