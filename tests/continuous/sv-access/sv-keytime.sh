#!/bin/bash
# 발급 장비에서 서명 키를 열기 바로 전과 닫은 바로 뒤에 사용자가 직접 실행한다. sudo bash sv-keytime.sh <hold|check|release>
#   hold     켜져 있는 업데이트, 예약 작업, 원격 화면을 적어 두고 멈춘 뒤 check를 한다. 업데이트가 도는 중이면 아무것도 멈추지 않는다
#   check    읽기만 한다. 걸리는 것이 없을 때만 KEY_USE_CLEAR를 낸다. 중계 계정의 접속은 하나까지 둔다
#   release  hold가 멈춘 것만 다시 켜고, 정말 켜졌는지 본다
# 자동 시작 설정은 바꾸지 않는다. 도중에 PC가 꺼졌다 켜지면 원래대로 돌아온다. 이름을 아는 프로그램만 찾는다.
set -euo pipefail; umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin; LC_ALL=C; export PATH LC_ALL
R=/var/lib/sv-keytime; L="$R/held"
die() { echo "중단: $*" >&2; exit 2; }
[ "$(id -u)" = 0 ] || die 'root로 실행합니다: sudo bash sv-keytime.sh <hold|check|release>'
kind() { case "$1" in
  systemd-tmpfiles-clean.timer) ;;
  apt-*|unattended-upgrades.service|packagekit.service|fwupd*.service|snapd.service|snapd.socket|snapd.refresh*) echo '업데이트';;
  cron.service|atd.service|anacron.service|*.timer) echo '예약 작업';;
  xrdp*.service|gnome-remote-desktop*.service|*vnc*.service|*vnc*.socket|x11vnc*|teamviewer*|anydesk*|rustdesk*|nxserver*|chrome-remote-desktop*) echo '원격 화면';; esac; }
units() { # 걸리는 것만 한 줄에 하나씩. 타이머와 소켓을 먼저 낸다
  local u all; all="$(systemctl list-units --type=timer,socket,service --state=active,activating,reloading --no-legend --plain | awk '{print $1}')"
  [ -n "$all" ] || die '서비스 목록을 읽지 못했습니다'
  for u in $(grep -E '\.(timer|socket)$' <<<"$all") $(grep -E '\.service$' <<<"$all"); do [ -z "$(kind "$u")" ] || echo "$u"; done; }
updating() { local all; all="$(ps -eo comm=)" && [ -n "$all" ] || die '프로그램 목록을 읽지 못했습니다'
  grep -Ex 'apt|apt-get|aptitude|dpkg|unattended-upgr|do-release-upgr' <<<"$all" | sort -u | paste -sd' ' || true; }

check() {
  local bad=() u c a id uid info name relay=0 me all_units programs ports logins remote
  # 먼저 모두 읽는다. 하나라도 읽지 못하면 걸리는 것이 없다고 답하지 않는다
  all_units="$(units)"; programs="$(ps -eo comm= | sort -u)"; ports="$(ss -Hltn | awk '{print $4}')"; logins="$(loginctl list-sessions --no-legend)"
  [ -n "$programs" ] && command -v pgrep >/dev/null || die '프로그램 목록을 읽지 못했습니다'
  remote="$(pgrep -af '^sshd(-session)?: [^ ]+@' | cut -d' ' -f2- | grep -vE ': sv-(relay|issue)@' | sort -u || true)"
  while read -r u; do [ -z "$u" ] || bad+=("$(kind "$u"): $u"); done <<<"$all_units"
  while read -r c; do case "$c" in
    apt|apt-get|aptitude|dpkg|unattended-upgr|snap-store|update-manager|do-release-upgr) bad+=("업데이트 프로그램: $c");;
    cron|crond|atd|anacron) bad+=("예약 작업 프로그램: $c");;
    xrdp*|Xvnc|Xtigervnc|x11vnc|vino-server|gnome-remote-de|TeamViewer*|anydesk|rustdesk|nxd|chrome-remote-d*) bad+=("원격 화면 프로그램: $c");; esac; done <<<"$programs"
  while read -r a; do case "${a##*:}" in 3389|590[0-9]|5938|7070) bad+=("원격 화면 포트: $a");; esac; done <<<"$ports"
  me="$(cat /proc/self/sessionid)"
  while read -r id uid _; do [ -n "$id" ] || continue
    info="$(loginctl show-session "$id" -p Class -p State -p Remote --value | tr '\n' ' ')" || continue
    case "$info" in *manager*|*background*|*greeter*|*closing*) continue;; esac
    [ "$id" != "$me" ] || continue
    name="$(id -nu "$uid" 2>/dev/null || echo "$uid")"
    case "$name" in sv-relay|sv-issue) relay=$((relay+1));; *) bad+=("다른 로그인: $name $id ($info)");; esac
  done <<<"$logins"
  [ "$relay" -le 1 ] || bad+=("중계 접속이 $relay개")
  # 로그인 목록에 오르지 않은 SSH 접속도 본다
  while read -r a; do [ -z "$a" ] || bad+=("SSH 접속: $a"); done <<<"$remote"
  [ "${#bad[@]}" = 0 ] || { printf '  %s\n' "${bad[@]}" >&2; echo 'NOT CLEAR. 위의 것이 돌고 있습니다. 키를 쓰지 마세요' >&2; return 3; }
  echo "KEY_USE_CLEAR $(date -u +%FT%TZ) 중계 접속 $relay개"
}

hold() {
  local now u t
  now="$(updating)"; [ -z "$now" ] || die "업데이트가 도는 중입니다($now). 끝난 뒤 다시 하세요. 아무것도 멈추지 않았습니다"
  install -d -o root -g root -m 0700 "$R"; u="$(units)"
  if [ -n "$u" ]; then
    # 멈추기 전에 먼저 적는다. 이미 적은 것은 지우지 않고 더한다
    t="$(mktemp "$R/.held.XXXXXX")"; { [ ! -e "$L" ] || cat "$L"; echo "$u"; } | awk '!seen[$0]++' > "$t"; sync "$t"; mv -- "$t" "$L"; sync "$R"
    echo '멈추는 것:'; sed 's/^/  /' <<<"$u"
    now="$(updating)"; [ -z "$now" ] || die "업데이트가 막 시작됐습니다($now). 멈추지 않았습니다"
    xargs -r systemctl stop -- <<<"$u"
  else echo '멈출 것이 없습니다'; fi
  check
}

release() {
  local u bad=()
  [ -e "$L" ] || { echo 'RELEASED. 멈춘 기록이 없습니다'; return 0; }
  while read -r u; do
    [[ $u =~ ^[A-Za-z0-9@_.:\\-]+\.(timer|socket|service)$ && -n $(kind "$u") ]] || die "기록이 이상합니다: $u"
    # 한 번 돌고 끝나는 서비스는 예약이 다시 부른다
    [ "$(systemctl show -p Type --value -- "$u")" != oneshot ] || continue
    systemctl start -- "$u" && systemctl is-active --quiet -- "$u" || bad+=("$u")
  done < "$L"
  [ "${#bad[@]}" = 0 ] || { printf '  %s\n' "${bad[@]}" >&2; die '위의 것이 다시 켜지지 않았습니다. 기록은 그대로 두었습니다'; }
  mv -- "$L" "$L.done-$(date +%s)"; echo 'RELEASED'
}
case "${1-}:$#" in hold:1) hold ;; check:1) check ;; release:1) release ;; *) sed -n '2,6p' "$0" >&2; exit 64 ;; esac
