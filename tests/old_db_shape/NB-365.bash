( trap 'echo "종료 코드 $?"' EXIT
[ "$(id -u)" = 0 ] || { echo '중단: 이 PC 앞의 터미널에서 sudo bash로 연 root 창에 붙입니다' >&2; exit 2; }
PC='<PC1, PC2, PC3, PC4 중 이 PC>'
[[ $PC =~ ^PC[1-4]$ ]] || { echo '중단: PC를 고치세요' >&2; exit 2; }
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin; MISS=0
miss() { echo "  못 읽음: $1"; MISS=$((MISS + 1)); }  # 못 읽은 것과 없는 것을 나눔
has() { command -v "$1" >/dev/null || { echo "  $1 없음"; return 1; }; }
echo "== 1 판"
v="$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2>/dev/null)" && [ -n "$v" ] && echo "  $v" || miss 'Ubuntu의 판'
v="$(python3 -V 2>/dev/null)" && [ -n "$v" ] && echo "  $v" || miss python3
if has python3.12; then echo '  python3.12 있음'; fi
if has docker; then  # 꺼진 Docker에 물으면 켜질 수 있으므로 켜진 것을 본 뒤에만 물음
  if ! systemctl is-active --quiet docker.service 2>/dev/null; then miss 'Compose(Docker 서비스가 켜져 있지 않아 묻지 않음)'
  elif ! v="$(docker info --format '{{range .ClientInfo.Plugins}}{{.Name}} {{end}}' 2>/dev/null)"; then miss Docker
  elif [[ " $v" != *' compose '* ]]; then echo '  Compose 없음'
  else v="$(docker compose version --short 2>/dev/null)" && [ -n "$v" ] && echo "  Compose $v" || miss 'Compose의 판'; fi; fi
echo "== 2 방화벽"
if has ufw; then v="$(ufw status verbose 2>/dev/null)" && [ -n "$v" ] && sed 's/^/  /' <<<"$v" || miss '방화벽'; fi
echo "== 3 SSH 서버의 기본 설정(Match 구역은 보지 않음)"
if has sshd; then v="$(sshd -T 2>/dev/null)" && [ -n "$v" ] && awk '
  $1 ~ /^(allow|deny)(users|groups)$|^(pubkeyauthentication|strictmodes|permituserenvironment|usepam|authorizedkeysfile|trustedusercakeys|chrootdirectory)$/ { print "  " $0 }
  $1 == "subsystem" { print "  subsystem " $2 }
  $1 ~ /^(forcecommand|authorizedkeyscommand)$/ { print "  " $1 ($2 == "none" ? " 없음" : " 있음(내용은 보이지 않음)") }' <<<"$v" || miss 'SSH 설정'; fi
echo "== 4 sudo 설정 검사"
if has visudo; then visudo -c >/dev/null 2>&1 && echo '  정상' || miss 'sudo 설정(검사가 실패함. 설정에 오류가 있거나 읽지 못함)'; fi
echo "== 5 cron 세 곳에 적힌 종료나 재시작(systemd 타이머와 이미 예약된 종료는 보지 않음)"
n=0; for d in /etc/crontab /etc/cron.d /var/spool/cron/crontabs; do [ -e "$d" ] || continue
  v="$(grep -rlE '^[^#]*(/|[[:space:]])(reboot|shutdown|poweroff|halt)([[:space:]]|$)' "$d" 2>/dev/null)"; case $? in 0) sed 's/^/  있음: /' <<<"$v"; n=1;; 1) ;; *) miss "$d"; n=1;; esac; done
[ $n = 1 ] || echo '  이 세 곳에는 그런 낱말이 없음'
echo "== 6 재시작 대기와 디스크"
[ -e /run/reboot-required ] && echo '  재시작을 기다리는 중' || echo '  재시작 대기 없음'
v="$(df -h / 2>/dev/null)" && [ -n "$v" ] && tail -n 1 <<<"$v" | sed 's/^/  /' || miss '빈 공간'
v="$(lsblk -e 7 -o NAME,TYPE,SIZE,FSTYPE,LABEL,MOUNTPOINTS 2>/dev/null)" && [ -n "$v" ] && sed 's/^/  /' <<<"$v" || miss '디스크'
echo "== 7 계정마다 .ssh/authorized_keys의 주석이 아닌 줄 수와 그 가운데 from=이 있는 줄 수(어림. 다른 자리의 열쇠는 보지 않음)"
if P="$(getent passwd 2>/dev/null)" && [ -n "$P" ]; then
  n=0; while IFS=: read -r who _ uid _ _ home _; do [ "$uid" = 0 ] || [[ $uid -ge 1000 && $uid -lt 60000 ]] || continue
    d="$home/.ssh"; [ -e "$d" ] || [ -L "$d" ] || continue
    [ -d "$d" ] && [ ! -L "$d" ] || { n=1; miss "$who의 열쇠 폴더"; continue; }
    f="$d/authorized_keys"; [ -e "$f" ] || [ -L "$f" ] || continue; n=1
    [ -f "$f" ] && [ ! -L "$f" ] && v="$(cat -- "$f" 2>/dev/null)" || { miss "$who의 열쇠"; continue; }
    echo "  $who $(grep -cE '^[[:space:]]*[^#[:space:]]' <<<"$v") $(grep -cE '^[[:space:]]*([^#[:space:]][^[:space:]]*,)?from="' <<<"$v")"; done <<<"$P"
  [ $n = 1 ] || echo '  그 파일이 있는 계정이 없음'
else miss '계정 목록'; fi
[ $MISS = 0 ] || { echo "SITE_READ_PARTIAL $PC 못 읽은 것 $MISS개" >&2; exit 3; }
echo "SITE_READ_OK $PC $(date -u +%FT%TZ)"
)
