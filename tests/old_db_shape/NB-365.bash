( [ "$(id -u)" = 0 ] || { echo '중단: 이 PC 앞의 터미널에서 sudo bash로 연 root 창에 붙입니다' >&2; exit 2; }
PC='<PC1, PC2, PC3, PC4 중 이 PC>'
[[ $PC =~ ^PC[1-4]$ ]] || { echo '중단: PC를 고치세요' >&2; exit 2; }
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin; MISS=0
miss() { echo "  못 읽음: $1"; MISS=$((MISS + 1)); }  # 못 읽은 것과 없는 것을 나눔
has() { command -v "$1" >/dev/null || { echo "  $1 없음"; return 1; }; }
echo "== 1 판"
( . /etc/os-release && echo "  $PRETTY_NAME" ) || miss 'Ubuntu의 판'
v="$(python3 -V 2>/dev/null)" && echo "  $v" || miss python3
if has python3.12; then echo '  python3.12 있음'; fi
if has docker; then if docker info >/dev/null 2>&1; then v="$(docker compose version --short 2>/dev/null)" && echo "  Compose $v" || echo '  Compose 없음'; else miss 'Docker'; fi; fi
echo "== 2 방화벽"
if has ufw; then v="$(ufw status verbose 2>/dev/null)" && sed 's/^/  /' <<<"$v" || miss '방화벽'; fi
echo "== 3 SSH 설정"
if has sshd; then v="$(sshd -T 2>/dev/null)" && [ -n "$v" ] && { grep -E '^(allow|deny)(users|groups) |^(pubkeyauthentication|strictmodes|permituserenvironment|usepam|authorizedkeysfile|authorizedkeyscommand|trustedusercakeys|forcecommand|chrootdirectory|subsystem) ' <<<"$v" | sed 's/^/  /'; } || miss 'SSH 설정'; fi
echo "== 4 sudo 설정"
if has visudo; then visudo -c >/dev/null 2>&1 && echo '  정상' || echo '  오류가 있음'; fi
echo "== 5 예약된 종료나 재시작"
n=0; for d in /etc/crontab /etc/cron.d /var/spool/cron/crontabs; do [ -e "$d" ] || continue
  v="$(grep -rlE '^[^#]*(/|[[:space:]])(reboot|shutdown|poweroff|halt)([[:space:]]|$)' "$d" 2>/dev/null)"; case $? in 0) sed 's/^/  있음: /' <<<"$v"; n=1;; 1) ;; *) miss "$d"; n=1;; esac; done; [ $n = 1 ] || echo '  없음'
echo "== 6 재시작 대기와 디스크"
[ -e /run/reboot-required ] && echo '  재시작을 기다리는 중' || echo '  재시작 대기 없음'
v="$(df -h / 2>/dev/null)" && tail -n 1 <<<"$v" | sed 's/^/  /' || miss '빈 공간'
v="$(lsblk -e 7 -o NAME,TYPE,SIZE,FSTYPE,LABEL,MOUNTPOINTS 2>/dev/null)" && sed 's/^/  /' <<<"$v" || miss '디스크'
echo "== 7 접속 열쇠(계정, 열쇠 수, 그 가운데 주소 제한이 있는 수)"
n=0; while IFS=: read -r who _ uid _ _ home _; do [ "$uid" = 0 ] || [[ $uid -ge 1000 && $uid -lt 60000 ]] || continue
  f="$home/.ssh/authorized_keys"; [ -e "$f" ] || continue; n=1; v="$(cat -- "$f" 2>/dev/null)" || { miss "$who의 열쇠"; continue; }
  echo "  $who $(grep -cE '^[[:space:]]*[^#[:space:]]' <<<"$v") $(grep -cE '^[[:space:]]*([^#[:space:]][^[:space:]]*,)?from="' <<<"$v")"; done < <(getent passwd); [ $n = 1 ] || echo '  없음'
[ $MISS = 0 ] || { echo "SITE_READ_PARTIAL $PC 못 읽은 것 $MISS개" >&2; exit 3; }
echo "SITE_READ_OK $PC $(date -u +%FT%TZ)"
); echo "종료 코드 $?"
