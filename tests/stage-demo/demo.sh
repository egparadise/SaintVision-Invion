#!/bin/bash
# Synthetic reader only. Never load a live block or a supplied command.
set -uo pipefail
umask 077
cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit 2
fail() { printf 'STOP %s %s\n' "$step" "$1" >&2; exit 2; }
step=DEMO
if ! mkdir -- .linux-progress 2>/dev/null; then
    for step in one two; do
        [[ -f .linux-progress/$step.ok ]] || fail 'not confirmed; inspect only'
        echo "DONE $step"
    done
    echo 'ALREADY CHECKED; no replay'
    exit 0
fi
# Keep trailing LF. Reject a NUL rather than dropping it during capture.
load_exact() {
    local f=$1 expected=$2 got
    [[ -f $f && ! -L $f ]] || fail file
    data=''
    if IFS= read -r -d '' data < "$f"; then fail nul; fi
    got=$(printf '%s' "$data" | sha256sum) || fail hash
    [[ ${got%% *} == "$expected" ]] || fail hash
}
step=card
load_exact card.txt 93f2355bdeb951bb9c2b7600ff2b82bcd56ddd8b21df9c167f9163fb1218ca65
[[ $data == $'PC3\n' ]] || fail card
readonly slot=${data%$'\n'}
printf 'DEMO ONLY slot=%s\n' "$slot"
(
for step in one two; do
    if [[ $step == one ]]; then
        pin=42c346e21dd83f8ca515b0cf5c3df0214703c168d881fd38a89d401c6296d443
        expect='READY PC3'
    else
        pin=0f8d845d47f5fa291fba28812ada78c4ef280ceaaa73a598eb34e50b7e55124b
        expect='CHECKED PC3'
    fi
    load_exact "$step.sh" "$pin"
    : > ".linux-progress/$step.started" || fail journal
    # Dedicated readers accept exactly one stdout line and zero stderr bytes.
    exec {out}> >(python3 -I -c 'import sys; sys.exit(sys.stdin.buffer.read(64)!=(sys.argv[1]+"\n").encode())' "$expect") || fail pipe
    opid=$!
    exec {err}> >(python3 -I -c 'import sys; sys.exit(bool(sys.stdin.buffer.read(1)))') || fail pipe
    epid=$!
    source <(printf '%s' "$data") >&$out 2>&$err
    rc=$?
    exec {out}>&- {err}>&-
    wait "$opid" || fail output
    wait "$epid" || fail stderr
    (( rc == 0 )) || fail exit
    : > ".linux-progress/$step.ok" || fail journal
    printf '%s\n' "$expect"
done
)
rc=$?
for step in one two; do
    [[ -f .linux-progress/$step.ok ]] || fail incomplete
done
(( rc == 0 )) || fail exit
echo 'DEMO END; manual comparison required; no authorization'
