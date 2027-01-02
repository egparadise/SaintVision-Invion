(
set -euo pipefail
umask 077
TOOL='<승인한 plan47.py의 절대 경로>'
DSN='<관리 DSN 파일의 절대 경로>'
OPERATION='<NB-220a의 OPERATION>'
CONFIRM='<대조한 PLAN_SHA256>'
test "$(id -u)" = 0
[[ $APPROVED_SHA =~ ^[0-9a-f]{40}$ ]]
[[ $PYTHON_BIN = /* && -x $PYTHON_BIN ]]
tooldir "$REPO"
test "$(git rev-parse --show-toplevel)" = "$PWD"
git diff --quiet HEAD -- || { echo '중단: 제품 원문이 승인본과 다릅니다' >&2; exit 2; }
git diff --cached --quiet HEAD -- || { echo '중단: 등록 대기 중인 변경이 있습니다' >&2; exit 2; }
dirty="$(git status --porcelain --untracked-files=all --ignored -- . ':(top,exclude)fieldtrial')"
test -z "$dirty" || { echo '중단: fieldtrial 밖에 변경 또는 추가 파일이 있습니다' >&2; exit 2; }
tracked="$(git ls-files -v)"
[[ -n $tracked ]]
if [[ $tracked =~ (^|$'\n')[^H] ]]; then exit 2; fi
test -f "$TOOL" && test ! -L "$TOOL" || exit 2
test "$(stat -c %u:%a:%h "$TOOL")" = 0:600:1
test "$(sha256sum -- "$TOOL" | cut -d' ' -f1)" = '4e86538097bbcc714ea76eeefba4ea00720986667ce4e473e22902919a7d4b77'
"$PYTHON_BIN" -I -B "$TOOL" register --repo "$REPO" --dsn-file "$DSN" --operation "$OPERATION" --confirm "$CONFIRM"
)
