"""Optional business routes behind the same HTTP boundary and token verifier.

The kernel keeps authority for runs, approval, enqueue and containment. Business
CRUD uses its own inv_app connection; the web role never inherits inv_kernel.
"""
from starlette.routing import Match


class BusinessDispatch:
    def __init__(self, app, business):
        self.app, self.business = app, business
        from saintvision.api.v1 import projects, settings, adapters, readiness, storage
        # Read the three declared routers, not FastAPI's lazily included wrapper
        # routes. Keep all deeper execution routes on the kernel application.
        self.routes = [r for module in (projects, settings, adapters) for r in module.router.routes]
        # Run result paths belong to the execution kernel, including first Runs
        # which have no public.runs row. Only workspace readiness is business CRUD.
        self.routes += [r for r in readiness.router.routes if r.path.startswith("/v1/workspaces/")]
        from saintvision.api.v1 import nodes, pools, storage_project, release_manifests, release_acceptance
        # New handlers need an explicit review. Device registration, status and
        # bootstrap credentials remain on the authenticated kernel path.
        expose = {
            nodes: {"list_nodes", "get_node"},
            pools: {"announce", "list_candidates", "decline", "list_pools", "create_pool",
                    "add_member", "remove_member", "pool_capacity", "placement_preview", "create_plan"},
            storage: {"list_contributions", "list_locations", "resolve_uri", "replica_status",
                      "register_contribution", "activate_contribution", "revoke_contribution"},
            storage_project: {"catalogue_project_location", "list_project_locations", "resolve_project_location",
                              "project_replica_status", "project_replica_repair_plan"},
            release_manifests: {"list_release_manifests", "read_release_manifest"},
            release_acceptance: {"discover_acceptance_evidence", "decide", "list_pending", "read_pending",
                                 "confirm", "withdraw"},
        }
        self.routes += [r for module, names in expose.items() for r in module.router.routes
                        if r.endpoint.__name__ in names]

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and any(r.matches(scope)[0] == Match.FULL for r in self.routes):
            # FastAPI installs its own app reference for dependencies. Restore it
            # when returning so middleware does not retain the other role's app.
            original = scope.get("app")
            try:
                return await self.business(scope, receive, send)
            finally:
                scope["app"] = original
        return await self.app(scope, receive, send)


def configured_business(database, tokens):
    import os
    from sqlalchemy import create_engine, text
    from psycopg.conninfo import conninfo_to_dict
    from saintvision.api.app import create_app
    from saintvision.config import Settings
    from saintvision.db.session import make_session_factory
    from saintvision.identity.oidc import OidcPrincipalVerifier

    business_dsn = os.environ["INV_BUSINESS_DSN"]
    def target(dsn):
        values = conninfo_to_dict(dsn.replace("postgresql+psycopg://", "postgresql://", 1))
        # Connection timeout is transport behaviour, not database identity.
        for name in ("user", "password", "connect_timeout"):
            values.pop(name, None)
        values.setdefault("port", "5432")
        if not values.get("host") or not values.get("dbname"):
            raise ValueError("Explicit database host and name required")
        return values
    if target(business_dsn) != target(database._dsn):
        raise ValueError("Business and execution database targets differ")
    engine = create_engine(business_dsn, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""SELECT current_database(),
              NOT rolsuper AND NOT rolbypassrls AND pg_has_role(current_user,'inv_app','MEMBER')
              AND NOT pg_has_role(current_user,'inv_kernel','MEMBER')
              AND NOT EXISTS(SELECT 1 FROM pg_namespace n WHERE n.nspowner=r.oid
                             AND n.nspname IN ('public','inv'))
              AND NOT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                             WHERE c.relowner=r.oid AND n.nspname IN ('public','inv')) AS restricted
              FROM pg_roles r WHERE rolname=current_user""")).one()
            if not row.restricted:
                raise ValueError("Separate restricted business role required")
        with database.transaction(tokens.tenant_id) as conn:
            if conn.execute("SELECT current_database() AS name").fetchone()["name"] != row[0]:
                raise ValueError("Business and execution must use the same database")
        # The business release route reads the kernel's commitment observation
        # back over HTTP, and in this topology the kernel is this same process
        # behind BusinessDispatch. Without this binding kernel_base_url stays
        # None and that route answers 503 in every deployment, however the
        # development helper Settings.from_env() is configured. PORT is the same
        # value the server binds, so the self URL is read rather than guessed;
        # INV_KERNEL_BASE_URL overrides it for a split deployment.
        kernel_base_url = f"http://127.0.0.1:{os.environ.get('PORT', '8080')}"
        business = create_app(engine=engine,
            settings=Settings.integrated(kernel_default=kernel_base_url),
            verifier=OidcPrincipalVerifier(tokens, make_session_factory(engine)))
        business.router.add_event_handler("shutdown", engine.dispose)
        # Card 266: the kernel's own handlers write no audit row, and the shared
        # denial recorder needs an engine with the ``inv_app`` role to write
        # ``public.audit_events``. This is the only engine in this process with
        # that role, so a kernel denial is recorded through it rather than through
        # a second connection of its own. Exposed on the app's state so the return
        # type -- and every existing caller -- stays as it was.
        from functools import partial
        from .business_seal import confirmed_outcome

        business.state.integrated = True
        business.state.confirmed_run_outcome = partial(confirmed_outcome, database)
        business.state.denial_engine = engine
        return business
    except Exception:
        engine.dispose()
        raise
