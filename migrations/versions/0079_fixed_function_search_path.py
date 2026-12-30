"""Fix the name lookup path of every SECURITY DEFINER function.

Every function that runs with its owner's rights, and every other function that already
names its own path, resolves names through exactly ``pg_catalog, pg_temp``. The functions
are read from the catalogue of the database being migrated, never from a list, so a new
database and an upgraded one end in the same state. Bodies, owners and EXECUTE grants stay
as they are.

A path that this revision does not know how to replace safely stops the migration: the
operator has to look at that function first.

``public`` is dropped from a path only where the body was read and names every relation
with its schema; those three signatures are the only names in this file.

Downgrade keeps the fixed path. It is not part of the schema that an older application
needs, and undoing it would only weaken the database, so it applies the same statements.

Revision ID: 0079_fixed_function_search_path
Revises: 0078_renewal_stop_proof
"""

from alembic import op

revision = "0079_fixed_function_search_path"
down_revision = "0078_renewal_stop_proof"
branch_labels = None
depends_on = None

FIX_SEARCH_PATHS = """
DO $fix$
DECLARE
  f record;
  borrowed name;
BEGIN
  FOR f IN
    SELECT p.oid, p.oid::pg_catalog.regprocedure::text AS signature, p.prosecdef,
           pg_catalog.quote_ident(n.nspname) || '.' || pg_catalog.quote_ident(p.proname) || '('
             || pg_catalog.pg_get_function_identity_arguments(p.oid) || ')' AS target,
           n.nspname || '.' || p.proname || '(' || pg_catalog.oidvectortypes(p.proargtypes) || ')' AS name,
           CASE p.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END AS kind,
           r.oid AS owner_oid, r.rolname AS owner,
           (SELECT c FROM pg_catalog.unnest(p.proconfig) c WHERE c LIKE 'search_path=%') AS path
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_catalog.pg_roles r ON r.oid = p.proowner
     WHERE pg_catalog.left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
       AND p.prokind IN ('f', 'p')
       AND NOT EXISTS (SELECT FROM pg_catalog.pg_depend d
                        WHERE d.classid = 'pg_catalog.pg_proc'::pg_catalog.regclass
                          AND d.objid = p.oid AND d.deptype = 'e')
     ORDER BY r.rolname, p.oid
  LOOP
    CONTINUE WHEN f.path = 'search_path=pg_catalog, pg_temp';
    CONTINUE WHEN f.path IS NULL AND NOT f.prosecdef;
    IF f.path = 'search_path=pg_catalog'
       OR (f.path = 'search_path=pg_catalog, public' AND f.name IN (
             'public.node_by_certificate(character)',
             'public.consume_discovery_issue_budget(uuid)',
             'public.enforce_discovery_issuer_budget()')) THEN
      borrowed := NULL;
      IF NOT pg_catalog.pg_has_role(CURRENT_USER, f.owner_oid, 'USAGE') THEN
        EXECUTE pg_catalog.format('GRANT %I TO CURRENT_USER', f.owner);
        borrowed := f.owner;
      END IF;
      EXECUTE pg_catalog.format('ALTER %s %s SET search_path = pg_catalog, pg_temp', f.kind, f.target);
      IF borrowed IS NOT NULL THEN
        EXECUTE pg_catalog.format('REVOKE %I FROM CURRENT_USER', borrowed);
      END IF;
    ELSE
      RAISE EXCEPTION 'function % has an unreviewed search_path (%)', f.signature, coalesce(f.path, 'none');
    END IF;
  END LOOP;
END $fix$;
"""

# Supporting measure only: nothing here creates temporary objects as a runtime role. A login
# that owns the database keeps the right, and a restored database starts with it again.
REVOKE_TEMPORARY = """
DO $$ BEGIN
  EXECUTE pg_catalog.format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', pg_catalog.current_database());
END $$;
"""


def upgrade() -> None:
    op.execute(FIX_SEARCH_PATHS)
    op.execute(REVOKE_TEMPORARY)


def downgrade() -> None:
    op.execute(FIX_SEARCH_PATHS)
