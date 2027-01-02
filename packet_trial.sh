_sv_packet=$1
    _sv_next=${_sv_packet%%|*}
    _sv_packet=${_sv_packet#*|}
    _sv_src=$(printf '%s' "$_sv_packet" | base64 -d && printf .) || { unset _sv_memo _sv_next _sv_packet _sv_src; return 1; }
    _sv_src=${_sv_src%.}
    _sv_rc=0
    if [[ $_sv_src != MANUAL ]]; then
        source <(printf '%s' "$_sv_src")
        _sv_rc=$?
    fi
    exit "$_sv_rc"
