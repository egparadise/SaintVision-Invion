\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
LOCK TABLE sv_transition.operations, sv_transition.reservations IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM sv_transition.operations WHERE phase NOT IN ('complete','superseded')) THEN
        RAISE EXCEPTION 'unfinished transition: keep registration guards';
    END IF;
END $$;
DROP TRIGGER transition_guard_registration ON inv.nodes;
DROP TRIGGER transition_guard_truncate ON inv.nodes;
DROP FUNCTION sv_transition.guard_registration();
DROP FUNCTION sv_transition.guard_truncate();
-- Retain operation digests, supersession links, reservations and public preimages.
-- Do not grant new writes after guard retirement.
COMMIT;
