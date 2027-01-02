(
set -eu
D="$HOME/sv-recovery"
test "$(id -u)" != 0 || { echo '중단: 일반 계정 창에서 합니다' >&2; exit 2; }
test -e "$D" || test -L "$D" || mkdir -m 0700 "$D"
test ! -L "$D" && test -d "$D" && test "$(stat -c '%u %a' "$D")" = "$(id -u) 700" || { echo '중단: 폴더의 소유자나 권한이 다릅니다. 지우지 말고 알립니다' >&2; exit 1; }
echo RECOVERY_FOLDER_READY
)
