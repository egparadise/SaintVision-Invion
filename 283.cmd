bash -euo pipefail -c '
  : "${SCHEMA:?SCHEMA 미설정}" "${READ_ONLY_SERVICE:?READ_ONLY_SERVICE 미설정}"
  test -f field-supplement/pc2-counts.sql
  test -f pc3.counts
  tmp="$(mktemp pc2-counts.XXXXXX.tmp)"
  trap '\''rm -f "$tmp"'\'' EXIT
  psql -X -w -qAt -v ON_ERROR_STOP=1 -v app_realm=saintvision -v idp_schema="$SCHEMA" "service=$READ_ONLY_SERVICE" -f field-supplement/pc2-counts.sql >"$tmp"
  mv -f "$tmp" pc2-counts.tmp
  python3 field-supplement/compare_counts.py --pg pc2-counts.tmp --h2 pc3.counts --realm saintvision
'
