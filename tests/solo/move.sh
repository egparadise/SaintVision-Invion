#!/usr/bin/env bash
# Start with env -i, a fixed PATH and the reviewed Python interpreter.
set -euo pipefail
set +x
umask 077
here=$(cd -P "$(dirname "$0")" && pwd)
readonly here
action=${1:?}
shift
: "${REPO:?}" "${APPROVED_SHA:?}" "${PYTHON_BIN:?}" "${PGSERVICE:?}" "${PGSERVICEFILE:?}" "${PGPASSFILE:?}" "${BUNDLE:?}" "${REF_FILE:?}" "${REF_PIN:?}"
test "$EUID" = 0
test "$PGSERVICE" = move
test "$(sha256sum "$here/move68.py" | cut -d' ' -f1)" = 86abdcf9c87d2c1182d386a98c729cb40965a89320e3f0287bc36e8dedb63b95
cd -P "$REPO"
test "$(git rev-parse HEAD)" = "$APPROVED_SHA"
test -z "$(git status --porcelain --untracked-files=all)"
export PYTHONDONTWRITEBYTECODE=1
call() {
  "$PYTHON_BIN" -IB -c 'import runpy,sys,pathlib; p=sys.argv.pop(1); sys.path[:0]=[str(pathlib.Path.cwd()/x) for x in ("tools","src","services/control-plane/src")];runpy.run_path(p,run_name="__main__")' "$here/move68.py" "$1" "$BUNDLE" "$REF_FILE" "$REF_PIN" "${@:2}"
}
echo 'd4c2dd2c269c2f4d342296e900805a68f3231326abe5f65d4ffdc332d1cf9de6  '"$here/replace_guard.py" | sha256sum -c --status
rows() { "$PYTHON_BIN" -IB "$here/replace_guard.py" move; }
case "$action" in
  backup|precheck) rows; call "$action" ;;
  empty) call empty --manifest "${MANIFEST:?}" ;;
  restore) call restore --target "${TARGET:?}" --manifest "${MANIFEST:?}" "$@"; rows ;;
  check|apply|verify) rows; call "$action" --target "${TARGET:?}" --manifest "${MANIFEST:?}" "$@" ;;
  base)
    rows
    test "${1-}" = APPROVE_72_TO_74
    call verify --target "${TARGET:?}" --manifest "${MANIFEST:?}" --expect 0072_slo_reader
    export INV_MIGRATION_DSN='postgresql+psycopg:///?service=move' INV_MIGRATION_CHECK_ROLES=1
    "$PYTHON_BIN" tools/check_migration_roles.py
    call base --manifest "$MANIFEST" --target "${TARGET:?}" --confirm "$1"
    call verify --target "${TARGET:?}" --manifest "$MANIFEST" --expect 0074_device_withdrawal
    ;;
  *) exit 2 ;;
esac
