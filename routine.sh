# 앞 단계가 실패하면 다음 줄(pg_restore 또는 rebind)이 실행되지 않도록 별도 bash -euo pipefail 프로세스로 실행한다.
bash -euo pipefail -c '
  : "${OPERATOR:?}" "${SOURCE_OID:?}" "${TARGET_SERVICE:?}" "${VERIFIED_ARCHIVE:?}"
  python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR" --prepare-source-oid "$SOURCE_OID"
  pg_restore --exit-on-error --dbname "$TARGET_SERVICE" "$VERIFIED_ARCHIVE"
  python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR"
'
