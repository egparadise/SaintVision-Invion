"""Record or re-verify an off-site backup copy from its actual bytes (G-21, ADR-018).

Run on a trusted worker that can read the off-site copy (for example a mounted
remote volume or a removable disk at the off-site location). The worker reads
the copy itself; nothing the operator types is accepted as evidence of it.

  record  -- a copy of an existing *verified* backup. The source and the copy
             must resolve to two different domains of the approved
             ``--failure-domains`` map, the read root must be one of the
             target domain's roots, and the copy's size and SHA-256 must equal
             the source's. Only then is a new ``off_site=true, verified=true``
             row written, with an audit event naming the source and domains.
  verify  -- re-read an already recorded off-site copy against its stored
             digest. A failed re-read is committed: the copy stops counting as
             verified (its history is kept) until a later re-read matches.

The database DSN is read from an environment variable (``--dsn-env``, default
``INV_OFFSITE_RECORD_DSN``) and never from the command line. ``--read-root`` is
the directory this worker is authorised to read; ``--copy-path`` must lie
inside it.

Exit 0: recorded, replayed or re-verified. 1: refused (bytes differ, evidence
absent, domain not approved or not separate, location conflict) and nothing was
written -- or, for ``verify`` only, a failed re-read that *was* committed
(``status: failed``). 2: could not run (usage, DSN, domain map, database).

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
    parser.add_argument("--read-root", required=True, type=Path, help="authorised read root")
    parser.add_argument("--copy-path", required=True, type=Path, help="the off-site copy")
    parser.add_argument(
        "--failure-domains",
        required=True,
        type=Path,
        help="approved failure-domain map (inv-off-site-failure-domains:1)",
    )
    parser.add_argument("--actor", required=True, help="user ID of the operator")
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    record = sub.add_parser("record", help="record a verified off-site copy of a backup")
    record.add_argument("--source-backup-id", required=True)
    record.add_argument("--location-ref", required=True, help="opaque, credential-free")
    record.add_argument("--retention-days", type=int, default=35)

    verify = sub.add_parser("verify", help="re-read a recorded off-site copy")
    verify.add_argument("--backup-id", required=True)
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
    from saintvision.storage.readroot import ReadRoot

    try:
        tenant = uuid.UUID(args.tenant)
    except ValueError:
        return EXIT_UNAVAILABLE, {"status": "unavailable", "reason": "tenant is not a UUID"}
    if engine is None:
        dsn = os.environ.get(args.dsn_env)
        if not dsn:
            return EXIT_UNAVAILABLE, {
                "status": "unavailable",
                "reason": f"{args.dsn_env} is not set",
            }
        engine = _engine(dsn)
    try:
        domains = off_site_backup.FailureDomains.from_document(
            json.loads(Path(args.failure_domains).read_text(encoding="utf-8"))
        )
    except (OSError, ValueError, InvError) as error:
        reason = error.message if isinstance(error, InvError) else type(error).__name__
        return EXIT_UNAVAILABLE, {"status": "unavailable", "reason": f"failure domains: {reason}"}
    try:
        root = ReadRoot(args.read_root)
    except OSError as error:
        return EXIT_UNAVAILABLE, {
            "status": "unavailable",
            "reason": f"read root is not usable: {type(error).__name__}",
        }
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
                    copy_path=args.copy_path,
                    allowed_root=root,
                    location_ref=args.location_ref,
                    domains=domains,
                    actor_id=args.actor,
                    now=moment,
                    retention_days=args.retention_days,
                    os_type=os_type,
                )
                body = {"status": "replayed" if result.replayed else "recorded", **result.as_dict()}
                code = EXIT_OK
            else:
                outcome = off_site_backup.reverify_off_site_copy(
                    session,
                    tenant_id=tenant,
                    backup_id=args.backup_id,
                    copy_path=args.copy_path,
                    allowed_root=root,
                    actor_id=args.actor,
                    domains=domains,
                    now=moment,
                    os_type=os_type,
                )
                # Committed either way: a failed re-read is an observation that
                # must reach readiness, so it is not raised (and rolled back).
                body = {"status": "verified" if outcome.passed else "failed", **outcome.as_dict()}
                code = EXIT_OK if outcome.passed else EXIT_REFUSED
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
