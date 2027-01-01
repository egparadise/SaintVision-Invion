#!/bin/bash
# 일회용 Linux에서 실제 계정, sshd, sudo, docker로 시험한다. 실제 장비의 값은 없다.
set -uo pipefail
SLOT=$1; A=127.0.0.1; ok=0; bad=0; HOMEDIR=/home/owner; D=$HOMEDIR/access; PW=$(openssl rand -hex 12)
pass(){ ok=$((ok+1)); echo "ok   $1"; }; fail(){ bad=$((bad+1)); echo "FAIL $1"; [ -z "${2-}" ] || echo "     $2" | head -c 600; }
is(){ if [ "$2" = "$3" ]; then pass "$1"; else fail "$1" "got [$2] want [$3]"; fi; }
has(){ if grep -qF -- "$3" <<<"$2"; then pass "$1"; else fail "$1" "$2"; fi; }
hasnt(){ if grep -qF -- "$3" <<<"$2"; then fail "$1" "$2"; else pass "$1"; fi; }
. /etc/os-release; echo "$PRETTY_NAME"; sudo -V 2>&1 | head -1; sudo sshd -V 2>&1 | head -1 || true
sudo systemctl enable --now ssh >/dev/null 2>&1; sudo mkdir -p /run/sshd
sudo adduser --quiet --disabled-password --gecos '' owner; echo "owner:$PW" | sudo chpasswd
sudo usermod -aG sudo,docker owner
echo 'owner ALL=(ALL) NOPASSWD: ALL' | sudo tee /etc/sudoers.d/zz-trial >/dev/null
K=$(mktemp -d); for k in agent-old agent-read relay issue owner other; do ssh-keygen -q -t ed25519 -N '' -C $k -f $K/$k; done
sudo cp -r access $D; sudo cp $K/{agent-old,agent-read,relay,issue,owner}.pub $D/
sudo install -d -m 700 $HOMEDIR/.ssh; { printf '# note\n'; cat $K/other.pub $K/agent-old.pub; } | sudo tee $HOMEDIR/.ssh/authorized_keys >/dev/null
sudo chmod 600 $HOMEDIR/.ssh/authorized_keys; sudo chown -R owner:owner $HOMEDIR
# 받는 쪽 대역: 받은 인자와 환경을 그대로 보여 준다
sudo mkdir -p /opt/saintvision
for e in layout-endpoint layout-gate renewal-endpoint issuance-transfer-node2 issuance-transfer-node3; do
  printf '#!/bin/bash\necho "ENTRY %s uid=$(id -u) args=[$*]"; env | sort\n' $e | sudo tee /opt/saintvision/$e >/dev/null; done; sudo chmod 755 /opt/saintvision/*
docker run -d --name saintvision-postgres -e POSTGRES_PASSWORD=TOPSECRET postgres:16 >/dev/null
own(){ sudo -u owner -H env -u SSH_CONNECTION bash -c "cd; $1" 2>&1; }
acc(){ own "bash $D/sv-access.sh $*"; }
s(){ local k=$1 u=$2; shift 2; timeout 25 ssh -F none -i $K/$k -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR "$@" 2>&1 </dev/null; }
r(){ local k=$1 u=$2 c=$3; s $k $u $u@$A "$c"; }
AK(){ sudo sha256sum $HOMEDIR/.ssh/authorized_keys | cut -c1-64; }

echo '== 준비와 순서'
before=$(AK)
has 'check' "$(acc check $A)" 'CHECK OK'
is 'check는 아무것도 바꾸지 않음' "$(AK)" "$before"
has '이른 cut 거절' "$(acc cut)" '들어와 본 기록이 없습니다'
is '이른 cut은 열쇠를 바꾸지 않음' "$(AK)" "$before"
has 'SSH 창에서 create 거절' "$(r agent-old owner "bash $D/sv-access.sh create $SLOT $A")" 'SSH 창입니다'
has 'SSH 표시를 지워도 거절' "$(r agent-old owner "env -u SSH_CONNECTION bash $D/sv-access.sh create $SLOT $A")" 'SSH에서 시작한 창'
own "echo '# x' >> $D/sv-read-gate" ; has '바뀐 파일 거절' "$(acc create $SLOT $A)" '승인된 것과 다릅니다'; sudo cp access/sv-read-gate $D/; sudo chown owner: $D/sv-read-gate
has 'create' "$(acc create $SLOT $A)" 'ACCOUNTS OK'
has 'create 되풀이 거절' "$(acc create $SLOT $A)" '이미 있습니다'
for u in sv-read sv-relay; do is "$u 그룹" "$(id -nG $u | tr ' ' '\n' | grep -vx users | sort | paste -sd' ')" "$u"
  is "$u 홈에 root 것이 아닌 파일 없음" "$(sudo find /home/$u ! -user root | wc -l)" 0
  is "$u 비밀번호 없음" "$(sudo passwd -S $u | cut -d' ' -f2)" L; done

echo '== 조회 계정'
has 'host' "$(r agent-read sv-read host)" NTPSynchronized
for c in disk memory services sessions; do o=$(r agent-read sv-read $c); is "$c 종료 코드" "$?" 0; done
for i in $(seq 30); do docker exec saintvision-postgres pg_isready -qU postgres && break; sleep 1; done; sleep 2
docker exec saintvision-postgres psql -qU postgres -c 'create database saintvision' ; docker exec saintvision-postgres psql -qU postgres -d saintvision -c "create schema inv; create table inv.runs(state text); insert into inv.runs values('draft'),('draft'),('succeeded')"
all=''; for c in containers health images runs; do o=$(r agent-read sv-read $c); is "$c 종료 코드" "$?" 0; all+="$o"$'\n'; done
has '컨테이너 이름' "$all" saintvision-postgres; has '실행 상태 개수' "$all" 'draft|2'; hasnt '비밀 값이 나오지 않음' "$all" TOPSECRET
for c in '' bash sh 'containers x' 'host;id' 'host && id' 'host|id' '$(id)' '`id`' 'docker ps' 'sudo -n docker ps' 'sudo -n /usr/local/sbin/sv-read-docker containers' '/bin/bash -c id' $'host\nid' ' host' 'HOST' 'internal-sftp' 'scp -t /tmp/x' '*' 'logs'; do
  o=$(r agent-read sv-read "$c"); is "조회 거절: ${c//$'\n'/\\n}" "$?:$o" '64:refused'; done

echo '== 중계 계정'
H=$(printf 'a%.0s' {1..64}); N=nod_01ARZ3NDEKTSV4RRFFQ69G5FAV; E='sudo -n /opt/saintvision/renewal-endpoint'; L='sudo -n /opt/saintvision/layout-endpoint'; G='sudo -n /opt/saintvision/layout-gate'
has 'layout-endpoint' "$(r relay sv-relay "$L")" 'ENTRY layout-endpoint uid=0 args=[]'
hasnt '창설 전에는 갱신 중계가 닫힘' "$(r relay sv-relay "$E worker $SLOT $H install $N")" ENTRY
no=("$E worker node4 $H install $N" "$E worker node5 $H install $N" "$L x" "$L;id" "$L && id" "$E worker $SLOT $H install $N;id" "$E worker $SLOT $H install $N"$'\n'id "$E worker $SLOT ${H}a install $N" "$E worker $SLOT $H remove $N" "$E worker $SLOT $H install nod_x" "$E worker $SLOT \$(id) install $N" "$E hold $SLOT $H install $N" "sudo -n -E ${L#sudo -n }" "sudo -n LD_PRELOAD=/tmp/x ${L#sudo -n }" "LD_PRELOAD=/tmp/x $L" 'sudo -n docker ps' 'docker ps' 'sudo -n bash' bash '' 'sftp' 'scp -f /etc/passwd' "$E --help" 'sudo -n /opt/saintvision/issuance-transfer-node2')
if [ $SLOT = node3 ]; then
  has gate "$(r relay sv-relay "$G")" 'ENTRY layout-gate uid=0'; o=$(r relay sv-relay '/usr/bin/date +%s%N'); [[ $o =~ ^[0-9]{19}$ ]] && pass 시각 || fail 시각 "$o"
  no+=("$G x" '/usr/bin/date' '/usr/bin/date -s 2020-01-01' '/usr/bin/date +%s%N;id')
else no+=("$G" '/usr/bin/date +%s%N' "$E issue $SLOT $H install $N" "$E begin $SLOT $H install $N" "$E check $SLOT $H install $N"); fi
for c in "${no[@]}"; do o=$(r relay sv-relay "$c"); is "중계 거절: ${c//$'\n'/\\n}" "$?:$o" '64:refused'; done

echo '== 환경 끼워 넣기'
envs='-oSetEnv=LC_EVIL=BAD1 LC_ALL=BAD2 BASH_ENV=/tmp/evil PATH=/tmp/evil LD_PRELOAD=/tmp/e.so SSH_ORIGINAL_COMMAND=bash DOCKER_HOST=tcp://bad'
o=$(s relay sv-relay "$envs" sv-relay@$A "$L"); has '환경이 있어도 정해진 명령만' "$o" 'ENTRY layout-endpoint uid=0'; for x in BAD1 BAD2 /tmp/evil LD_PRELOAD tcp://bad; do hasnt "환경이 넘어가지 않음: $x" "$o" "$x"; done
o=$(s agent-read sv-read "$envs" sv-read@$A containers); has '조회도 같음' "$o" saintvision-postgres

echo '== 셸, 전송, 전달'
for p in 'agent-read sv-read' 'relay sv-relay'; do set -- $p
  hasnt "$2 터미널 요청" "$(s $1 $2 -tt $2@$A)" '$ '; s $1 $2 $2@$A >/dev/null; is "$2 셸" "$?" 64
  o=$(echo 'ls' | timeout 20 sftp -q -i $K/$1 -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $2@$A 2>&1); [ $? != 0 ] && pass "$2 sftp 거절" || fail "$2 sftp" "$o"
  for f in '' -O; do timeout 20 scp $f -q -i $K/$1 -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null test.sh $2@$A:/tmp/sv-$2 >/dev/null 2>&1; [ $? != 0 ] && [ ! -e /tmp/sv-$2 ] && pass "$2 scp $f 거절" || fail "$2 scp $f"; done
  ssh -F none -i $K/$1 -N -L 18022:127.0.0.1:22 -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $2@$A >/dev/null 2>&1 & t=$!; sleep 1
  o=$(timeout 3 bash -c 'exec 3<>/dev/tcp/127.0.0.1/18022; head -c 4 <&3' 2>/dev/null); is "$2 포트 전달로 아무것도 읽지 못함" "$o" ''; kill $t 2>/dev/null; wait $t 2>/dev/null
  timeout 6 ssh -F none -i $K/$1 -N -R 18023:127.0.0.1:22 -o ExitOnForwardFailure=yes -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $2@$A >/dev/null 2>&1; is "$2 거꾸로 전달 거절" "$?" 255
  has "$2 다른 주소 거절" "$(s $1 $2 -b 127.0.0.2 $2@$A host)" 'Permission denied'
done
has '조회 열쇠로 중계 계정 거절' "$(r agent-read sv-relay "$L")" 'Permission denied'; has '중계 열쇠로 본 계정 거절' "$(r relay owner id)" 'Permission denied'

echo '== 계정 안에서 직접 해 보기'
for u in sv-read sv-relay; do
  for c in 'docker ps' 'sudo -n docker ps' 'sudo -n bash -c id' 'sudo -n -l /bin/bash' 'cat /root/.ssh/authorized_keys' "cat $HOMEDIR/.ssh/authorized_keys" "echo x >> /home/$u/.ssh/authorized_keys" "echo x > /home/$u/.bashrc" 'curl -sf --unix-socket /var/run/docker.sock http://x/version'; do
    sudo -u $u -H bash -c "$c" >/dev/null 2>&1; [ $? != 0 ] && pass "$u 불가: $c" || fail "$u 가능: $c"; done; done
for a in '' 'containers x' exec ps 'runs; id'; do sudo -u sv-read sudo -n /usr/local/sbin/sv-read-docker $a >/dev/null 2>&1; [ $? != 0 ] && pass "sudo 인자 거절: $a" || fail "sudo 인자 허용: $a"; done
sudo -u sv-read env DOCKER_HOST=tcp://127.0.0.1:1 sudo -n /usr/local/sbin/sv-read-docker containers | grep -q postgres && pass 'DOCKER_HOST를 바꿔도 이 장비만' || fail DOCKER_HOST
sudo -u sv-relay sudo -n /opt/saintvision/layout-endpoint x >/dev/null 2>&1; [ $? != 0 ] && pass 'layout-endpoint 인자 거절' || fail 'layout-endpoint 인자'

echo '== 발급 전송 계정'
if [ $SLOT = node1 ]; then id sv-issue >/dev/null 2>&1 && fail '필요 없는 sv-issue가 있음' || pass 'sv-issue 없음'
else for c in '' bash 'sudo -n docker ps' "sudo -n /opt/saintvision/issuance-transfer-$SLOT"; do o=$(r issue sv-issue "$c"); has "무엇을 보내도 정해진 명령만: $c" "$o" "ENTRY issuance-transfer-$SLOT uid=0 args=[]"; hasnt '환경 없음' "$o" SSH_; done
  for c in 'sudo -n /opt/saintvision/renewal-endpoint' "sudo -n /opt/saintvision/issuance-transfer-$SLOT x" 'sudo -n bash -c id' 'docker ps'; do sudo -u sv-issue bash -c "$c" >/dev/null 2>&1; [ $? != 0 ] && pass "sv-issue 불가: $c" || fail "sv-issue 가능: $c"; done
  has '중계 열쇠로 sv-issue 거절' "$(r relay sv-issue x)" 'Permission denied'; fi

echo '== 끊기'
has '사용자 열쇠 없이는 cut 거절' "$(acc cut)" '사용자 전용 열쇠'
has '사용자 열쇠' "$(r owner owner 'echo IN')" IN
ssh -F none -i $K/agent-old -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null owner@$A 'sleep 300' >/dev/null 2>&1 & held=$!
sudo adduser --quiet --disabled-password --gecos '' bystander; sudo install -d -o bystander -g bystander -m 700 /home/bystander/.ssh; sudo install -o bystander -g bystander -m 600 $K/other.pub /home/bystander/.ssh/authorized_keys
ssh -F none -i $K/other -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null bystander@$A 'sleep 300' >/dev/null 2>&1 & by=$!; sleep 2
before=$(AK); o=$(echo NO | own "bash $D/sv-access.sh cut"); has 'CLOSE가 아니면 접속을 닫지 않음' "$o" '접속이 열려 있습니다'; kill -0 $held 2>/dev/null && pass '열린 접속 그대로' || fail '열린 접속이 닫힘'
has '그래도 옛 열쇠는 거절' "$(r agent-old owner id)" 'Permission denied'
o=$(echo 'NO KEYS YET' | own "bash $D/sv-access.sh restore"); has restore "$o" RESTORED; is '되돌린 열쇠 목록이 원래와 같음' "$(AK)" "$before"; has '되돌린 뒤 옛 열쇠 됨' "$(r agent-old owner 'echo BACK')" BACK
o=$(echo CLOSE | own "bash $D/sv-access.sh cut"); has '다시 cut' "$o" 'NO SSH SESSION'; sleep 1
kill -0 $held 2>/dev/null && fail '옛 접속이 남음' || pass '옛 접속이 닫힘'; kill -0 $by 2>/dev/null && pass '다른 사람의 접속은 그대로' || fail '다른 사람의 접속을 끊음'; kill $by 2>/dev/null
is '옛 열쇠가 목록에 없음' "$(sudo grep -cF "$(cut -d' ' -f2 $K/agent-old.pub)" $HOMEDIR/.ssh/authorized_keys)" 0
has '옛 열쇠 거절' "$(r agent-old owner id)" 'Permission denied'; has '다른 열쇠 그대로' "$(r other owner 'echo OK1')" OK1; has '사용자 열쇠 그대로' "$(r owner owner 'echo OK2')" OK2; has '조회 그대로' "$(r agent-read sv-read host)" NTPSynchronized
has '되풀이 cut 거절' "$(acc cut)" '바꾸지 않았습니다'
sudo rm /etc/sudoers.d/zz-trial
is '비밀번호 로그인과 sudo가 그대로' "$(printf '%s\n' "$PW" | sudo -u nobody su owner -c 'id -un' 2>/dev/null | tail -1):$(sudo -u owner bash -c "sudo -k; printf '%s\n' '$PW' | sudo -S -p '' id -u" 2>/dev/null)" 'owner:0'
echo 'owner ALL=(ALL) NOPASSWD: ALL' | sudo tee /etc/sudoers.d/zz-trial >/dev/null

echo '== 키가 생긴 뒤, 제한, 조용한지, 지우기'
sudo mkdir -p /srv/saintvision-node/$SLOT/config; sudo touch /srv/saintvision-node/$SLOT/config/node-key.pem; now=$(AK)
has '키가 있으면 restore 거절' "$(echo 'NO KEYS YET' | own "bash $D/sv-access.sh restore")" '이미 키가 있습니다'; is '열쇠 목록 그대로' "$(AK)" "$now"
has limit "$(acc limit)" 'RENEWAL ONLY'; echo '== 갱신 창'
P=/etc/saintvision/renewal-relay; W=/etc/saintvision/sv-renewal-window; O=$(printf 'b%.0s' {1..64}); go="$E worker $SLOT $H install $N"
has '열기 전에는 거절' "$(r relay sv-relay "$go")" 'refused: closed'
has '계획이 없으면 열지 않음' "$(acc open $H)" '중단'
for a in install finalize; do for x in node1 node2 node3 node4 node5; do for q in worker issue; do [ $q = issue ] && [ $SLOT != node3 ] && continue; [ $q = worker ] && [ $x != $SLOT ] && continue
  sudo install -d -m 700 $P/$H/$a/$x/$q; echo "{\"node\":\"$N\"}" | sudo tee $P/$H/$a/$x/$q/plan.json >/dev/null; done; done; done
sudo mkdir -m 700 $P/$O; has '지난 계획이 있으면 열지 않음' "$(acc open $H)" '지난 갱신의 계획'; has '여전히 거절' "$(r relay sv-relay "$go")" 'refused: closed'; sudo rmdir $P/$O
has '열기' "$(acc open $H)" "OPEN $SLOT"
o=$(r relay sv-relay "$go"); has '열린 묶음은 됨' "$o" "ENTRY renewal-endpoint uid=0 args=[worker $SLOT $H install $N]"; hasnt '갱신에 환경 없음' "$o" SSH_
has '다른 묶음은 거절' "$(r relay sv-relay "$E worker $SLOT $O install $N")" 'refused: closed'
if [ $SLOT = node3 ]; then for x in issue begin check; do has "$x" "$(r relay sv-relay "$E $x node5 $H install $N")" "args=[$x node5"; done; fi
for c in "sv-finish $H x" "sv-finish" "sv-finish $H;id" "sv-finish ../$H" "$E finish $H"; do is "finish 거절: $c" "$(r relay sv-relay "$c")" refused; done
has '마감 전에는 치우지 않음' "$(r relay sv-relay "sv-finish $H")" unconfirmed; sudo test -d $P/$H && pass '계획 그대로' || fail '계획이 사라짐'
sudo sed -i "s/ [0-9]\{10\} / $(( $(date +%s) - 1 )) /" $W; has '기한이 지나면 거절' "$(r relay sv-relay "$go")" 'refused: closed'
sudo sed -i "s/ [0-9]\{10\} / $(( $(date +%s) + 99999 )) /" $W; has '4시간보다 긴 기한 거절' "$(r relay sv-relay "$go")" 'refused: closed'
sudo chmod 666 $W; has '권한이 다르면 거절' "$(r relay sv-relay "$go")" 'refused: closed'; sudo chmod 400 $W; has '다시 열기' "$(acc open $H)" OPEN
for a in install finalize; do echo x | sudo tee $P/$H/$a/$SLOT/worker/completed >/dev/null; done
if [ $SLOT = node3 ]; then has '서버가 확인하지 못하면 치우지 않음' "$(r relay sv-relay "sv-finish $H")" unconfirmed; sudo cp /opt/saintvision/renewal-endpoint /tmp/keep; printf '#!/bin/bash\necho verified\n' | sudo tee /opt/saintvision/renewal-endpoint >/dev/null; fi
sudo touch $P/$H/install/$SLOT/worker/lock; sudo flock $P/$H/install/$SLOT/worker/lock sleep 4 & sleep 1; has '도는 중이면 치우지 않음' "$(r relay sv-relay "sv-finish $H")" busy; sleep 4
is '마감 뒤 치움' "$(r relay sv-relay "sv-finish $H")" archived; is '되풀이해도 같음' "$(r relay sv-relay "sv-finish $H")" archived
sudo test ! -e $P/$H && sudo test ! -e $W && sudo test -s /var/lib/sv-renewal-archive/$H/install/$SLOT/worker/plan.json && pass '보관됨' || fail '보관되지 않음'
has '치운 뒤 거절' "$(r relay sv-relay "$go")" 'refused: closed'; [ ! -e /tmp/keep ] || sudo cp /tmp/keep /opt/saintvision/renewal-endpoint
for a in "worker $SLOT $H install $N" "finish $H"; do sudo -u sv-read sudo -n /usr/local/sbin/sv-renewal-window $a >/dev/null 2>&1; [ $? != 0 ] && pass '조회 계정은 갱신 명령 불가' || fail '조회 계정이 갱신 명령 가능'; done
sudo -u sv-relay sudo -n /opt/saintvision/renewal-endpoint x >/dev/null 2>&1; [ $? != 0 ] && pass '제품 명령을 바로 부를 수 없음' || fail '제품 명령을 바로 부름'
hasnt '배치 명령은 닫힘' "$(r relay sv-relay "$L")" ENTRY; hasnt '기동 관문은 닫힘' "$(r relay sv-relay "$G")" ENTRY
sudo systemctl stop apt-daily.timer apt-daily-upgrade.timer fwupd-refresh.timer apt-daily.service apt-daily-upgrade.service fwupd-refresh.service 2>/dev/null
has 'quiet' "$(acc quiet)" 'QUIET OK'
sudo mv /var/lib/sv-renewal-archive/$H $P/; acc open $H >/dev/null; printf '#!/bin/bash\nsleep 30\n' | sudo tee /opt/saintvision/renewal-endpoint >/dev/null
hold(){ ssh -F none -i $K/$1 -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $2@$A "$3" >/dev/null 2>&1 & }
hold relay sv-relay "$E worker $SLOT $H install $N"; p1=$!; sleep 2; has '중계 하나는 허용' "$(acc quiet)" '중계 접속 1개'
hold relay sv-relay "$E worker $SLOT $H install $N"; p2=$!; sleep 2; has '중계 둘은 거절' "$(acc quiet)" 'NOT QUIET'; kill $p1 $p2; sudo pkill -u sv-relay; sleep 1
hold other owner 'sleep 30'; p3=$!; sleep 2; has '다른 접속은 거절' "$(acc quiet)" 'NOT QUIET'; kill $p3
has remove "$(acc remove)" REMOVED; for u in sv-read sv-relay sv-issue; do id $u >/dev/null 2>&1 && fail "$u 남음" || pass "$u 없음"; done
is '설치한 파일 없음' "$(sudo sh -c 'ls /usr/local/bin/sv-* /usr/local/sbin/sv-* /etc/sudoers.d/sv-* 2>/dev/null' | wc -l)" 0
is '지운 뒤 열쇠 목록 그대로' "$(AK)" "$now"
echo "RESULT $SLOT $VERSION_ID ok=$ok bad=$bad"; [ $bad = 0 ]
