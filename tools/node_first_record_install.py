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
        for objects in ("r","S"):
            grant_later_objects(conn, ns, objects, reader)
    for function in ("pg_control_system","pg_control_checkpoint"):
        conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION pg_catalog.{}() TO {}").format(
            sql.Identifier(function),sql.Identifier(reader)))
    conn.execute(sql.SQL("GRANT SELECT(subdbid,subenabled) ON pg_catalog.pg_subscription TO {}").format(sql.Identifier(reader)))


def grant_later_objects(conn, schema, objects, reader):
    """Tables, partitions and sequences the installation owner creates here later are readable too."""
    owner=conn.execute("SELECT pg_catalog.pg_get_userbyid(nspowner) FROM pg_catalog.pg_namespace "
                       "WHERE nspname='sv_transition'").fetchone()[0]
    conn.execute(sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} GRANT SELECT ON {} TO {}").format(
        sql.Identifier(owner),sql.Identifier(schema),sql.SQL({"r":"TABLES","S":"SEQUENCES"}[objects]),
        sql.Identifier(reader)))


def missing_reader_access(conn, reader):
    import check_transition_definer_profile as profile_audit  # the installer package runs without it
    return conn.execute(profile_audit.READER_QUERY,(reader,)).fetchall()


def sync_reader_access(conn, operator):
    """Give this database's backup reader exactly the SELECT rights it lacks; return their names.

    For an installation made before the default privileges existed, and for a table created by
    another owner or in a new schema. It adds nothing but the installer's own read rule.
    """
    with conn.transaction():
        conn.execute("SET LOCAL search_path=pg_catalog")
        conn.execute("SET LOCAL lock_timeout='5s'")
        require(conn.execute("SELECT current_user=session_user AND r.rolsuper AND n.nspowner=r.oid "
                             "FROM pg_roles r JOIN pg_namespace n ON n.nspname='sv_transition' "
                             "WHERE r.rolname=current_user").fetchone()==(True,),"TRUSTED_INSTALLER")
        require(conn.execute("SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton")
                .fetchall()==[(operator,)],"INSTALLATION_OPERATOR")
        reader=roles(conn)[1]
        require(conn.execute("SELECT rolbypassrls AND NOT (rolcanlogin OR rolsuper OR rolinherit OR rolcreaterole "
                             "OR rolcreatedb OR rolreplication) FROM pg_roles WHERE rolname=%s",(reader,)).fetchone()
                ==(True,),"READER_ROLE")
        # Whoever can act as the reader would receive every right filled below.
        require(conn.execute("SELECT g.rolname::text,m.rolname::text,a.admin_option,a.inherit_option,a.set_option "
                             "FROM pg_auth_members a JOIN pg_roles g ON g.oid=a.roleid JOIN pg_roles m ON m.oid=a.member "
                             "WHERE %s IN (g.rolname,m.rolname)",(reader,)).fetchall()
                ==[(reader,roles(conn)[0],False,False,True)],"READER_MEMBERSHIP")
        missing=missing_reader_access(conn,reader)
        for kind,schema,name in missing:
            if kind=="DEFAULT":
                grant_later_objects(conn,schema,name,reader)
            elif kind=="SCHEMA":
                conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                    sql.Identifier(schema),sql.Identifier(reader)))
            else:
                conn.execute(sql.SQL("GRANT SELECT ON {} {} TO {}").format(
                    sql.SQL(kind),sql.Identifier(schema,name),sql.Identifier(reader)))
        require(not missing_reader_access(conn,reader),"READER_ACCESS")
    return [f"{kind} {schema}{'.' if name else ''}{name}" for kind,schema,name in missing]
