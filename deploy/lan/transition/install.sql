\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
\ir ledger.sql
\ir registration_guard.sql
\ir device_resume_binding.sql
\ir resume_guard_privileges.sql
COMMIT;
