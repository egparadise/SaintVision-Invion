-- Installation now uses reviewed and digest-pinned SQL bytes in one connection.
-- Direct invocation must fail without making any changes.
\set ON_ERROR_STOP on
DO $$ BEGIN RAISE EXCEPTION 'Use tools/install_transition_guards.py --ledger-owner ROLE'; END $$;
