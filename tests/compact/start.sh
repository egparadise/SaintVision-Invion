# source start.sh PC PHASE CARD CARD_SHA STATE
[[ $- == *i* && $- != *e* && $- != *x* && -t 0 && -t 1 && -t 2 && $# == 5 ]] || { echo 'STOP terminal'; return 1; }
_sv_home=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P) || { unset _sv_memo _sv_next _sv_packet _sv_src; return 1; }
_sv_cmd=(/usr/bin/python3 -IB -X utf8 "$_sv_home/human.py")
_sv_ids=$("${_sv_cmd[@]}" open "$@" - -) || { unset _sv_memo _sv_next _sv_packet _sv_src; return 1; }
unset _sv_memo
for _sv_id in $_sv_ids; do
    _sv_packet=$(SV_COMPARE="${_sv_memo-}" "${_sv_cmd[@]}" prepare "$@" "$_sv_id" -) || { unset _sv_memo _sv_next _sv_packet _sv_src; return 1; }
    _sv_next=${_sv_packet%%|*}
    _sv_packet=${_sv_packet#*|}
    _sv_src=$(printf '%s' "$_sv_packet" | base64 -d && printf .) || { unset _sv_memo _sv_next _sv_packet _sv_src; return 1; }
    _sv_src=${_sv_src%.}
    _sv_rc=0
    if [[ $_sv_src != MANUAL ]]; then
        source <(printf '%s' "$_sv_src")
        _sv_rc=$?
        if [[ $_sv_src == 'export NORMAL='*'ready NORMAL STATE BUNDLE'* && ( -z ${NORMAL-} || -z ${STATE-} || -z ${BUNDLE-} ) ]]; then
            echo 'STOP NB-T2 ready'
            _sv_rc=1
        fi
    fi
    unset _sv_src _sv_packet
    "${_sv_cmd[@]}" finish "$@" "$_sv_id" "$_sv_rc" || { unset _sv_memo _sv_next _sv_packet _sv_src; return 1; }
    if [[ $_sv_next != - ]]; then _sv_memo=$_sv_next; fi
    unset _sv_next
done
unset _sv_memo
unset _sv_home _sv_cmd _sv_ids _sv_id _sv_rc
echo '단계 종료'
