# 앞 단계가 실패하면 다음 줄(pg_restore 또는 rebind)이 실행되지 않도록 별도 bash -euo pipefail 프로세스로 실행한다.
# PG* 충돌 변수를 해제하고 단일 PGSERVICE="$TARGET_SERVICE"로 고정해 rebind와 pg_restore가 반드시 같은 대상에 접속하게 한다.
bash -euo pipefail -c '
  : "${OPERATOR:?}" "${SOURCE_OID:?}" "${TARGET_SERVICE:?}" "${VERIFIED_ARCHIVE:?}"
  test -f "$VERIFIED_ARCHIVE"
  test ! -L "$VERIFIED_ARCHIVE"
  unset PGHOST PGHOSTADDR PGPORT PGDATABASE PGUSER PGPASSWORD
  export PGSERVICE="$TARGET_SERVICE"
  python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR" --prepare-source-oid "$SOURCE_OID"
  pg_restore --exit-on-error --dbname "service=$TARGET_SERVICE" "$VERIFIED_ARCHIVE"
  python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR"
'
