( start || exit
set +x
umask 077
MODE='extended'
CHECK='<field-restore-precheck-v4/precheck.py 절대 경로>'
RESTORE_PYTHON='<복원 가상 환경 bin/python 절대 경로>'
PYTHON_TARGET='<별도 승인된 최종 Python 실행 파일 절대 경로>'
RESTORE_TOOLS_DIR='<승인한 복원 도구 체크아웃 절대 경로>'
CHECK_SETTINGS='<관리자 설정 파일 절대 경로>'
APPROVED_SOURCE_FILE='<두 세션이 확인한 approved 절대 경로>'
CHECK_OUTPUT='<새 빈 관리자 전용 폴더 절대 경로>'
case "$MODE" in extended) ;; *) echo 'UNKNOWN unconfirmed 0'; exit 2;; esac
trusted_path() {
  local p="$1" owner bits
  while :; do
    [[ ! -L $p ]] || return 1
    owner="$(stat -c %u -- "$p")" || return 1
    bits="$(stat -c %a -- "$p")" || return 1
    [[ $owner = 0 || $owner = "$EUID" ]] && (( (8#$bits & 0022) == 0 )) || return 1
    [[ $p != / ]] || break
    p="${p%/*}"; p="${p:-/}"
  done
}
python_ok() {
  local p="$RESTORE_PYTHON" parent link uid hops=0
  [[ $p = /* && -x $p && -f $p && $PYTHON_TARGET = /* ]] || return 1
  [[ $(readlink -e -- "$p") = "$PYTHON_TARGET" ]] || return 1
  while [[ -L $p ]]; do
    (( ++hops <= 40 )) || return 1
    parent="${p%/*}"; parent="${parent:-/}"
    [[ $(readlink -e -- "$parent") = "$parent" ]] && trusted_path "$parent" || return 1
    uid="$(stat -c %u -- "$p")" || return 1
    [[ $uid = 0 || $uid = "$EUID" ]] || return 1
    link="$(readlink -- "$p")" || return 1
    if [[ $link = /* ]]; then p="$link"; else p="$parent/$link"; fi
  done
  [[ $p = "$PYTHON_TARGET" && -f $p && -x $p ]] && trusted_path "$p"
}
if ! (
  files "$CHECK" "$CHECK_SETTINGS" "$APPROVED_SOURCE_FILE" &&
  filled "$RESTORE_PYTHON" "$PYTHON_TARGET" && python_ok &&
  [[ $CHECK = /* && -O $CHECK && ! -L $CHECK && $CHECK_OUTPUT != "$RESTORE_TOOLS_DIR" ]] &&
  trusted_path "$CHECK" &&
  filled "$RESTORE_TOOLS_DIR" "$CHECK_OUTPUT" &&
  [[ $RESTORE_TOOLS_DIR = /* && $CHECK_OUTPUT = /* && -d $CHECK_OUTPUT && ! -L $CHECK_OUTPUT ]] &&
  [[ $(sha256sum <"$CHECK") = '1c87d03ebb1dc2ddef8df18a99b651ff4a466b73dda2ed8032c2015a641d78f8  -' ]]
) >/dev/null 2>&1; then echo 'UNKNOWN unconfirmed 0'; exit 2; fi
export RESTORE_TOOLS_DIR CHECK_SETTINGS APPROVED_SOURCE_FILE CHECK_OUTPUT
printf 'NB-122 %s\n' "$MODE"
timeout -k 5s 45s "$RESTORE_PYTHON" -I -B "$CHECK" "$MODE" 2>/dev/null
)
