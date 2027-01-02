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
sudo usermod -aG docker owner   # 비밀번호가 필요한 sudo 그룹은 로그인 시험 때 넣는다
echo 'owner ALL=(ALL) NOPASSWD: ALL' | sudo tee /etc/sudoers.d/zz-trial >/dev/null; sudo chmod 440 /etc/sudoers.d/zz-trial
K=$(mktemp -d); for k in agent-old agent-read relay issue owner other; do ssh-keygen -q -t ed25519 -N '' -C $k -f $K/$k; done
sudo cp -r access $D; sudo cp $K/{agent-old,agent-read,relay,issue,owner}.pub $D/
sudo install -d -m 700 $HOMEDIR/.ssh; { printf '# note\n'; cat $K/other.pub $K/agent-old.pub; } | sudo tee $HOMEDIR/.ssh/authorized_keys >/dev/null
sudo chmod 600 $HOMEDIR/.ssh/authorized_keys; sudo chown -R owner:owner $HOMEDIR
# 받는 쪽 대역: 받은 인자와 환경을 그대로 보여 준다
sudo mkdir -p /opt/saintvision
for e in layout-endpoint layout-gate renewal-endpoint s12-observe s12-close first-release-endpoint founding-backup-endpoint renewal-step s14-check s14-install issuance-transfer-node2 issuance-transfer-node3; do
  printf '#!/bin/bash\necho "ENTRY %s uid=$(id -u) args=[$*]"; env | sort\n' $e | sudo tee /opt/saintvision/$e >/dev/null; done; sudo chmod 755 /opt/saintvision/*
sudo setfacl -b -k /opt 2>/dev/null; sudo setfacl -R -b -k /opt/saintvision 2>/dev/null; sudo chown root:root /opt /opt/saintvision; sudo chmod 0755 /opt /opt/saintvision   # 실제 PC의 설치 블록은 아무나 쓸 수 있는 /opt를 거절한다
sudo cp -r product /opt/saintvision/repo; sudo mkdir -p /opt/saintvision/repo/fieldtrial; sudo cp step/*.py /opt/saintvision/repo/fieldtrial/; sudo chown -R root:root /opt/saintvision/repo; sudo chmod -R go-w /opt/saintvision/repo
sudo python3 -m venv /opt/saintvision/venv; sudo /opt/saintvision/venv/bin/pip -q install 'cryptography==46.0.3' 'psycopg[binary]' || echo 'FAIL pip'
FX=/tmp/fx; PYTHONPATH=product/tools:product/deploy/lan:product/services/control-plane/src:product/services/control-plane /opt/saintvision/venv/bin/python -B fixture.py $FX $SLOT || { echo 'FAIL fixture'; exit 1; }
sudo cp $FX/trust/bootstrap.* $D/; sudo chown owner: $D/*
docker run -d --name saintvision-postgres -e POSTGRES_PASSWORD=TOPSECRET postgres:16 >/dev/null
own(){ sudo -u owner -H env -u SSH_CONNECTION bash -c "cd; $1" 2>&1; }
acc(){ own "bash $D/sv-access.sh $*"; }
s(){ local k=$1 u=$2; shift 2; timeout 25 ssh -F none -i $K/$k -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR "$@" 2>&1 </dev/null; }
r(){ local k=$1 u=$2 c=$3; s $k $u $u@$A "$c"; }
AK(){ sudo sha256sum $HOMEDIR/.ssh/authorized_keys | cut -c1-64; }

echo '== 준비와 순서'
before=$(AK)
echo 'owner ALL=(ALL' | sudo tee /etc/sudoers.d/zz-bad >/dev/null; sudo chmod 440 /etc/sudoers.d/zz-bad; has '기존 sudo 설정이 틀리면 시작 안 함' "$(acc create $SLOT $A)" '지금 있는 sudo 설정'; sudo rm /etc/sudoers.d/zz-bad; sudo find /etc/sudoers.d -type f -exec chmod 440 {} +
has 'check' "$(acc check $A)" 'CHECK OK'
is 'check는 아무것도 바꾸지 않음' "$(AK)" "$before"
has '이른 cut 거절' "$(acc cut)" '들어와 본 기록이 없습니다'
is '이른 cut은 열쇠를 바꾸지 않음' "$(AK)" "$before"
has 'SSH 창에서 create 거절' "$(r agent-old owner "bash $D/sv-access.sh create $SLOT $A")" 'SSH 창입니다'
has 'SSH 표시를 지워도 거절' "$(r agent-old owner "env -u SSH_CONNECTION bash $D/sv-access.sh create $SLOT $A")" 'SSH에서 시작한 창'
own "echo '# x' >> $D/sv-read-gate" ; has '바뀐 파일 거절' "$(acc create $SLOT $A)" '승인된 것과 다릅니다'; sudo cp access/sv-read-gate $D/; sudo chown owner: $D/sv-read-gate
has 'create' "$(acc create $SLOT $A)" 'ACCOUNTS OK'
id sv-relay >/dev/null 2>&1 || { echo 'RESULT 준비 실패'; exit 1; }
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

. ./boundary_test.sh

echo '== 중계 계정'
H=$(printf 'a%.0s' {1..64}); N=nod_01ARZ3NDEKTSV4RRFFQ69G5FAV; E='sudo -n /opt/saintvision/renewal-endpoint'; L='sudo -n /opt/saintvision/layout-endpoint'; G='sudo -n /opt/saintvision/layout-gate'; S=sudo\ -n\ /opt/saintvision/s12; F='sudo -n /opt/saintvision/first-release-endpoint'
has 'layout-endpoint' "$(r relay sv-relay "$L")" 'ENTRY layout-endpoint uid=0 args=[]'
has 's12-observe' "$(r relay sv-relay "$S-observe")" 'ENTRY s12-observe uid=0 args=[]'
hasnt '창설 전에는 갱신 중계가 닫힘' "$(r relay sv-relay "$E worker $SLOT $H install $N")" ENTRY
BK='sudo -n /opt/saintvision/founding-backup-endpoint'
for x in config state; do has "백업 보내기 $x" "$(r relay sv-relay "$BK send $H $SLOT $x")" "ENTRY founding-backup-endpoint uid=0 args=[send $H $SLOT $x]"; done
hasnt '백업에 환경 없음' "$(r relay sv-relay "$BK send $H $SLOT config")" SSH_
no=("$BK recipient" "$BK create-identity" "$BK send $H node5 config" "$BK send $H $SLOT all" "$BK send $H $SLOT config x" "$BK send $H $SLOT config;id" "$BK send ${H}a $SLOT config" "$BK receive $H node5 db" "$BK draft $H $SLOT db" "$BK finish $H node5 all")
if [ $SLOT = node3 ]; then has '백업 보내기 db' "$(r relay sv-relay "$BK send $H node3 db")" "args=[send $H node3 db]"; else no+=("$BK send $H node3 db" "$BK send $H $SLOT db"); fi
bk=("receive $H node1 config" "receive $H node5 state" "receive $H node3 db" "draft $H node4 all" "finish $H node4 all")
if [ $SLOT = node4 ]; then for x in "${bk[@]}"; do has "백업 $x" "$(r relay sv-relay "$BK $x")" "args=[$x]"; done; else for x in "${bk[@]}"; do no+=("$BK $x"); done; fi
for x in recipient create-identity "send $H node3 all" "send $H node1 db" 'send x node1 config'; do sudo -u sv-relay sudo -n /usr/local/sbin/sv-founding-backup $x >/dev/null 2>&1; [ $? = 64 ] && pass "백업 sudo 인자 거절: ${x:0:16}" || fail "백업 sudo 인자: $x"; done
sudo -u sv-relay sudo -n /opt/saintvision/founding-backup-endpoint recipient >/dev/null 2>&1; [ $? != 0 ] && pass '백업 제품 명령을 바로 부를 수 없음' || fail '백업 제품 명령을 바로 부름'
# 64MB를 실제 접속으로 보내고 받아 글자 하나도 바뀌지 않는지 본다
sudo cp /opt/saintvision/founding-backup-endpoint /tmp/bkkeep; head -c 67108864 /dev/urandom > /tmp/blob; sudo chmod 644 /tmp/blob; printf '#!/bin/bash\n[ $1 = send ] && exec cat /tmp/blob\nexec sha256sum\n' | sudo tee /opt/saintvision/founding-backup-endpoint >/dev/null
raw(){ timeout 60 ssh -F none -i $K/relay -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR sv-relay@$A "$1"; }
want=$(sha256sum < /tmp/blob); is '백업 보내기: 그대로 나옴' "$(raw "$BK send $H $SLOT state" </dev/null | sha256sum)" "$want"
[ $SLOT != node4 ] || is '백업 보내고 받기: 그대로 들어감' "$(raw "$BK send $H node4 state" </dev/null | raw "$BK receive $H node4 state")" "$want"
sudo cp /tmp/bkkeep /opt/saintvision/founding-backup-endpoint; rm -f /tmp/blob
no+=("$S-observe close" "$F fetch ${H}a" "$F fetch" "$F remove $H" "$F fetch $H;id" "$E worker node5 $H install $N" "$L x" "$L;id" "$L && id" "$E worker $SLOT $H install $N;id" "$E worker $SLOT $H install $N"$'\n'id "$E worker $SLOT ${H}a install $N" "$E worker $SLOT $H remove $N" "$E worker $SLOT $H install nod_x" "$E worker $SLOT \$(id) install $N" "$E hold $SLOT $H install $N" "sudo -n -E ${L#sudo -n }" "sudo -n LD_PRELOAD=/tmp/x ${L#sudo -n }" "LD_PRELOAD=/tmp/x $L" 'sudo -n docker ps' 'docker ps' 'sudo -n bash' bash '' 'sftp' 'scp -f /etc/passwd' "$E --help" 'sudo -n /opt/saintvision/issuance-transfer-node2')
if [ $SLOT = node4 ]; then hasnt "첫 마감은 limit 전에 닫힘" "$(r relay sv-relay "$F fetch $H")" ENTRY; else no+=("$F fetch $H" "$F return $H"); fi
[ $SLOT = node1 ] && no+=("$E worker node4 $H install $N") || no+=("$E worker node1 $H install $N")
if [ $SLOT = node3 ]; then
  has gate "$(r relay sv-relay "$G")" 'ENTRY layout-gate uid=0'; o=$(r relay sv-relay '/usr/bin/date +%s%N'); [[ $o =~ ^[0-9]{19}$ ]] && pass 시각 || fail 시각 "$o"
  has 's12-close' "$(r relay sv-relay "$S-close")" 'ENTRY s12-close uid=0 args=[]'; no+=("$S-close x" "$G x" '/usr/bin/date' '/usr/bin/date -s 2020-01-01' '/usr/bin/date +%s%N;id')
else no+=("$S-close" "$G" '/usr/bin/date +%s%N' "$E issue $SLOT $H install $N" "$E begin $SLOT $H install $N" "$E check $SLOT $H install $N"); fi
for c in "${no[@]}"; do o=$(r relay sv-relay "$c"); is "중계 거절: ${c//$'\n'/\\n}" "$?:$o" '64:refused'; done

echo '== 환경 끼워 넣기'
envs='-oSetEnv=LC_EVIL=BAD1 LC_ALL=BAD2 BASH_ENV=/tmp/evil PATH=/tmp/evil LD_PRELOAD=/tmp/e.so SSH_ORIGINAL_COMMAND=bash DOCKER_HOST=tcp://bad'
o=$(s relay sv-relay "$envs" sv-relay@$A "$L" | grep -v setlocale); has '환경이 있어도 정해진 명령만' "$o" 'ENTRY layout-endpoint uid=0'; for x in BAD1 BAD2 /tmp/evil LD_PRELOAD tcp://bad; do hasnt "환경이 넘어가지 않음: $x" "$o" "$x"; done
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
if [[ $SLOT =~ ^node[14]$ ]]; then id sv-issue >/dev/null 2>&1 && fail '필요 없는 sv-issue가 있음' || pass 'sv-issue 없음'
else for c in '' bash 'sudo -n docker ps' "sudo -n /opt/saintvision/issuance-transfer-$SLOT"; do o=$(r issue sv-issue "$c"); has "무엇을 보내도 정해진 명령만: $c" "$o" "ENTRY issuance-transfer-$SLOT uid=0 args=[]"; hasnt '환경 없음' "$o" SSH_; done
  for c in 'sudo -n /opt/saintvision/renewal-endpoint' "sudo -n /opt/saintvision/issuance-transfer-$SLOT x" 'sudo -n bash -c id' 'docker ps'; do sudo -u sv-issue bash -c "$c" >/dev/null 2>&1; [ $? != 0 ] && pass "sv-issue 불가: $c" || fail "sv-issue 가능: $c"; done
  has '중계 열쇠로 sv-issue 거절' "$(r relay sv-issue x)" 'Permission denied'; fi

# Separate intentional denials from the cut/restore checks on the same disposable host.
# Keep sshd defaults and every first response. Do not retry a failed check.
echo '== SSH test group interval 25s'
sleep 25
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
sudo rm /etc/sudoers.d/zz-trial; sudo usermod -aG sudo owner
is '비밀번호 로그인과 sudo가 그대로' "$(printf '%s\n' "$PW" | sudo -u nobody su owner -c 'id -un' 2>/dev/null | tail -1):$(sudo -u owner bash -c "sudo -k; printf '%s\n' '$PW' | sudo -S -p '' id -u" 2>/dev/null)" 'owner:0'
sudo gpasswd -d owner sudo >/dev/null; echo 'owner ALL=(ALL) NOPASSWD: ALL' | sudo tee /etc/sudoers.d/zz-trial >/dev/null; sudo chmod 440 /etc/sudoers.d/zz-trial

echo '== 키가 생긴 뒤, 제한, 조용한지, 지우기'
sudo mkdir -p /srv/saintvision-node/$SLOT/config; sudo touch /srv/saintvision-node/$SLOT/config/node-key.pem; now=$(AK)
has '키가 있으면 restore 거절' "$(echo 'NO KEYS YET' | own "bash $D/sv-access.sh restore")" '이미 키가 있습니다'; is '열쇠 목록 그대로' "$(AK)" "$now"
sudo cp $FX/trust/* $D/; sudo chown owner: $D/*
acq(){ echo "$1" | own "bash $D/sv-access.sh ${*:2}"; }
has '값을 확인하지 않으면 limit 안 함' "$(acq NO limit)" '바꾸지 않았습니다'; has '그동안 배치 명령은 그대로' "$(r relay sv-relay "$L")" ENTRY
own "cp $D/ca.pem /tmp/ca.keep; echo '-----BEGIN PRIVATE KEY-----' >> $D/ca.pem" ; has '개인키가 섞이면 거절' "$(acq SAME limit)" '개인키가 들어 있습니다'; own "cp /tmp/ca.keep $D/ca.pem"
has limit "$(acq SAME limit)" 'RENEWAL ONLY'; echo '== 갱신 창과 갱신 확인서'
if [ $SLOT = node3 ]; then sudo install -d -m 700 /etc/saintvision/trial-state /etc/saintvision/node-transition-approval; echo /etc/saintvision/trial-state | sudo tee /etc/saintvision/node-transition-approval/layout-state >/dev/null; echo '{"nodes":[]}' | sudo tee /etc/saintvision/trial-state/private-state.json >/dev/null; fi   # 창설한 제어 서버에는 늘 있다
P=/etc/saintvision/renewal-relay; W=/etc/saintvision/sv-renewal-window; AR=/var/lib/sv-renewal-archive; sudo install -d -m 700 $P
N=nod_$(printf "${SLOT#node}%.0s" {1..26})
hash(){ awk -v c="$1" '$1==c{print $2}' $FX/cases.txt; }
lay(){ H=$(hash $1); sudo cp -r $FX/plans/$1/$H $P/; sudo chown -R root:root $P; sudo chmod -R go-rwx $P; go="$E worker $SLOT $H install $N"; fin="$E worker $SLOT $H finalize $N"; [ $SLOT != node3 ] || journal; }
# 제어 서버가 지금 진행 중인 갱신. 명단을 읽는 명령이 이탈이 있는지 먼저 여기서 본다
journal(){ printf '{"batchDigest":"%s","bundlePath":"%s","phase":"staging","stagedNodeIds":[]}' "$H" "$P/$H/approval" | sudo tee /etc/saintvision/trial-state/leaf-rotation-batch.json >/dev/null; sudo chmod 600 /etc/saintvision/trial-state/leaf-rotation-batch.json; }
wipe(){ sudo find $P -mindepth 1 -delete; sudo rm -f $W; }
force(){ printf '%s %s %s\n' $H $SLOT 00000000-0000-4000-8000-000000000000 | sudo tee $W >/dev/null; sudo chmod 400 $W; }   # 창이 잘못 열려 있더라도 확인서가 막는지 본다
lay good; has '열기 전에는 거절' "$(r relay sv-relay "$go")" 'refused: closed'
for c in stranger no-confirmation no-result other-signer other-confirmation other-result other-tenant other-epoch two-person other-bundle other-leaf other-address other-channel other-policy other-batch-id longer-overlap missing-node late-batch all-over; do
  wipe; lay $c; has "열지 않음: $c" "$(acc open $H)" '열지 않았습니다'; sudo test ! -e $W && pass "창 없음: $c" || fail "창이 생김: $c"
  force; has "명령도 거절: $c" "$(r relay sv-relay "$go")" 'refused: approval'; has "마감도 거절: $c" "$(r relay sv-relay "$fin")" 'refused: approval'; done
wipe; lay install-over; has '요청 기한이 지나면 열지 않음' "$(acc open $H)" '열지 않았습니다'; force
has '요청 기한이 지나면 설치 거절' "$(r relay sv-relay "$go")" 'refused: approval: approval expired'; has '겹침 기한 안의 마감은 됨' "$(r relay sv-relay "$fin")" 'ENTRY renewal-endpoint'
T='sudo -n /opt/saintvision/renewal-step'; has '그때 설치 허가를 놓는 것도 거절' "$(r relay sv-relay "$T put $SLOT $H install $N")" 'approval expired'
for x in receipt floor; do has "제때 끝난 설치의 $x 는 됨" "$(r relay sv-relay "$T $x $SLOT $H install $N")" "args=[$x $SLOT $H install $N]"; done
if [ $SLOT = node3 ]; then has '그때 허가를 읽는 것은 거절' "$(r relay sv-relay "$T get $SLOT $H install $N")" 'approval expired'; for x in begin issue; do has "그때 $x 거절" "$(r relay sv-relay "$E $x $SLOT $H install $N")" 'approval expired'; done
  has '제때 끝난 설치의 확인은 됨' "$(r relay sv-relay "$E check $SLOT $H install $N")" ENTRY; for x in stage verify; do has "제때 끝난 설치의 $x 는 됨" "$(r relay sv-relay "$T $x $SLOT $H install $N")" "args=[$x $SLOT"; done; fi
wipe; has '계획이 없으면 열지 않음' "$(acc open $(hash good))" '중단'
lay next; lay good; has '지난 계획이 있으면 열지 않음' "$(acc open $H)" '지난 갱신의 계획'; has '여전히 거절' "$(r relay sv-relay "$go")" 'refused: closed'; sudo rm -r $P/$(hash next)
has '열기' "$(acc open $H)" "OPEN $SLOT"
t0=$(date +%s%N); o=$(r relay sv-relay "$go"); echo "     확인을 포함한 접속 $(( ($(date +%s%N)-t0)/1000000 ))ms"
has '맞는 확인서는 됨' "$o" "ENTRY renewal-endpoint uid=0 args=[worker $SLOT $H install $N]"; hasnt '갱신에 환경 없음' "$o" SSH_; has '마감도 됨' "$(r relay sv-relay "$fin")" ENTRY
has '다른 묶음은 거절' "$(r relay sv-relay "$E worker $SLOT $(hash next) install $N")" 'refused: closed'
has '다른 노드는 거절' "$(r relay sv-relay "$E worker $SLOT $H install nod_$(printf '7%.0s' {1..26})")" 'refused: approval: wrong slot'
if [ $SLOT = node3 ]; then n5=nod_$(printf '5%.0s' {1..26}); for x in issue begin check; do e=renewal-endpoint; [ $x != begin ] || e=renewal-step; for a in install finalize; do has "$x $a" "$(r relay sv-relay "$E $x node5 $H $a $n5")" "ENTRY $e uid=0 args=[$x node5"; done; has "$x 다른 노드 거절" "$(r relay sv-relay "$E $x node4 $H install $n5")" 'refused: approval'; done; fi
sudo mv $P/$H/approval/confirmation.json /tmp/cf; has '확인서를 빼면 바로 거절' "$(r relay sv-relay "$go")" 'refused: approval'; sudo mv /tmp/cf $P/$H/approval/confirmation.json
sudo chmod 666 $P/$H/approval/confirmation.json; has '확인서를 누구나 고칠 수 있으면 거절' "$(r relay sv-relay "$go")" 'refused: approval'; sudo chmod 600 $P/$H/approval/confirmation.json
sudo mv /etc/saintvision/sv-approval/issuance/bootstrap.pub /tmp/bp; has '고정한 공개키가 없으면 거절' "$(r relay sv-relay "$go")" 'refused: approval'; sudo mv /tmp/bp /etc/saintvision/sv-approval/issuance/bootstrap.pub
sudo chmod 666 $W; has '창의 권한이 다르면 거절' "$(r relay sv-relay "$go")" 'refused: closed'; sudo chmod 400 $W
T='sudo -n /opt/saintvision/renewal-step'
for a in install finalize; do has "허가 파일 놓기 $a" "$(r relay sv-relay "$T put $SLOT $H $a $N")" "ENTRY renewal-step uid=0 args=[put $SLOT $H $a $N]"; done
has '다른 노드의 허가 파일은 거절' "$(r relay sv-relay "$T put $SLOT $H install nod_$(printf '7%.0s' {1..26})")" 'refused: approval'
has '다른 묶음의 허가 파일은 거절' "$(r relay sv-relay "$T put $SLOT $(hash next) install $N")" 'refused: closed'
if [ $SLOT = node3 ]; then has '제어 서버에서 허가 파일 읽기' "$(r relay sv-relay "$T get $SLOT $H install $N")" "ENTRY renewal-step uid=0 args=[get $SLOT $H install $N]"; has "서명 장비 노드의 허가 파일도 읽기" "$(r relay sv-relay "$T get node5 $H finalize $n5")" "args=[get node5 $H finalize $n5]"; has "자리와 노드가 다르면 읽기 거절" "$(r relay sv-relay "$T get node5 $H install $N")" "refused: approval"; else is '제어 서버가 아니면 읽기 거절' "$(r relay sv-relay "$T get $SLOT $H install $N")" refused; fi
for c in "$T put node5 $H install $N" "$T get node6 $H install $N" "$T put $SLOT $H install $N x" "$T put $SLOT $H begin $N" "$T put $SLOT $H install $N;id" "$T"; do is "거절: $c" "$(r relay sv-relay "$c")" refused; done
for a in install finalize; do for x in receipt floor; do has "$x $a" "$(r relay sv-relay "$T $x $SLOT $H $a $N")" "ENTRY renewal-step uid=0 args=[$x $SLOT $H $a $N]"; done; done
for x in receipt floor; do is "다른 자리의 $x 거절" "$(r relay sv-relay "$T $x node5 $H install nod_$(printf '5%.0s' {1..26})")" refused; has "다른 노드의 $x 거절" "$(r relay sv-relay "$T $x $SLOT $H install nod_$(printf '7%.0s' {1..26})")" 'refused: approval'; done
if [ $SLOT = node3 ]; then for x in stage verify; do for a in install finalize; do has "$x $a" "$(r relay sv-relay "$T $x node5 $H $a $n5")" "args=[$x node5 $H $a $n5]"; done; has "$x 자리와 노드가 다르면 거절" "$(r relay sv-relay "$T $x node5 $H install $N")" 'refused: approval'; done
  sudo cp /opt/saintvision/renewal-step /tmp/keep-step; printf '#!/bin/bash\necho "$1"; flock -n /run/sv-round.lock echo FREE || echo HELD; while read -r l; do echo "got $l"; done\n' | sudo tee /opt/saintvision/renewal-step >/dev/null
  talk(){ printf 'a\nb\n' | timeout 25 ssh -F none -i $K/relay -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR sv-relay@$A "$T $1 node5 $H install $n5" 2>&1 | tr '\n' ' '; }
  is 'verify는 주고받는 동안 잠금을 쥐지 않음' "$(talk verify)" 'verify FREE got a got b '; is 'stage는 잠금을 쥠' "$(talk stage)" 'stage HELD got a got b '; sudo cp /tmp/keep-step /opt/saintvision/renewal-step
  sudo touch $P/$H/install/node5/issue/step.lock; sudo flock $P/$H/install/node5/issue/step.lock sleep 4 & sleep 1; has 'verify가 도는 중이면 중단 정리도 기다림' "$(acc pause $H)" busy; wait %% 2>/dev/null
else for x in stage verify; do is "제어 서버가 아니면 $x 거절" "$(r relay sv-relay "$T $x $SLOT $H install $N")" refused; done; fi
held(){ sudo flock /run/sv-round.lock sleep $1 & sleep 1; }
held 4; has '놓는 중이면 기다렸다가 중단함' "$(acc pause $H)" paused; wait %% 2>/dev/null; has '중단 뒤 허가 파일도 거절' "$(r relay sv-relay "$T put $SLOT $H install $N")" 'refused: closed'
held 4; has '여는 것도 기다렸다가 함' "$(acc open $H)" "OPEN $SLOT"; wait %% 2>/dev/null
held 26; o="$(acc pause $H)"; has '중단하지 못하면 사용자에게 알림' "$o" '아직 중단되지 않았습니다'; hasnt '중단했다고 하지 않음' "$o" paused; sudo test -e $W && pass '창은 그대로' || fail '창이 사라짐'; wait %% 2>/dev/null
for c in "sv-finish $H x" "sv-finish" "sv-finish $H;id" "sv-finish ../$H" "$E finish $H" "$E pause $H" "$E open $H"; do is "거절: $c" "$(r relay sv-relay "$c")" refused; done
has '마감 전에는 치우지 않음' "$(r relay sv-relay "sv-finish $H")" unconfirmed; sudo test -d $P/$H && pass '계획 그대로' || fail '계획이 사라짐'
busy(){ sudo touch $P/$H/install/$SLOT/worker/lock; sudo flock $P/$H/install/$SLOT/worker/lock sleep 4 & sleep 1; }
busy; has '도는 중이면 중단 정리도 기다림' "$(acc pause $H)" busy; wait %% 2>/dev/null
has '중단' "$(acc pause $H)" paused; sudo test ! -e $P/$H && sudo test ! -e $W && sudo test -s $AR/paused/$H/approval/confirmation.json && pass '계획과 확인서를 함께 치움' || fail '중단 정리'; has '중단 뒤 거절' "$(r relay sv-relay "$go")" 'refused: closed'
has '기한 안에는 다시 엶' "$(acc open $H)" "OPEN $SLOT"; has '다시 됨' "$(r relay sv-relay "$go")" ENTRY
for a in install finalize; do echo x | sudo tee $P/$H/$a/$SLOT/worker/completed >/dev/null; done
if [ $SLOT = node3 ]; then has '서버가 확인하지 못하면 치우지 않음' "$(r relay sv-relay "sv-finish $H")" unconfirmed; sudo cp /opt/saintvision/renewal-endpoint /tmp/keep; printf '#!/bin/bash\necho verified\n' | sudo tee /opt/saintvision/renewal-endpoint >/dev/null; fi
busy; has '도는 중이면 치우지 않음' "$(r relay sv-relay "sv-finish $H")" busy; wait %% 2>/dev/null
is '마감 뒤 치움' "$(r relay sv-relay "sv-finish $H")" archived; is '되풀이해도 같음' "$(r relay sv-relay "sv-finish $H")" archived
sudo test ! -e $P/$H && sudo test ! -e $W && sudo test -s $AR/$H/approval/confirmation.json && pass '보관됨' || fail '보관되지 않음'
sudo mv $AR/$H $P/; is '옮기다 끊겨도 이어서 치움' "$(r relay sv-relay "sv-finish $H")" archived
has '치운 뒤 거절' "$(r relay sv-relay "$go")" 'refused: closed'; has '끝난 묶음은 다시 열지 않음' "$(acc open $H)" '이미 끝난 갱신'
lay same-confirmation-again; has '끝난 확인서로 다른 묶음을 열지 않음' "$(acc open $H)" '이미 끝났습니다'; has '그 묶음도 거절' "$(r relay sv-relay "$go")" 'refused: closed'; wipe; [ ! -e /tmp/keep ] || sudo cp /tmp/keep /opt/saintvision/renewal-endpoint
echo '== 네 대 갱신과 늦은 마감'
sudo cp /opt/saintvision/renewal-endpoint /tmp/echo-endpoint
printf '#!/bin/bash\nif [ "$1" = roster ]; then [ -e /tmp/ledger/$3 ] && exec cat /tmp/ledger/$3; exit 1; fi\nexec /tmp/echo-endpoint "$@"\n' | sudo tee /opt/saintvision/renewal-endpoint >/dev/null; sudo chmod 755 /opt/saintvision/renewal-endpoint /tmp/echo-endpoint
led(){ sudo rm -rf /tmp/ledger; [ -z "$1" ] || { sudo cp -r $FX/roster/$1 /tmp/ledger; sudo chown -R root:root /tmp/ledger; }; }
ro(){ r relay sv-relay "$E roster $H $1"; }
lay four; led four
if [ $SLOT = node3 ]; then
  n4=nod_$(printf '4%.0s' {1..26}); n5=nod_$(printf '5%.0s' {1..26})
  has '명단 조회도 열기 전에는 거절' "$(ro install)" 'refused: closed'
  led four-open; has '다른 묶음의 명단이면 열지 않음' "$(acc open $H)" '열지 않았습니다'
  led ''; has '원장이 답하지 않으면 열지 않음' "$(acc open $H)" '열지 않았습니다'
  lay four-open; sudo rm -r $P/$(hash four); led four-open; has '이탈이 마감되지 않았으면 열지 않음' "$(acc open $H)" '열지 않았습니다'; wipe; lay four; led four
fi
[ $SLOT != node3 ] || sudo /opt/saintvision/venv/bin/python -B /opt/saintvision/repo/fieldtrial/departure_note.py roster $H install | cut -c1-60
has '네 대: 열기' "$(acc open $H)" "OPEN $SLOT"; has '네 대: 설치' "$(r relay sv-relay "$go")" 'renewal-endpoint uid=0'
if [ $SLOT = node3 ]; then
  is '명단 조회' "$(ro install)" "$(cat $FX/roster/four/install)"; for c in "$E roster $H" "$E roster $H remove" "$E roster $H install x" "$E roster ${H}a install" "$E roster $H install;id"; do is "명단 거절: ${c:40:12}${c: -10}" "$(r relay sv-relay "$c")" refused; done
  has '네 대: begin' "$(r relay sv-relay "$E begin node4 $H install $n4")" 'args=[begin node4'; has '빠진 자리는 begin 거절' "$(r relay sv-relay "$E begin node5 $H install $n5")" 'refused: approval: node left'
  led four-open; has '명단이 바뀌면 begin 거절' "$(r relay sv-relay "$E begin node4 $H install $n4")" 'refused: approval'; led four
  sudo mv /tmp/ledger/install /tmp/ledger-install; has '설치 단계가 지난 뒤에도 다시 엶' "$(acc open $H)" "OPEN $SLOT"; sudo mv /tmp/ledger-install /tmp/ledger/install
else is '명단 조회는 node3만' "$(ro install)" refused; fi
for a in install finalize; do echo x | sudo tee $P/$H/$a/$SLOT/worker/completed >/dev/null; done
if [ $SLOT = node3 ]; then sudo cp /opt/saintvision/renewal-endpoint /tmp/keep4; printf '#!/bin/bash\n[ "$2" != node5 ] || exit 1\necho verified\n' | sudo tee /opt/saintvision/renewal-endpoint >/dev/null; fi
is '네 대: 빠진 노드를 기다리지 않고 치움' "$(r relay sv-relay "sv-finish $H")" archived; [ ! -e /tmp/keep4 ] || sudo cp /tmp/keep4 /opt/saintvision/renewal-endpoint
wipe; lay without-me; led without-me
if [ $SLOT = node3 ]; then has '제어 서버는 자기 노드가 빠져도 열림' "$(acc open $H)" "OPEN $SLOT"; has '그때도 다른 자리를 이끎' "$(r relay sv-relay "$E begin node4 $H install $n4")" 'args=[begin node4'; else has '이탈한 노드의 장비는 열지 않음' "$(acc open $H)" '열지 않았습니다'; force; fi
hasnt '이탈한 노드에는 설치하지 않음' "$(r relay sv-relay "$go")" ENTRY
wipe; lay resume; led resume; has '설치가 끝나지 않았으면 늦게 열지 않음' "$(acc open $H)" '열지 않았습니다'
echo x | sudo tee $P/$H/install/$SLOT/worker/completed >/dev/null; has '요청 기한 뒤 마감만 열기' "$(acc open $H)" "OPEN $SLOT"
has '그때 설치는 거절' "$(r relay sv-relay "$go")" 'approval expired'; has '그때 마감은 됨' "$(r relay sv-relay "$fin")" ENTRY
has '중단' "$(acc pause $H)" paused; has '중단한 뒤 마감만 다시 열기' "$(acc open $H)" "OPEN $SLOT"; has '다시 마감됨' "$(r relay sv-relay "$fin")" ENTRY
wipe; led ''; sudo cp /tmp/echo-endpoint /opt/saintvision/renewal-endpoint
echo '== 첫 갱신'
S14=/etc/saintvision/s14; WR=/srv/trial-worker; sudo install -d -m 700 $S14 $WR
lay1(){ lay $1; sudo rm -rf $P/$H/install $P/$H/finalize $P/$H/public; sudo cp -r $FX/first/$1/$H $S14/; sudo chown -R root:root $S14; sudo chmod -R go-rwx $S14; gi="sudo -n /opt/saintvision/s14-install $SLOT $H $N"; gc="sudo -n /opt/saintvision/s14-check node5 $H nod_$(printf '5%.0s' {1..26})"; }
lay1 first-bad; has '첫 갱신: 다른 제안은 열지 않음' "$(acc open $H)" '열지 않았습니다'; force; has '첫 갱신: 설치도 거절' "$(r relay sv-relay "$gi")" 'refused: approval'; wipe; sudo find $S14 -mindepth 1 -delete
lay1 first; has '첫 갱신: 열기 전에는 거절' "$(r relay sv-relay "$gi")" 'refused: closed'; has '첫 갱신: 열기' "$(acc open $H)" "OPEN $SLOT"
has '첫 갱신: 설치됨' "$(r relay sv-relay "$gi")" "ENTRY s14-install uid=0 args=[$SLOT $H $N]"
if [ $SLOT = node3 ]; then has '첫 갱신: 검사됨' "$(r relay sv-relay "$gc")" 'ENTRY s14-check uid=0 args=[node5'; else is '첫 갱신: 검사는 node3만' "$(r relay sv-relay "$gc")" refused; fi
for c in "$gi x" "$gi;id" "sudo -n /opt/saintvision/s14-install node5 $H $N" "sudo -n /opt/saintvision/s14-install $SLOT $H"; do is "첫 갱신 거절: ${c:30:20}" "$(r relay sv-relay "$c")" refused; done
has '첫 갱신: 정지 중계는 계획이 없어 거절' "$(r relay sv-relay "$go")" 'refused: approval'
has '첫 갱신: 중단' "$(acc pause $H)" paused; sudo test ! -e $S14/$H && pass '첫 갱신 계획도 치움' || fail '첫 갱신 계획이 남음'; has '첫 갱신: 다시 엶' "$(acc open $H)" "OPEN $SLOT"
has '첫 갱신: 마감 전에는 치우지 않음' "$(r relay sv-relay "sv-finish $H")" unconfirmed; echo x | sudo tee $S14/$H/$SLOT/install/installed.json $WR/first-fixed-finalized.json >/dev/null
is '첫 갱신: 마감 뒤 치움' "$(r relay sv-relay "sv-finish $H")" archived; sudo test ! -e $S14/$H && sudo test -s $AR/$H/first/bundle/batch.json && pass '첫 갱신 보관됨' || fail '첫 갱신 보관'
has '첫 갱신: 치운 뒤 거절' "$(r relay sv-relay "$gi")" 'refused: closed'
lay next; has '다음 갱신은 열림' "$(acc open $H)" "OPEN $SLOT"; has '다음 갱신은 됨' "$(r relay sv-relay "$go")" ENTRY
for a in "worker $SLOT $H install $N" "finish $H" "pause $H"; do sudo -u sv-read sudo -n /usr/local/sbin/sv-renewal-window $a >/dev/null 2>&1; [ $? != 0 ] && pass '조회 계정은 갱신 명령 불가' || fail '조회 계정이 갱신 명령 가능'; done
sudo -u sv-relay sudo -n /opt/saintvision/renewal-endpoint x >/dev/null 2>&1; [ $? != 0 ] && pass '제품 명령을 바로 부를 수 없음' || fail '제품 명령을 바로 부름'
if [ $SLOT = node4 ]; then for x in fetch return; do has "첫 마감 $x" "$(r relay sv-relay "$F $x $H")" "ENTRY first-release-endpoint uid=0 args=[$x $H]"; done; else is '첫 마감은 node4만' "$(r relay sv-relay "$F fetch $H")" refused; fi
for x in "send $H $SLOT config" "receive $H node1 config" "draft $H node4 all" "finish $H node4 all"; do hasnt "limit 뒤 백업 닫힘: ${x%% *}" "$(r relay sv-relay "$BK $x")" ENTRY; done
hasnt 's12-observe 닫힘' "$(r relay sv-relay "$S-observe")" ENTRY; hasnt 's12-close 닫힘' "$(r relay sv-relay "$S-close")" ENTRY
hasnt '배치 명령은 닫힘' "$(r relay sv-relay "$L")" ENTRY; hasnt '기동 관문은 닫힘' "$(r relay sv-relay "$G")" ENTRY
has "키 전 멈춤" "$(own "sudo bash $D/sv-keytime.sh hold")" KEY_USE_CLEAR
has 'quiet' "$(acc quiet)" 'KEY_USE_CLEAR'
printf '#!/bin/bash\nsleep 30\n' | sudo tee /opt/saintvision/renewal-endpoint >/dev/null
hold(){ ssh -F none -i $K/$1 -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $2@$A "$3" >/dev/null 2>&1 & }
hold relay sv-relay "$E worker $SLOT $H install $N"; p1=$!; sleep 2; has '중계 하나는 허용' "$(acc quiet)" '중계 접속 1개'
hold relay sv-relay "$E worker $SLOT $H install $N"; p2=$!; sleep 2; has '중계 둘은 거절' "$(acc quiet)" 'NOT CLEAR'; kill $p1 $p2; sudo pkill -u sv-relay; sleep 1
hold other owner 'sleep 30'; p3=$!; sleep 2; has '다른 접속은 거절' "$(acc quiet)" 'NOT CLEAR'; kill $p3
has remove "$(acc remove)" REMOVED; [ ! -e /usr/local/sbin/sv-read-boundary ] && pass "boundary 명령 없음" || fail "boundary 명령 남음"; for u in sv-read sv-relay sv-issue; do id $u >/dev/null 2>&1 && fail "$u 남음" || pass "$u 없음"; done
is '설치한 파일 없음' "$(sudo sh -c 'ls /usr/local/bin/sv-* /usr/local/sbin/sv-* /usr/local/share/sv-* /etc/sudoers.d/sv-* 2>/dev/null' | wc -l)" 0
is '지운 뒤 열쇠 목록 그대로' "$(AK)" "$now"
echo "RESULT $SLOT $VERSION_ID ok=$ok bad=$bad"; [ $bad = 0 ]
