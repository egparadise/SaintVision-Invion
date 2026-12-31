bash -euo pipefail -c '
  : "${OPERATOR:?OPERATOR 미설정}" "${SOURCE_OID:?SOURCE_OID 미설정}" "${TARGET_SERVICE:?TARGET_SERVICE 미설정}" "${VERIFIED_ARCHIVE:?VERIFIED_ARCHIVE 미설정}" "${EXPECTED_TARGET_DB:?EXPECTED_TARGET_DB 미설정}" "${EXPECTED_TARGET_SYSTEM_ID:?EXPECTED_TARGET_SYSTEM_ID 미설정}"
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
