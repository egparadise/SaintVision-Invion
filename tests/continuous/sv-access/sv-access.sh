#!/bin/bash
# 사용자가 그 장비의 본체 창에서 직접 실행한다. 에이전트나 SSH 창에서 실행하지 않는다.
#   setup <node1~node4> <접속할 PC의 주소> 처음 설정을 처음부터 끝까지 한다. 바꿀 것을 보여 주고 확인받은 뒤에만 바꾼다. 끊겼으면 같은 명령으로 잇는다
#   undo                                  setup을 통째로 되돌린다. 이 장비에 키를 만들기 전까지만
# 아래는 setup이 부르는 단계다. 문제가 생겼을 때만 따로 쓴다.
#   check  <접속할 PC의 주소>             읽기만 한다
#   create <node1~node4> <접속할 PC의 주소> 조회 계정과 중계 계정을 만든다
#   cut                                   에이전트의 옛 열쇠를 빼고, 이 계정에 열린 SSH를 보여 준 뒤 닫는다
#   limit                                 창설을 마친 뒤 중계 계정에 정기 갱신만 남기고, 확인서를 검사할 공개 자료를 고정한다
#   open <묶음 해시>                      놓아둔 계획과 갱신 확인서가 서로 맞을 때만 이번 갱신을 연다
#   pause <묶음 해시>                     중단할 때 닫고 계획과 확인서를 함께 치운다
#   restore                               옛 열쇠를 되살린다. 서명 키나 노드 키를 만들기 전까지만
#   remove                                create로 만든 것을 지운다
#   quiet                                 키를 열기 전에 다른 접속이 없는지 본다. 읽기만 한다
# 같은 폴더에 SHA256SUMS의 파일과 agent-old.pub, agent-read.pub, relay.pub이 있어야 한다. owner.pub과 issue.pub은 있을 때만 쓴다.
# 제어 서버(node3)에 screen.pub도 있으면 서명 장비의 승인 화면용 통로(sv-screen)를 함께 만든다.
# bootstrap.pub과 bootstrap.spki-sha256도 있어야 한다. limit을 여기서 할 때만 ca.pem, scope.json이 더 필요하다. 모두 공개 자료다.
set -euo pipefail; umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin; LC_ALL=C; export PATH LC_ALL
SRC="$(cd -P -- "$(dirname -- "$0")" && pwd)"; F="$HOME/.ssh/authorized_keys"; B=/root/sv-access-backup
ME="$(id -un)"
SESSION='^sshd(-session)?: [^ ]+@'
die() { echo "중단: $*" >&2; exit 2; }
console() {
  local p=$$ name
  [ -z "${SSH_CONNECTION-}" ] || die 'SSH 창입니다. 그 장비의 본체 창에서 하세요'
  while [ "$p" -gt 1 ]; do
    name="$(ps -o comm= -p "$p")"; case "$name" in sshd*) die 'SSH에서 시작한 창입니다. 본체 창에서 하세요';; esac
    p="$(ps -o ppid= -p "$p" | tr -d ' ')"
  done
}
blob() { # 공개 열쇠 파일 하나에서 ed25519 열쇠 글자만 꺼낸다
  local type key rest
  [ -f "$SRC/$1" ] && [ ! -L "$SRC/$1" ] && [ "$(grep -c . "$SRC/$1")" = 1 ] || die "$1은 한 줄짜리 공개 열쇠 파일이어야 합니다"
  read -r type key rest < "$SRC/$1" || true
  [[ $type = ssh-ed25519 && $key =~ ^AAAA[A-Za-z0-9+/]{60,80}={0,2}$ ]] || die "$1은 ed25519 공개 열쇠가 아닙니다"
  ssh-keygen -lf "$SRC/$1" >/dev/null 2>&1 || die "$1을 읽지 못했습니다"
  printf '%s' "$key"
}
address() { [[ $1 =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die '주소는 숫자 네 개(IPv4)로 적으세요'; }
count() { sudo cat -- "$2" 2>/dev/null | grep -cF -- "$1" || true; }
bundle() { (cd "$SRC" && sha256sum -c --quiet --strict SHA256SUMS) || die '받은 파일이 승인된 것과 다릅니다'; }
keyfile() { [ -f "$F" ] && [ ! -L "$F" ] && [ -O "$F" ] || die "$F가 이 계정의 보통 파일이 아닙니다"; }
trust() { # 서명 장비의 발급 허가 공개키. 해시를 화면에 낸다
  local f pin
  for f in bootstrap.pub bootstrap.spki-sha256; do [ -f "$SRC/$f" ] && [ ! -L "$SRC/$f" ] || die "$f가 없습니다"; done
  ! grep -lq 'PRIVATE KEY' "$SRC/bootstrap.pub" "$SRC/bootstrap.spki-sha256" || die '개인키가 들어 있습니다. 공개 자료만 가져오세요'
  pin="$(openssl pkey -pubin -in "$SRC/bootstrap.pub" -outform DER | sha256sum | cut -c1-64)"
  [ "$pin" = "$(tr -d '[:space:]' < "$SRC/bootstrap.spki-sha256")" ] || die '발급 허가 공개키와 그 해시가 다릅니다'
  printf '%s' "$pin"
}
fingerprint() { ssh-keygen -lf "$SRC/$1" | cut -d' ' -f2; }

check() {
  local addr="$1" u conf old
  address "$addr"; bundle; keyfile; old="$(blob agent-old.pub)"; sudo -v
  sudo visudo -c >/dev/null || die '지금 있는 sudo 설정에 오류가 있습니다. 바꾸지 않았습니다. 알려 주세요'
  for u in "$ME" sv-read sv-relay sv-issue; do
    conf="$(sudo sshd -T -C "user=$u,host=$addr,addr=$addr")"
    grep -Eqx 'authorizedkeysfile \.ssh/authorized_keys( \.ssh/authorized_keys2)?' <<<"$conf" || die '열쇠 목록의 위치가 기본값이 아닙니다'
    grep -qx 'authorizedkeyscommand none' <<<"$conf" || die '열쇠를 다른 명령으로도 받습니다'
    grep -qx 'trustedusercakeys none' <<<"$conf" || die '인증서 접속이 켜져 있습니다'
    grep -qx 'pubkeyauthentication yes' <<<"$conf" || die '공개 열쇠 접속이 꺼져 있습니다'
    grep -qx 'permituserenvironment no' <<<"$conf" || die '사용자 환경 파일을 받습니다'
    grep -qx 'strictmodes yes' <<<"$conf" || die '열쇠 파일의 권한 검사가 꺼져 있습니다'
    ! grep -Eq '^(allow|deny)(users|groups) ' <<<"$conf" || die '접속할 수 있는 계정이 따로 정해져 있습니다'
  done
  [ "$(count "$old" "$F")" = 1 ] || die '에이전트의 옛 열쇠가 이 계정에 정확히 한 줄 있지 않습니다'
  for u in "$F"2 /root/.ssh/authorized_keys /root/.ssh/authorized_keys2; do
    [ "$(count "$old" "$u")" = 0 ] || die "에이전트의 옛 열쇠가 $u에도 있습니다"
  done
  echo '이 계정에 들어올 수 있는 열쇠:'; ssh-keygen -lf "$F"
  [ ! -s "$F"2 ] || { echo '둘째 목록:'; ssh-keygen -lf "$F"2; }
  echo '이 계정의 예약 작업:'; crontab -l 2>/dev/null || echo '없음'
  echo 'CHECK OK. 모르는 열쇠나 예약 작업이 있으면 여기서 멈추세요'
}

create() {
  local slot="$1" addr="$2" r rules=sudoers-sv-relay u
  console; [[ $slot =~ ^node[1-4]$ ]] || die '자리는 node1~node4입니다'; check "$addr" >/dev/null; trust >/dev/null
  [ "$slot" != node3 ] || rules=sudoers-sv-relay-control
  r="$(blob relay.pub)"; local a o='' i=''; a="$(blob agent-read.pub)"; [ ! -e "$SRC/owner.pub" ] || o="$(blob owner.pub)"
  case "$slot" in node2|node3) i="$(blob issue.pub)";; esac
  local s=''; [ "$slot" != node3 ] || [ ! -e "$SRC/screen.pub" ] || s="$(blob screen.pub)"
  [ "$(printf '%s\n' "$r" "$a" "$(blob agent-old.pub)" ${o:+"$o"} ${i:+"$i"} ${s:+"$s"} | sort | uniq -d)" = '' ] || die '서로 다른 열쇠여야 합니다'
  for u in sv-read sv-relay sv-issue sv-screen; do ! id "$u" >/dev/null 2>&1 || die "$u 계정이 이미 있습니다"; done
  for u in /usr/local/bin/sv-read-gate /usr/local/bin/sv-relay-gate /usr/local/sbin/sv-read-docker /usr/local/sbin/sv-read-boundary /usr/local/sbin/sv-founding-backup /usr/local/sbin/sv-renewal-window /usr/local/sbin/sv-renewal-approval /usr/local/sbin/sv-round /usr/local/sbin/sv-screen /etc/ssh/sshd_config.d/00-sv-screen.conf /usr/local/share/sv-access /etc/saintvision/sv-approval /etc/sudoers.d/sv-read /etc/sudoers.d/sv-relay /etc/sudoers.d/sv-issue /home/sv-read /home/sv-relay /home/sv-issue /home/sv-screen /var/lib/sv-screen; do
    sudo test ! -e "$u" || die "이미 있습니다: $u"; done
  sudo visudo -cf "$SRC/sudoers-sv-read" >/dev/null; sudo visudo -cf "$SRC/$rules" >/dev/null; sudo visudo -cf "$SRC/sudoers-sv-relay-renewal" >/dev/null
  [ -z "$i" ] || sudo visudo -cf "$SRC/sudoers-sv-issue-$slot" >/dev/null
  trap 'echo "중단: 도중에 멈췄습니다. bash sv-access.sh remove 로 정리하세요" >&2' ERR
  sudo install -o root -g root -m 0755 "$SRC/sv-read-gate" "$SRC/sv-relay-gate" /usr/local/bin/
  sudo install -o root -g root -m 0755 "$SRC/sv-read-docker" "$SRC/sv-read-boundary" "$SRC/sv-founding-backup" "$SRC/sv-renewal-window" "$SRC/sv-round" /usr/local/sbin/
  sudo install -o root -g root -m 0644 "$SRC/sv-renewal-approval" /usr/local/sbin/
  # 창설 뒤의 닫기는 여기 고정한 공개키로 서명된 것만 받는다
  sudo install -d -o root -g root -m 0755 /etc/saintvision /etc/saintvision/sv-approval /etc/saintvision/sv-approval/issuance /usr/local/share/sv-access
  sudo install -o root -g root -m 0444 "$SRC/bootstrap.pub" "$SRC/bootstrap.spki-sha256" /etc/saintvision/sv-approval/issuance/
  printf '%s' "$slot" | sudo tee /etc/saintvision/sv-approval/slot >/dev/null; sudo chmod 0444 /etc/saintvision/sv-approval/slot
  sudo install -o root -g root -m 0440 "$SRC/sudoers-sv-relay-renewal" /usr/local/share/sv-access/
  account sv-read /usr/local/bin/sv-read-gate "$a" "$addr"
  account sv-relay "/usr/local/bin/sv-relay-gate $slot" "$r" "$addr"
  sudo install -o root -g root -m 0440 "$SRC/sudoers-sv-read" /etc/sudoers.d/sv-read
  sudo install -o root -g root -m 0440 "$SRC/$rules" /etc/sudoers.d/sv-relay
  if [ -n "$i" ]; then
    account sv-issue "/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C sudo -n /opt/saintvision/issuance-transfer-$slot" "$i" "$addr"
    sudo install -o root -g root -m 0440 "$SRC/sudoers-sv-issue-$slot" /etc/sudoers.d/sv-issue
  fi
  sudo visudo -c >/dev/null
  if [ -n "$o" ] && [ "$(count "$o" "$F")" = 0 ]; then
    [ -z "$(tail -c1 "$F")" ] || echo >> "$F"
    printf 'from="%s",no-agent-forwarding,no-port-forwarding,no-X11-forwarding ssh-ed25519 %s sv-owner\n' "$addr" "$o" >> "$F"
  fi
  for u in sv-read sv-relay ${i:+sv-issue}; do
    ! id -nG "$u" | tr ' ' '\n' | grep -Eqx 'sudo|admin|docker|lxd|root|adm|disk' || die "$u에 권한 그룹이 있습니다"; done
  if [ "$slot" = node3 ]; then sudo install -o root -g root -m 0755 "$SRC/sv-screen" /usr/local/sbin/; fi
  [ -z "$s" ] || sudo /usr/local/sbin/sv-screen add "$addr" "$SRC/screen.pub"
  trap - ERR
  echo 'ACCOUNTS OK'
}
account() { # 이름, 강제 명령, 열쇠, 주소. 홈과 열쇠 목록은 root가 가진다
  sudo adduser --quiet --disabled-password --gecos '' "$1" </dev/null
  sudo install -d -o root -g root -m 0755 "/home/$1/.ssh"
  printf 'restrict,from="%s",command="%s" ssh-ed25519 %s %s\n' "$4" "$2" "$3" "$1" | sudo tee "/home/$1/.ssh/authorized_keys" >/dev/null
  sudo chown -R root:root "/home/$1"; sudo chmod 0755 "/home/$1" "/home/$1/.ssh"; sudo chmod 0644 "/home/$1/.ssh/authorized_keys"
}

seen() { # 새 열쇠로 실제로 들어와 본 기록이 있어야 옛 열쇠를 뺀다
  # root가 남긴 기록만 본다(_UID=0). 일반 계정이 같은 글을 흉내 내 남길 수 없다
  local log; log="$(sudo journalctl -q --no-pager --since '-12 hours' _UID=0 | grep -E '(sshd|sshd-session|sshd-auth)\[[0-9]+\]: Accepted publickey for ' || true)"
  grep -F "Accepted publickey for $1 " <<<"$log" | grep -cF "$(fingerprint "$2")" >/dev/null
}
cut_old() {
  local old t
  console; bundle; keyfile; old="$(blob agent-old.pub)"; sudo -v
  [ "$(count "$old" "$F")" = 1 ] || die '옛 열쇠가 정확히 한 줄 있지 않습니다. 바꾸지 않았습니다'
  sudo test ! -e "$B" || die '이전 백업이 있습니다. 바꾸지 않았습니다'
  seen sv-read agent-read.pub || die '조회 계정으로 들어와 본 기록이 없습니다. 바꾸지 않았습니다'
  seen sv-relay relay.pub || die '중계 계정으로 들어와 본 기록이 없습니다. 바꾸지 않았습니다'
  [ ! -e "$SRC/owner.pub" ] || seen "$ME" owner.pub || die '사용자 전용 열쇠로 들어와 본 기록이 없습니다. 바꾸지 않았습니다'
  sudo install -d -o root -g root -m 0700 "$B"; sudo cp -- "$F" "$B/authorized_keys"; sudo cmp -- "$F" "$B/authorized_keys"
  t="$(mktemp "$HOME/.ssh/ak.XXXXXX")"; grep -vF -- "$old" "$F" > "$t" || true
  [ "$(grep -c '' "$t" || true)" = "$(( $(grep -c '' "$F") - 1 ))" ] || { rm -f -- "$t"; die '줄 수가 다릅니다. 바꾸지 않았습니다'; }
  chmod 600 "$t"; sync "$t"; mv -- "$t" "$F"
  echo 'OLD KEY REMOVED. 남은 열쇠:'; ssh-keygen -lf "$F" 2>/dev/null || echo '없음'
  close_sessions
  echo 'NO SSH SESSION'; echo '이 계정에서 계속 도는 프로그램(모르는 것이 있으면 알려 주세요):'
  ps -u "$ME" -o pid=,lstart=,args= | grep -E 'tmux|screen|nohup|python|node |ssh ' | grep -v grep || echo '눈에 띄는 것 없음'
}

close_sessions() { # 이 계정의 접속만, 보여 주고 확인받은 번호만 정상 종료한다
  local mine pid word
  mine="$(pgrep -f "^sshd(-session)?: $ME@" || true)"
  [ -n "$mine" ] || return 0
  echo '이 계정에 열린 SSH 접속:'; ps -o pid=,lstart=,args= -p "$(paste -sd, <<<"$mine")"
  read -r -p '모두 닫아도 되면 CLOSE 를 적으세요: ' word
  [ "$word" = CLOSE ] || die '열쇠는 뺐지만 위의 접속이 열려 있습니다. 닫은 뒤 다시 확인하세요'
  for pid in $mine; do ! pgrep -f "^sshd(-session)?: $ME@" | grep -qx "$pid" || sudo kill -TERM "$pid"; done
  for _ in 1 2 3 4 5 6 7 8 9 10; do pgrep -f "^sshd(-session)?: $ME@" >/dev/null || return 0; sleep 1; done
  die '열쇠는 뺐지만 이 계정의 SSH 접속이 남았습니다'
}

slot_here() {
  slot="$(sudo sed -n 's/.*sv-relay-gate \(node[1-4]\)".*/\1/p' /home/sv-relay/.ssh/authorized_keys)"; [[ $slot =~ ^node[1-4]$ ]] || die '이 장비의 자리를 읽지 못했습니다'
}
limit() {
  local f slot pin word T=/etc/saintvision/sv-approval
  console; bundle; sudo -v; sudo test -f /etc/sudoers.d/sv-relay || die '중계 계정이 없습니다'; slot_here
  sudo visudo -c >/dev/null || die '지금 있는 sudo 설정에 오류가 있습니다. 바꾸지 않았습니다. 알려 주세요'
  for f in bootstrap.pub bootstrap.spki-sha256 ca.pem scope.json; do [ -f "$SRC/$f" ] && [ ! -L "$SRC/$f" ] || die "$f가 없습니다"; done
  ! grep -lq 'PRIVATE KEY' "$SRC"/{bootstrap.pub,bootstrap.spki-sha256,ca.pem,scope.json} || die '개인키가 들어 있습니다. 공개 자료만 가져오세요'
  pin="$(openssl pkey -pubin -in "$SRC/bootstrap.pub" -outform DER | sha256sum | cut -c1-64)"
  [ "$pin" = "$(tr -d '[:space:]' < "$SRC/bootstrap.spki-sha256")" ] || die '첫 설치 공개키와 그 해시가 다릅니다'
  sudo visudo -cf "$SRC/sudoers-sv-relay-renewal" >/dev/null
  echo "첫 설치 공개키: $pin"; echo "CA 파일:        $(sha256sum < "$SRC/ca.pem" | cut -c1-64)"; echo "대상 파일:      $(sha256sum < "$SRC/scope.json" | cut -c1-64)"
  read -r -p '서명 장비 화면의 세 값과 같으면 SAME 을 적으세요: ' word; [ "$word" = SAME ] || die '바꾸지 않았습니다'
  sudo test ! -e "$T/issuance/bootstrap.pub" || sudo cmp -s "$SRC/bootstrap.pub" "$T/issuance/bootstrap.pub" || die '처음 설정 때 고정한 공개키와 다릅니다. 바꾸지 않았습니다'
  sudo install -d -o root -g root -m 0755 "$T" "$T/issuance"
  sudo install -o root -g root -m 0444 "$SRC/bootstrap.pub" "$SRC/bootstrap.spki-sha256" "$T/issuance/"
  sudo install -o root -g root -m 0444 "$SRC/ca.pem" "$SRC/scope.json" "$T/"
  printf '%s' "$slot" | sudo tee "$T/slot" >/dev/null; sudo chmod 0444 "$T/slot"
  sudo install -o root -g root -m 0440 "$SRC/sudoers-sv-relay-renewal" /etc/sudoers.d/sv-relay
  sudo visudo -c >/dev/null
  # 승인 화면의 통로는 그대로 둔다. 있으면 제한이 그대로인지만 본다
  ! id sv-screen >/dev/null 2>&1 || sudo /usr/local/sbin/sv-screen check || die '명령은 줄였지만 화면 통로를 확인하지 못했습니다'
  echo 'RENEWAL ONLY'
}

open_locked() { # root로, 잠금을 쥔 채 돈다
  local batch="$1" slot="$2" R=/etc/saintvision/renewal-relay S=/etc/saintvision/s14 W=/etc/saintvision/sv-renewal-window AR=/var/lib/sv-renewal-archive other out operation got until moved=0
  other="$(find "$R" -mindepth 1 -maxdepth 1 ! -name "$batch" -print)" || die '계획 폴더를 읽지 못했습니다'
  other="$other$(sh -c '[ ! -d "$1" ] || find "$1" -mindepth 1 -maxdepth 1 ! -name "$2" -print' sh "$S" "$batch")"
  [ -z "$other" ] || die "지난 갱신의 계획이 남아 있습니다. 열지 않았습니다: $other"
  test ! -e "$AR/$batch" || die '이미 끝난 갱신입니다'
  test ! -e "$W" || [ "$(cut -d' ' -f1 "$W")" = "$batch" ] || die '다른 묶음이 열려 있습니다'
  if test ! -e "$R/$batch" && test -d "$AR/paused/$batch"; then mv -- "$AR/paused/$batch" "$R/$batch"; moved=1
    ! test -d "$R/$batch/first" || mv -- "$R/$batch/first" "$S/$batch"; fi
  if ! out="$(/usr/bin/env -i PATH=/usr/bin:/bin PYTHONPATH=/opt/saintvision/repo/tools:/opt/saintvision/repo/deploy/lan /opt/saintvision/venv/bin/python -B /usr/local/sbin/sv-renewal-approval open "$batch")"; then
    [ "$moved" = 0 ] || ! test -d "$S/$batch" || mv -- "$S/$batch" "$R/$batch/first"
    [ "$moved" = 0 ] || mv -- "$R/$batch" "$AR/paused/$batch"; die '계획과 갱신 확인서가 맞지 않습니다. 열지 않았습니다'; fi
  read -r got operation until <<<"$out"
  [ "$got" = "$slot" ] && [[ $operation =~ ^[0-9a-f-]{36}$ && $until =~ ^[0-9]{10}$ ]] || die '확인 결과를 읽지 못했습니다'
  test ! -e "$AR/finished/$operation" || die '이 확인서의 갱신은 이미 끝났습니다'
  sh -c 'umask 077; t=$(mktemp /etc/saintvision/.window.XXXXXX); printf "%s %s %s\n" "$1" "$2" "$3" >"$t"; chmod 0400 "$t"; mv -f "$t" "$4"' sh "$batch" "$slot" "$operation" "$W"
  echo "OPEN $slot, 마감 기한 $(date -d "@$until" '+%H:%M')"
}

open_window() { # 승인은 서명 장비의 갱신 확인서가 한다. 여기서는 놓아둔 것이 그 확인서와 맞는지만 본다
  local batch="$1" slot code=0
  [[ $batch =~ ^[0-9a-f]{64}$ ]] || die '묶음 해시는 소문자 64자리입니다'
  sudo -v; sudo cmp -s "$SRC/sudoers-sv-relay-renewal" /etc/sudoers.d/sv-relay || die '창설을 마친 뒤의 limit을 아직 하지 않았습니다'
  slot_here
  # sv-round place와 중단, 마감이 쓰는 것과 같은 잠금. 확인부터 창을 낼 때까지 다른 것이 끼어들지 않는다
  sudo bash -c "set -euf; umask 077; exec 9>>/run/sv-round.lock; flock -w 20 9 || exit 75; $(declare -f die open_locked); open_locked \"\$@\"" sh "$batch" "$slot" || code=$?
  [ "$code" != 75 ] || die '다른 작업이 끝나지 않아 열지 않았습니다. 잠시 뒤 같은 명령을 다시 하세요'
  return "$code"
}

restore() {
  local word
  console; keyfile; sudo -v; sudo test -f "$B/authorized_keys" || die '되살릴 백업이 없습니다'
  for p in /var/lib/saintvision-issuance /srv/saintvision-node /etc/saintvision/founding-node /etc/saintvision/founding-server; do
    [ -z "$(sudo find "$p" \( -name '*.key' -o -name '*-key.pem' -o -name '*.pk8' \) -print -quit 2>/dev/null)" ] || die "이 장비에 이미 키가 있습니다: $p. 되살리지 않았습니다"; done
  read -r -p '이 장비에 서명 키, 서버 키, 노드 키를 아직 만들지 않았으면 NO KEYS YET 을 적으세요: ' word
  [ "$word" = 'NO KEYS YET' ] || die '되살리지 않았습니다'
  sudo install -o "$(id -u)" -g "$(id -g)" -m 0600 "$B/authorized_keys" "$F"; sudo mv -- "$B" "$B.used-$(date +%s)"
  echo 'RESTORED'; ssh-keygen -lf "$F"
}

remove() {
  local u o t
  console; sudo -v
  ! sudo test -e /usr/local/sbin/sv-screen || sudo /usr/local/sbin/sv-screen remove
  sudo rm -f -- /etc/sudoers.d/sv-read /etc/sudoers.d/sv-relay /etc/sudoers.d/sv-issue; sudo visudo -c >/dev/null
  for u in sv-read sv-relay sv-issue; do
    # sudo로 도는 명령은 실제 사용자만 이 계정이므로 -u와 -U를 둘 다 본다
    for _ in 1 2 3 4 5 6 7 8 9 10; do t=0; sudo pkill -KILL -u "$u" 2>/dev/null || t=$((t+1)); sudo pkill -KILL -U "$u" 2>/dev/null || t=$((t+1)); [ "$t" -lt 2 ] || break; sleep 1; done
    if id "$u" >/dev/null 2>&1; then sudo deluser --quiet "$u"; sudo rm -rf -- "/home/$u"; fi; done
  sudo rm -f -- /usr/local/bin/sv-read-gate /usr/local/bin/sv-relay-gate /usr/local/sbin/sv-read-docker /usr/local/sbin/sv-read-boundary /usr/local/sbin/sv-founding-backup /usr/local/sbin/sv-renewal-window /usr/local/sbin/sv-renewal-approval /usr/local/sbin/sv-round /usr/local/sbin/sv-screen /etc/saintvision/sv-renewal-window
  sudo rm -rf -- /etc/saintvision/sv-approval /usr/local/share/sv-access
  echo 'REMOVED. 이 계정의 열쇠 목록은 바꾸지 않았습니다'
}

keys_here() { [ -n "$(sudo find /var/lib/saintvision-issuance /srv/saintvision-node /etc/saintvision/founding-node /etc/saintvision/founding-server \( -name '*.key' -o -name '*-key.pem' -o -name '*.pk8' \) -print -quit 2>/dev/null)" ]; }
waitfor() { # 설명, 분, 명령. 기다리는 동안 sudo 확인이 끊기지 않게 한다
  local what="$1" end=$(( SECONDS + $2 * 60 )); shift 2; echo "기다리는 중: $what"
  until "$@"; do [ "$SECONDS" -lt "$end" ] || return 1; sudo -n -v 2>/dev/null || sudo -v; sleep 2; done
}
proved() { seen sv-read agent-read.pub && seen sv-relay relay.pub && { [ ! -e "$SRC/owner.pub" ] || seen "$ME" owner.pub; }; }
came_in() { # 끊은 뒤에 이 계정으로 새로 들어온 기록. 본체 로그인이나 사용자 전용 열쇠만 센다
  sudo journalctl -q --no-pager --since "@$SINCE" _UID=0 | grep -E "(login|gdm-password\]|sshd|sshd-session|lightdm|sddm)(\[[0-9]+\])?: pam_unix\((login|gdm-password|lightdm|sddm|sshd):session\): session opened for user $ME\(" >/dev/null
}
setup() {
  local slot="$1" addr="$2" pin word old stage=new SINCE tries
  console; [[ $slot =~ ^node[1-4]$ ]] || die '자리는 node1~node4입니다'; address "$addr"; bundle; keyfile; sudo -v
  ! keys_here || die '이 장비에 이미 키가 있습니다. 처음 설정은 키를 만들기 전에만 합니다'
  pin="$(trust)"; old="$(blob agent-old.pub)"
  if id sv-relay >/dev/null 2>&1; then
    [ "$(sudo cat /etc/saintvision/sv-approval/slot 2>/dev/null)" = "$slot" ] && sudo cmp -s "$SRC/bootstrap.pub" /etc/saintvision/sv-approval/issuance/bootstrap.pub &&
      sudo test -f /etc/sudoers.d/sv-relay && sudo test -f /etc/sudoers.d/sv-read || die '만들다 만 설정이 있습니다. bash sv-access.sh undo 로 되돌린 뒤 다시 하세요'
    stage=made; ! sudo test -e "$B" || stage=cut
  fi
  if [ "$stage" = new ]; then
    check "$addr"
    echo; echo "이 장비($(hostname), $slot)에서 바꿀 것:"
    echo "  1. 계정을 만듭니다: sv-read(보기만), sv-relay(정해진 명령만)$(case "$slot" in node2|node3) echo ', sv-issue(발급 파일만)';; esac)$([ "$slot" != node3 ] || [ ! -e "$SRC/screen.pub" ] || echo ', sv-screen(승인 화면이 이 PC의 127.0.0.1:8080에만 닿는 통로)')"
    echo "  2. $addr 에서 오는 접속만 받습니다"
    [ ! -e "$SRC/owner.pub" ] || echo "  3. $ME 계정에 사용자 전용 열쇠를 더합니다: $(fingerprint owner.pub)"
    echo "  4. 새 길이 열리는 것을 본 다음, 다시 확인받고 에이전트의 옛 열쇠를 뺍니다: $(fingerprint agent-old.pub)"
    echo "되돌리기(키를 만들기 전까지): bash sv-access.sh undo"
    echo "이 장비의 접속 지문: $(ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | cut -d' ' -f2)"
    echo "발급 허가 공개키:     $pin"
    read -r -p '위 목록에 모르는 것이 없으면, 서명 장비에서 적어 둔 발급 허가 공개키 해시의 마지막 8글자를 적으세요: ' word
    [ "$word" = "${pin: -8}" ] || die '바꾸지 않았습니다'
    create "$slot" "$addr"; stage=made
  fi
  if [ "$stage" = made ]; then
    echo; echo '이 창을 닫지 마세요. 서명 장비에서 접속 확인 명령을 하거나, 이미 떠 있는 그 창에서 Enter를 누르세요.'
    waitfor '새 열쇠로 들어온 기록' "${SV_WAIT:-30}" proved || die '아직 새 열쇠로 들어온 기록이 없습니다. 옛 열쇠는 그대로입니다. 같은 명령으로 이어서 할 수 있습니다'
    echo 'NEW LOGIN OK'
    read -r -p '바로 이어서 이 장비에 첫 키를 만들 때만 CUT 을 적으세요. 나중이면 Enter: ' word
    [ "$word" = CUT ] || { echo 'WAITING. 옛 열쇠는 그대로입니다. 키를 만들기 바로 전에 같은 명령을 다시 하세요'; return 0; }
    SINCE="$(date +%s)"; echo "$SINCE" | sudo tee /etc/saintvision/sv-approval/cut-at >/dev/null
    cut_old; stage=cut
  fi
  SINCE="$(sudo cat /etc/saintvision/sv-approval/cut-at)"; [[ $SINCE =~ ^[0-9]{10}$ ]] || die '끊은 시각을 읽지 못했습니다'
  [ "$(count "$old" "$F")" = 0 ] || die '옛 열쇠가 다시 들어 있습니다. 키를 만들지 마세요'
  close_sessions
  if ! sudo test -e /etc/saintvision/sv-approval/password-changed; then
    echo; echo '새 비밀번호를 정합니다. 관리자 암호도 함께 바뀝니다.'
    for tries in 1 2 3; do ! passwd || break; [ "$tries" != 3 ] || die '비밀번호를 바꾸지 못했습니다. 이 창을 닫지 말고 같은 명령을 다시 하세요'; done
    sudo touch /etc/saintvision/sv-approval/password-changed
  fi
  sudo -k; echo '방금 정한 비밀번호로 관리자 확인을 합니다.'; sudo -v || die '새 비밀번호로 관리자가 되지 않습니다. 이 창을 닫지 마세요. 되돌리기: bash sv-access.sh undo'
  echo; echo '이 창을 닫지 마세요. 정말 새로 들어올 수 있는지 봅니다.'
  if [ -e "$SRC/owner.pub" ]; then echo '서명 장비의 접속 확인 창에서 Enter를 누르세요. 사용자 열쇠로 새로 들어와 봅니다.'
  else echo 'Ctrl+Alt+F3을 누르고 새 비밀번호로 로그인한 뒤 exit 하세요. 이 창으로는 Ctrl+Alt+F2(또는 F1)로 돌아옵니다.'; fi
  waitfor '새로 로그인한 기록' "${SV_WAIT:-30}" came_in || die '새로 로그인한 기록이 없습니다. 이 창을 닫지 말고 같은 명령을 다시 하세요. 되돌리기: bash sv-access.sh undo'
  echo "SETUP OK $slot. 이제 이 창을 닫아도 됩니다. 바로 키를 만드세요"
}
undo() {
  local word
  console; keyfile; sudo -v
  ! keys_here || die '이 장비에 이미 키가 있습니다. 되돌리지 않았습니다'
  echo '되돌릴 것: 새로 만든 계정과 명령을 지우고, 열쇠 목록을 처음 상태로 되살립니다. 비밀번호는 바꾼 그대로 둡니다.'
  if sudo test -f "$B/authorized_keys"; then restore
  else read -r -p '이 장비에 아직 키를 만들지 않았으면 NO KEYS YET 을 적으세요: ' word; [ "$word" = 'NO KEYS YET' ] || die '되돌리지 않았습니다'; fi
  if [ -e "$SRC/owner.pub" ]; then word="$(mktemp "$HOME/.ssh/ak.XXXXXX")"; grep -vF -- "$(blob owner.pub)" "$F" > "$word" || true; chmod 600 "$word"; sync "$word"; mv -- "$word" "$F"; fi
  remove; echo 'UNDO OK'
}

case "${1-}:$#" in
  check:2) check "$2" ;; create:3) create "$2" "$3" ;; cut:1) cut_old ;; limit:1) limit ;; open:2) open_window "$2" ;;
  pause:2) sudo /usr/local/sbin/sv-renewal-window pause "$2" || die '아직 중단되지 않았습니다. 창이 열려 있을 수 있습니다. 잠시 뒤 같은 명령을 다시 하세요' ;;
  setup:3) setup "$2" "$3" ;; undo:1) undo ;;
  restore:1) restore ;; remove:1) remove ;; quiet:1) bundle; exec sudo bash "$SRC/sv-keytime.sh" check ;;
  *) sed -n '2,17p' "$0" >&2; exit 64 ;;
esac
