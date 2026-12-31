psql -X -w -qAt -v ON_ERROR_STOP=1 -v app_realm=saintvision -v idp_schema="$SCHEMA" "service=$READ_ONLY_SERVICE" -f field-supplement/pc2-counts.sql >pc2-counts.tmp || exit 1
python3 field-supplement/compare_counts.py --pg pc2-counts.tmp --h2 pc3.counts --realm saintvision
