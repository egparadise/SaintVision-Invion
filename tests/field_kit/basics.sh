#!/bin/bash
# Runs as root on a disposable Ubuntu 26.04. Every option the blocks first use after the old servers stop, on the rewritten command and on the GNU one.
set -uo pipefail; [ "$TRIAL" = disposable ] && [ "$(id -u)" = 0 ] || exit 2; unset LC_ALL; BAD=0; W="$(mktemp -d /root/basics.XXXXXX)"; cd "$W"
echo "STAT $(readlink -f "$(command -v stat)") | MV $(readlink -f "$(command -v mv)") | SUDO $(readlink -f "$(command -v sudo)") | VISUDO $(readlink -f "$(command -v visudo)")"
[[ $(readlink -f "$(command -v stat)") = */cargo/* ]] || { echo 'FAIL this system does not use the rewritten commands'; exit 1; }
pair() { local name="$1" code="$2" a b ra rb; rm -rf x y; mkdir x y; b="$(cd y && bash -c "$(sed -E 's/\b(stat|date|sync|install|cp|chown|chmod|mktemp|od|sort|uniq|cut|head|tail|df|ln|rm|mkdir|readlink|realpath|base64|timeout|env|id|fold|ls|nproc|wc|paste|tr|touch|cat|du|sha256sum)@/gnu\1 /g' <<<"$code")" 2>/dev/null)"; rb=$?
  a2="$(cd x && bash -c "$(sed -E 's/\b(stat|date|sync|install|cp|chown|chmod|mktemp|od|sort|uniq|cut|head|tail|df|ln|rm|mkdir|readlink|realpath|base64|timeout|env|id|fold|ls|nproc|wc|paste|tr|touch|cat|du|sha256sum)@/\1 /g' <<<"$code")" 2>"$W/err")"; ra=$?
  if [ "$a2" = "$b" ] && [ $ra = $rb ]; then echo "OK $name rc=$ra"; else echo "FAIL $name new=[$ra:${a2:0:300}] gnu=[$rb:${b:0:300}] $(head -c 200 "$W/err")"; BAD=1; fi; }
# in the code, "name@" is the rewritten command in the first run and the GNU one in the second
pair 'base64 round trip' 'printf "%s" abcdefghijklmnopqrstuvwxyz0123456789abcdefghijklmnopqrstuvwxyz0123456789abcdefghijklmnop | base64@-w0 | tee k; echo; base64@-d <k | sha256sum@; printf "%s" 0123456789012345678901234567890123456789 | base64@-w 16'
pair 'base64 refuses damage' 'printf "ab*cd" | base64@-d >/dev/null; echo $?'
pair 'install with owner and mode' 'echo a >s; install@-d -o root -g 1000 -m 0750 -- d/e; install@-o 1000 -g 1000 -m 0400 -- s d/f; install@-D -m 600 s q/r/t; stat@-c "%u:%g:%a:%h %F" -- d/e d/f q/r/t'
pair 'install many files' 'echo a >s; echo b >t; mkdir z; install@-o root -g root -m 0444 -- s t "z/"; stat@-c "%n %u:%g:%a" z/s z/t'
pair 'reference owner and mode' 'echo a >s; chown@1000:1000 s; chmod@640 s; echo b >t; chown@--reference=s -- t; chmod@--reference=s -- t; stat@-c "%u:%g:%a" t; mkdir -p h/i; chown@-hR 1000:1000 h; stat@-c "%u:%g" h/i'
pair 'copy' 'echo a >s; chmod 640 s; chown 1000:1000 s; cp@-p -- s t; stat@-c "%u:%g:%a" t; ln@-s s l; cp@--no-dereference l m; readlink@m; cp@--no-preserve=mode,ownership s n; stat@-c "%u" n; mkdir v; cp@-R v w; ls@-A'
pair 'mkdir mktemp modes' 'umask 077; mkdir@-m 0700 -- a; mkdir@-m700 b; mkdir@-p c/d; stat@-c %a a b c; t=$(mktemp@-d ./n.XXXXXX); stat@-c "%a %F" "$t"; f=$(mktemp@./.f.XXXXXX); stat@-c "%a" "$f"'
pair 'date forms' 'date@-u -d 2027-01-31T18:00+09:00 +%s; date@-u -d 2027-01-31T09:00:00Z +%s; TZ=Asia/Seoul date@-d @1801386000 +%Y%m%d%H%M%S; date@-u -d "2027-01-03 05:00:00 UTC" +%FT%TZ; date@-u -d "2027-01-03T05:00:00Z + 6 hours" +%s; date@-d 2027-13-45 2>/dev/null; echo $?'
pair 'od forms' 'printf abcdefghijklmnop >s; od@-An -N16 -tx1 s | tr -d " \n"; echo; od@-An -N4 -tu4 s; od@-An -tx1 s'
pair 'cut fold head tail wc paste' 'printf "a:b:c:/home/q:/bin/bash\n1|2|3\n" >s; cut@-d: -f4 s; cut@-d"|" -f2 s; cut@-c1-12 s; cut@-d: -f7 s; fold@-w 5 s; head@-5 s; head@-c 7 s; echo; head@-n 1 s; tail@-n 1 s; tail@-1 s; tail@-c1 s | od@-An -tx1; paste@-sd"|" s; wc@-l <s'
pair 'sort and uniq' 'printf "b\nA\na\n가\n_x\nB\n1\na\n" >s; LC_ALL=C sort@s; sort@-u s | wc@-l; sort@s | uniq@-d; sort@s | uniq@-c | wc@-l; printf "r.back-10\nr.back-9\nr.back-2\n" | sort@-V | tail@-1'
pair 'removed names keep their order' 'printf "removed-20270103T010203Z\nremoved-20270103T010202Z\nremoved-20261231T235959Z\n" | sort@| tail@-n 1'
pair 'paths' 'mkdir -p a/b; ln -s a/b l; cd a; realpath@-e -- ../l | sed "s#/[xy]/#/#"; realpath@-m -- ../none/q | sed "s#/[xy]/#/#"; readlink@-f ../l | sed "s#/[xy]/#/#"; readlink@-e ../none; echo $?'
pair 'stat of special things' 'stat@-c "%F %u" /dev/null /; stat@-c "%d:%i" -- . >/dev/null; echo $?; stat@-c %g /run/lock >/dev/null; echo $?; stat@-c "%s" -- none; echo $?; mkfifo p; stat@-c %F p; stat@-Lc %F /dev/stdin >/dev/null; echo $?'
pair 'sync' 'mkdir d; echo a >d/f; sync@-f -- d; echo $?; sync@-- d/f; echo $?; sync@d; echo $?; sync@none; echo $?'
pair 'disk numbers keep their shape' 'df@-PB1 / | tail@-n 1 | wc@-w; df@--output=avail -B1 / | tail@-n 1 | grep -cE "^ *[0-9]+$"; df@-B1 --output=target,avail / | wc@-l; df@-hP / | wc@-l; df@-Pk / | tail@-n 1 | wc@-w; mkdir d; head@-c 100000 /dev/zero >d/z; du@-sk d | cut@-f1; du@-sxB1 d | cut@-f1'
pair 'timeout' 'timeout@5 true; echo $?; timeout@1 sleep 3; echo $?; timeout@-k 1 1 sleep 3; echo $?; timeout@--foreground 1 sleep 3; echo $?; timeout@3 sh -c "exit 7"; echo $?'
pair 'env and id' 'env@-i A=1 /usr/bin/env; env@-u HOME sh -c "echo \${HOME-none}"; id@-u; id@-un; id@-gn; id@-nG | wc@-w; id@-u nobody; id@no-such 2>/dev/null; echo $?; [ "$(nproc@--all)" -gt 0 ]; echo $?'
pair 'rm ls checksum' 'echo a >s; rm@-v s | wc@-l; mkdir d; echo b >d/f; ls@-A d; ls@-ln d | wc@-l; rm@-r -- d; echo $?; rm@-f none; echo $?; echo a | sha256sum@; echo a >s; sha256sum@s >c; sha256sum@-c --quiet --strict c; echo $?; echo b >s; sha256sum@-c --quiet --strict c >/dev/null; echo $?'
pair 'tr' 'printf "a b\n\tC" | tr@-d "[:space:]"; printf "a,b" | tr@"," "\n"; printf "a b  c" | tr@-s " " "|"'
# mv stays GNU on this system; the blocks need these three answers from it
mkdir mvt; cd mvt; echo a >a; echo b >b; mv -T -n -- a b 2>/dev/null; echo "MV_KEPT rc=$?"; [ -e a ] && [ "$(cat b)" = b ] && echo 'OK mv -T -n keeps both' || { echo 'FAIL mv keep'; BAD=1; }; mv -nT -- a c && [ "$(cat c)" = a ] && [ ! -e a ] && echo 'OK mv -nT moves' || { echo 'FAIL mv move'; BAD=1; }; mv -fT -- c b && [ "$(cat b)" = a ] && echo 'OK mv -fT replaces' || { echo 'FAIL mv -fT'; BAD=1; }; cd ..
[ $BAD = 0 ] && echo "BASICS_PASSED ${LANG}" || echo "BASICS_FAILED ${LANG}"; exit $BAD
