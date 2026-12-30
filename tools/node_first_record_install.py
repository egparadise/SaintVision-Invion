"""Install the first-record roles in the already protected transition schema."""
from psycopg import sql

from node_first_record import roles
from node_restore_guard import require


def install(conn, supervisor):
    """Run in the one-time installation DBA transaction, before any maintenance window."""
    login, reader, first = roles(conn)
    names=(login,reader,first)
    require(not conn.execute("SELECT FROM pg_catalog.pg_roles WHERE rolname=ANY(%s)",(list(names),)).fetchall(),
            "INSPECTION_ROLE_COLLISION")
    require(conn.execute("SELECT current_user=session_user AND r.rolsuper AND n.nspowner=r.oid "
                         "FROM pg_catalog.pg_roles r JOIN pg_catalog.pg_namespace n ON n.nspname='sv_transition' "
                         "WHERE r.rolname=current_user").fetchone()==(True,),"TRUSTED_INSTALLER")
    create_cutover_roles(conn, names)
    conn.execute("""
        CREATE TABLE sv_transition.first_records(
            operation uuid PRIMARY KEY,scope text UNIQUE NOT NULL,authority text NOT NULL,
            batch text NOT NULL,generation bigint NOT NULL CHECK(generation>0),
            archive text NOT NULL,inventory text NOT NULL,expires timestamptz NOT NULL,
            contract text NOT NULL CHECK(contract ~ '^[0-9a-f]{64}$'),
            CHECK(authority ~ '^[0-9a-f]{64}$' AND batch ~ '^[0-9a-f]{64}$'
                AND archive ~ '^[0-9a-f]{64}$' AND inventory ~ '^[0-9a-f]{64}$'))
    """)
    conn.execute("""
        CREATE TABLE sv_transition.admission_successions(
            root uuid NOT NULL REFERENCES sv_transition.first_records(operation),
            predecessor uuid NOT NULL UNIQUE,
            operation uuid PRIMARY KEY CHECK(operation <> predecessor AND operation <> root),
            authority text UNIQUE NOT NULL CHECK(authority ~ '^[0-9a-f]{64}$'),
            expires timestamptz NOT NULL, signed_approval bytea NOT NULL, signature bytea NOT NULL,
            accepted_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK(accepted_at<expires))
    """)
    conn.execute(sql.SQL("GRANT SELECT,INSERT(root,predecessor,operation,authority,expires,signed_approval,signature) "
                         "ON sv_transition.admission_successions TO {}").format(
        sql.Identifier(supervisor)))
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA sv_transition TO {}").format(sql.Identifier(supervisor)))
    conn.execute(sql.SQL("GRANT SELECT ON sv_transition.first_records TO {}").format(sql.Identifier(supervisor)))
    grant_cutover_access(conn, names)


def create_cutover_roles(conn, names):
    login, reader, first = names
    for name in names:
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
                             "NOREPLICATION {} CONNECTION LIMIT 1").format(sql.Identifier(name),
                             sql.SQL("BYPASSRLS" if name==reader else "NOBYPASSRLS")))
    for role in (reader,first):
        conn.execute(sql.SQL("GRANT {} TO {} WITH SET TRUE, INHERIT FALSE, ADMIN FALSE").format(
                     sql.Identifier(role),sql.Identifier(login)))


def grant_cutover_access(conn, names):
    _, reader, first = names
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA sv_transition TO {}").format(sql.Identifier(first)))
    conn.execute(sql.SQL("GRANT INSERT(operation,scope,authority,batch,generation,archive,inventory,expires,contract) "
                         "ON sv_transition.first_records TO {}").format(sql.Identifier(first)))
    namespaces=conn.execute("SELECT nspname FROM pg_catalog.pg_namespace WHERE nspname NOT IN "
                            "('pg_catalog','information_schema') AND nspname !~ '^pg_' ORDER BY nspname").fetchall()
    for ns, in namespaces:
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(ns),sql.Identifier(reader)))
        conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(sql.Identifier(ns),sql.Identifier(reader)))
        conn.execute(sql.SQL("GRANT SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(sql.Identifier(ns),sql.Identifier(reader)))
    for function in ("pg_control_system","pg_control_checkpoint"):
        conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION pg_catalog.{}() TO {}").format(
            sql.Identifier(function),sql.Identifier(reader)))
    conn.execute(sql.SQL("GRANT SELECT(subdbid,subenabled) ON pg_catalog.pg_subscription TO {}").format(sql.Identifier(reader)))
