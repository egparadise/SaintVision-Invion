# 앞 단계가 실패하면 다음 줄(pg_restore 또는 rebind)이 실행되지 않도록 별도 bash -euo pipefail 프로세스로 실행한다.
# PG* 충돌 변수를 해제하고 단일 PGSERVICE="$TARGET_SERVICE"로 고정한 뒤,
# 새 대상 DB 생성 시 별도 기록한 EXPECTED_TARGET_DB·EXPECTED_TARGET_SYSTEM_ID(같은 접속에서 읽어 채우기 금지)와 실제 접속 대상을 대조한다.
bash -euo pipefail -c '
  : "${OPERATOR:?}" "${SOURCE_OID:?}" "${TARGET_SERVICE:?}" "${VERIFIED_ARCHIVE:?}" "${EXPECTED_TARGET_DB:?}" "${EXPECTED_TARGET_SYSTEM_ID:?}"
  test -f "$VERIFIED_ARCHIVE"
  test ! -L "$VERIFIED_ARCHIVE"
  unset PGHOST PGHOSTADDR PGPORT PGDATABASE PGUSER PGPASSWORD
  export PGSERVICE="$TARGET_SERVICE"
  actual="$(psql -X -v ON_ERROR_STOP=1 -Atqc "SELECT current_database() || chr(124) || system_identifier::text FROM pg_control_system()")"
  test "$actual" = "$EXPECTED_TARGET_DB|$EXPECTED_TARGET_SYSTEM_ID"
  python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR" --prepare-source-oid "$SOURCE_OID"
  pg_restore --exit-on-error --dbname "service=$TARGET_SERVICE" "$VERIFIED_ARCHIVE"
  python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR"
'
