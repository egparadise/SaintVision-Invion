# the block as it is, with its fixed paths moved into a temporary folder
set -u; BAD=0; W=$(mktemp -d); cd "$W"; PYR=$(command -v python3)
export ROOT=$W/root THIS_NODE=nod_1 NORMAL=$W/n PY=$W/py; mkdir -p root et/saintvision/node-transition-approval st
printf '#!/bin/bash\nif [ "$1" = -I ]; then exec "%s" "$@"; fi\nprintf "%%s " "$@" > "%s/args"\n' "$PYR" "$W" > py; chmod +x py
mk(){ mkdir -p "$1/nodes/nod_1"; echo '{"b":1}' > "$1/batch.json"; echo x > "$1/nodes/nod_1/rotation.json"; }
mk own; H=$(sha256sum < own/batch.json | cut -c1-64); mkdir -p et/saintvision/renewal-bundle et/saintvision/s14-files/$H/finalize
echo '{"operation":"op-1"}' > et/saintvision/s14-files/$H/finalize/permit.json; for f in permit.sig commit-receipt.json; do echo x > et/saintvision/s14-files/$H/finalize/$f; done
T0=$(sed -n '/^### NB-T0/,/^```$/p' "$1" | sed '1,/```bash/d;$d'); B=$(sed -n '/```bash/,/```/p' "$2" | sed '1d;$d' | sed "s#/etc/saintvision#$W/et/saintvision#g")
go(){ rm -f args; bash -c "$T0
$(sed "s/<install 또는 finalize>/$1/; s/<batch.json의 SHA-256 64자>/$2/" <<<"$B")" 2>&1; cat args 2>/dev/null; echo; }
ck(){ grep -q -- "$2" <<<"$3" && echo "ok $1" || { echo "FAIL $1"; echo "$3"; BAD=1; }; }
echo "$W/st" > et/saintvision/node-transition-approval/layout-state; "$PYR" -c "import json,sys;open('st/leaf-rotation-batch.json','w').write(json.dumps(dict(bundlePath=sys.argv[1])))" "$W/own"
o=$(go install $H); ck 'controller original' "resume-publication --worker-root .*own/nodes/nod_1 $" "$o"
mk et/saintvision/renewal-bundle/$H; o=$(go install $H); ck 'moved copy' "renewal-bundle/$H/nodes/nod_1 $" "$o"
o=$(go finalize $H); ck 'closing' "--first-operation op-1 .*--first-release-signature" "$o"
o=$(go install $(printf 'a%.0s' {1..64})); ck 'another batch' '묶음이 다릅니다' "$o"; o=$(go remove $H); ck 'another step' '빈칸' "$o"
touch root/first-fixed-finalized.json; o=$(go install $H); ck 'already closed' '이미 마감된' "$o"
echo "RESULT resume block bad=$BAD"; exit $BAD
