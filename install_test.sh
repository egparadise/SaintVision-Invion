#!/bin/bash
# The block that places the fixed commands of the regular renewals, run as it is on a disposable Linux. Only the blanks are filled.
bad=0; ok(){ echo "ok   $1"; }; no(){ bad=$((bad+1)); echo "FAIL $1 | ${2:0:600}"; }
chmod 755 /opt # as on an ordinary Linux; the hosted image leaves it open to everyone
H=/opt/saintvision; PY=$H/venv/bin/python; umask 022
mkdir -p $H/normal/deploy/lan /etc/saintvision/node-transition-approval; chmod 700 /etc/saintvision/node-transition-approval
cp -r product $H/repo; rm -rf $H/repo/.git; mkdir -p $H/repo/fieldtrial; cp step/*.py $H/repo/fieldtrial/; echo 'print("trial")' > $H/repo/fieldtrial/s14.py
cp $H/repo/deploy/lan/worker_leaf_rotation.py $H/normal/deploy/lan/; chown -R root:root $H; chmod -R go-w $H
python3 -m venv --copies $H/venv; $H/venv/bin/pip -q install cryptography==46.0.3 'psycopg[binary]'; chmod -R go-w $H
S14="$(sha256sum < $H/repo/fieldtrial/s14.py | cut -c1-64)"
block(){ # role, tools
  sed -e "s#^ROLE=.*#ROLE='$1'#" -e "s#^TOOLS=.*#TOOLS='$2'#" -e "s#^PY=.*#PY='$PY'#" -e "s#^SSH_USER=.*#SSH_USER='none'#" -e "s#^STATE=.*#STATE='none'#" -e "s/e245f42ec656e30d15a346313ff6b35145ed51aa0e5b888cabd01f2d97ced5cf/$S14/" block_install.sh > /tmp/b.sh; bash /tmp/b.sh 2>&1; }
none(){ [ -z "$(ls $H | grep -E 'renewal-|s14-')" ] && ok "$1: nothing placed" || no "$1: something placed" "$(ls $H)"; }
cp -r $H/repo $H/other; o="$(block s14-install $H/other/tools)"; [[ $o = *'TOOLS나 PY와 다릅니다'* ]] && ok 'another tree refused' || no 'another tree' "$o"; none 'another tree'; rm -rf $H/other
echo '#' >> $H/repo/fieldtrial/renewal_step.py; o="$(block s14-install $H/repo/tools)"; [[ $o = *'승인된 파일과 다릅니다'* ]] && ok 'changed step refused' || no 'changed step' "$o"; none 'changed step'; cp step/renewal_step.py $H/repo/fieldtrial/
chmod 664 $H/repo/fieldtrial/renewal_step.py; o="$(block s14-install $H/repo/tools)"; [[ $o = *'root만 바꿀 수 있는'* ]] && ok 'writable step refused' || no 'writable step' "$o"; none 'writable step'; chmod 644 $H/repo/fieldtrial/renewal_step.py
o="$(block s14-check $H/repo/tools)"; [[ $o = *'LAYOUT_COMMAND_READY s14-check'* && $o = *'종료 코드 0'* && $o != *RENEWAL_COMMANDS* && ! -e $H/renewal-step ]] && ok 'the other role stays as it was' || no 's14-check' "$o"
o="$(block s14-install $H/repo/tools)"; [[ $o = *'RENEWAL_COMMANDS_READY'*'LAYOUT_COMMAND_READY s14-install'*'종료 코드 0'* ]] && ok 'placed' || no 'placed' "$o"
[ "$(stat -c %u:%g:%a $H/renewal-endpoint $H/renewal-step | sort -u)" = 0:0:755 ] && ok 'owned by root' || no owner
for f in renewal-endpoint renewal-step s14-check s14-install; do grep -q ' PYTHONDONTWRITEBYTECODE=1 ' $H/$f && ok "every program $f starts leaves no cache" || no "$f cache" "$(cat $H/$f)"; done
ls /etc/sudoers.d | grep -q saintvision && no 'a sudo rule was added' || ok 'no sudo rule added'
o="$(block s14-install $H/repo/tools)"; [[ $o = *'이미 있습니다'* ]] && ok 'again: refused, nothing replaced' || no again "$o"
B="$(printf 'a%.0s' {1..64})"; N=nod_01ARZ3NDEKTSV4RRFFQ69G5FAV
for c in "renewal-endpoint check node1 $B install $N" "renewal-endpoint roster $B install" "renewal-step begin node1 $B install $N" "renewal-step receipt node1 $B install $N"; do
  o="$(cd /tmp; env FOO=1 $H/$c 2>&1 </dev/null)"; r=$?
  [ $r != 0 ] && [[ $o =~ ^(refused|STOP)\ (ValueError|FileNotFoundError|KeyError) ]] && ok "starts and stops for want of a plan: ${c%% $B*}" || no "$c" "$r $o"; done
$H/renewal-step begin node1 >/dev/null 2>&1; [ $? = 64 ] && ok 'wrong number of arguments refused' || no arguments
echo "RESULT bad=$bad"; exit $bad
