"""Record or re-verify an off-site backup copy from its actual bytes (G-21, ADR-018).

Run on a trusted worker that can read the off-site storage (a mounted remote
volume, or a removable disk at the off-site location). The worker reads the
object itself; nothing the operator types is accepted as evidence of it.

Where an object is read is not an argument. ``--failure-domains`` is the
operator-approved map (``inv-off-site-failure-domains:2``) of failure domains
and their mounts -- a ``locationPrefix`` and the ``readRoot`` where objects
under it are readable on this worker -- and a ``location_ref`` resolves through
it to exactly one object path, for ``record`` and for every later ``verify``.

  record  -- a copy of an existing *verified* backup at ``--location-ref``. The
             source and the copy must resolve to two different approved
             domains, and the object's size and SHA-256 must equal the source's.
             Only then is an ``off_site=true, verified=true`` row written whose
             ID is derived from (tenant, source, location, target domain, read
             root), with an audit event. A retry of the same source and location
             under the same mapping replays that row. A record made before this
             binding is linked only when named with --link-legacy-backup-id.
  reconcile -- demote every current copy whose location the map no longer
             approves (readiness cannot read the map itself).
  verify  -- re-check a recorded copy under the current map: its identity
             must still reproduce from its source and mapping, the domains
             must still be separate, and the object must hash to its digest.
             A failure is committed: the copy stops counting as verified (its
             history is kept); re-recording binds it again.

The database DSN is read from an environment variable (``--dsn-env``, default
``INV_OFFSITE_RECORD_DSN``) and never from the command line.

Exit 0: recorded, replayed, renewed or re-verified. 1: refused (bytes differ,
evidence absent, domain not approved or not separate, location conflict) and
nothing was written -- or, for ``verify`` only, a failed re-read that *was*
committed (``status: failed``). 2: could not run (usage, DSN, domain map,
database, or a connection whose transactions are not READ COMMITTED --
``status: unsupported-isolation``; this tool never changes the level).

This changes no storage and takes no copy. It records what it read.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_UNAVAILABLE = 2
DEFAULT_DSN_ENV = "INV_OFFSITE_RECORD_DSN"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--dsn-env", default=DEFAULT_DSN_ENV, help="env var holding the DSN")
    parser.add_argument("--tenant", required=True, help="tenant UUID")
    parser.add_argument(
        "--failure-domains",
        required=True,
        type=Path,
        help="approved failure-domain map (inv-off-site-failure-domains:2)",
    )
    parser.add_argument("--actor", required=True, help="user ID of the operator")
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    record = sub.add_parser("record", help="record a verified off-site copy of a backup")
    record.add_argument("--source-backup-id", required=True)
    record.add_argument("--location-ref", required=True, help="opaque, credential-free")
    record.add_argument("--retention-days", type=int, default=35)
    record.add_argument(
        "--link-legacy-backup-id",
        help=(
            "explicitly link a record made before copies were bound to their source; "
            "only after confirming that record's source (its audit event)"
        ),
    )

    verify = sub.add_parser("verify", help="re-read the object a recorded copy names")
    verify.add_argument("--backup-id", required=True)

    sub.add_parser(
        "reconcile",
        help="stop counting every current copy whose location left the approved map",
    )
    return parser


def _engine(dsn: str):
    from psycopg.conninfo import conninfo_to_dict
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL

    if dsn.startswith("postgresql+psycopg://"):
        return create_engine(dsn, future=True)
    return create_engine(
        URL.create("postgresql+psycopg"), connect_args=conninfo_to_dict(dsn), future=True
    )


def run(args: argparse.Namespace, *, engine=None, now: dt.datetime | None = None) -> tuple[int, dict]:
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import sessionmaker

    from saintvision.db.session import tenant_scope
    from saintvision.errors import InvError
    from saintvision.services import off_site_backup

    try:
        tenant = uuid.UUID(args.tenant)
    except ValueError:
        return EXIT_UNAVAILABLE, {"status": "unavailable", "reason": "tenant is not a UUID"}
    try:
        domains = off_site_backup.FailureDomains.from_document(
            json.loads(Path(args.failure_domains).read_text(encoding="utf-8"))
        )
    except (OSError, ValueError, InvError) as error:
        reason = error.message if isinstance(error, InvError) else type(error).__name__
        return EXIT_UNAVAILABLE, {"status": "unavailable", "reason": f"failure domains: {reason}"}
    if engine is None:
        dsn = os.environ.get(args.dsn_env)
        if not dsn:
            return EXIT_UNAVAILABLE, {
                "status": "unavailable",
                "reason": f"{args.dsn_env} is not set",
            }
        engine = _engine(dsn)
    os_type = "windows" if os.name == "nt" else "linux"
    moment = now or dt.datetime.now(dt.timezone.utc)
    factory = sessionmaker(engine, future=True, expire_on_commit=False)
    try:
        with factory() as session, session.begin(), tenant_scope(session, tenant):
            if args.command == "record":
                result = off_site_backup.record_off_site_copy(
                    session,
                    tenant_id=tenant,
                    source_backup_id=args.source_backup_id,
                    location_ref=args.location_ref,
                    domains=domains,
                    actor_id=args.actor,
                    now=moment,
                    retention_days=args.retention_days,
                    os_type=os_type,
                    link_legacy_backup_id=getattr(args, "link_legacy_backup_id", None),
                )
                status = (
                    "replayed" if result.replayed else "renewed" if result.renewed else "recorded"
                )
                body = {"status": status, **result.as_dict()}
                code = EXIT_OK
            elif args.command == "reconcile":
                withdrawn = off_site_backup.withdraw_unmapped_off_site_copies(
                    session, tenant_id=tenant, domains=domains, actor_id=args.actor, now=moment
                )
                body = {"status": "reconciled", "withdrawn": withdrawn}
                code = EXIT_OK
            else:
                outcome = off_site_backup.reverify_off_site_copy(
                    session,
                    tenant_id=tenant,
                    backup_id=args.backup_id,
                    domains=domains,
                    actor_id=args.actor,
                    now=moment,
                    os_type=os_type,
                )
                # Committed either way: a failed re-read is an observation that
                # must reach readiness, so it is not raised (and rolled back).
                body = {"status": "verified" if outcome.passed else "failed", **outcome.as_dict()}
                code = EXIT_OK if outcome.passed else EXIT_REFUSED
    except off_site_backup.UnsupportedIsolation as error:
        # A deployment/connection problem, not a verdict about any copy: the
        # transaction is not READ COMMITTED. Nothing was locked or written.
        return EXIT_UNAVAILABLE, {"status": "unsupported-isolation", "reason": error.message}
    except InvError as error:
        # The transaction above has rolled back: a refusal writes nothing.
        return EXIT_REFUSED, {"status": "refused", "reason": error.message}
    except OperationalError as error:
        return EXIT_UNAVAILABLE, {
            "status": "unavailable",
            "reason": f"database unavailable: {type(getattr(error, 'orig', error)).__name__}",
        }
    return code, body


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    code, body = run(args)
    if args.json:
        print(json.dumps(body, sort_keys=True))
    else:
        print(f"{body['status']}: " + ", ".join(f"{k}={v}" for k, v in body.items() if k != "status"))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
