(
  set -euo pipefail
  docker exec saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atqc \
    "SELECT current_database() || '|' || (SELECT count(*)::text FROM public.alembic_version) || '|' || (SELECT version_num FROM public.alembic_version) || '|' || (SELECT count(*)::text FROM inv.control_epoch WHERE singleton) || '|' || (SELECT epoch::text FROM inv.control_epoch WHERE singleton)"
  docker exec saintvision-postgres psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -Atqc \
    "SELECT pg_get_userbyid(datdba), datacl, datconnlimit FROM pg_database WHERE datname='saintvision';"
  docker exec saintvision-postgres psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -Atqc \
    "SELECT setrole::regrole, setconfig FROM pg_db_role_setting WHERE setdatabase=(SELECT oid FROM pg_database WHERE datname='saintvision');"
)
