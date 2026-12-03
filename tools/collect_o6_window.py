"""Capture an O6 window from an explicitly authorized disposable loopback database.

Set INV_O6_READER_DSN to a PostgreSQL URI with an explicit numeric loopback
address, port, dedicated login and database, without query parameters. The
administrator binds this login to the tenant and grants inv_o6_reader plus
SELECT on public.alembic_version and EXECUTE on pg_catalog.pg_control_system().
capture requires an explicit database name and left-endpoint mode. verify checks
the original capture against its committed producer and migration in this repo.
The digest detects drift, and is not a signature or operational acceptance.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.operational_evidence import (
    LABEL_PATTERN,
    input_binding_sha256,
    sha256_text,
    write_evidence,
)

SOURCE = "0c20b6c3bc4f79f57c962ecb4c6fe41b284755de"
REVISION = "0071_outbox_failure_journal"
SQL_PATH = "services/control-plane/src/inv/migrations/0071_outbox_failure_journal.sql"
SQL_SHA = "ee17c9d40e2606913d6a409098d11f848ac6b0c865d3b0db74217d48d9c659e5"
SUMMARY_SHA = "12cef1440adc743fc17739dac6ad04afe112b8875206bf770c2bf188db2f495f"
HELPER_SHA = "6398a2e93ee6f89ea1fdf8f8a4e845305e7ed3564984212a17eac041cdf3428f"
PRODUCER_PATH = "tools/collect_o6_window.py"
SCHEMA = "o6-disposable-window:1"
COUNTS = {
    "episodes",
    "credited",
    "unresolved",
    "raw_exits",
    "missing_audits",
    "later_decisions",
    "post_discard_exits",
    "carryover_closed",
    "unknown_age_entries",
    "opening_backlog",
}
EXIT_COUNTS = {"updates", "deletions", "after_discard", "carryover"}
PINS = {
    "migrationCommit": SOURCE,
    "migrationRevision": REVISION,
    "migrationSha256": SQL_SHA,
    "summaryDefinitionSha256": SUMMARY_SHA,
    "bindingDefinitionSha256": HELPER_SHA,
}
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z")
HEX = re.compile(r"[a-f0-9]{64}")


def require(condition):
    if not condition:
        raise ValueError("O6 evidence contract violation")


def timestamp(value):
    require(isinstance(value, str) and TIME.fullmatch(value))
    return dt.datetime.fromisoformat(value[:-1] + "+00:00")


def utc(value):
    require(value.tzinfo is not None)
    return (
        value.astimezone(dt.timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    )


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], stderr=subprocess.DEVNULL)


def check_source(commit):
    require(isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit))
    git("merge-base", "--is-ancestor", SOURCE, commit)
    require(hashlib.sha256(git("show", commit + ":" + SQL_PATH)).hexdigest() == SQL_SHA)
    recorded = git("show", commit + ":" + PRODUCER_PATH)
    require(recorded == Path(__file__).read_text(encoding="utf-8").encode("utf-8"))
    return hashlib.sha256(recorded).hexdigest()


def connection_options(dsn, database):
    from psycopg.conninfo import conninfo_to_dict
    from urllib.parse import urlsplit

    require(re.fullmatch(r"(inv_backend_test_|inv_test_|o6_fixture_)[a-z0-9_]{4,48}", database))
    u = urlsplit(dsn)
    require(u.scheme == "postgresql" and not u.query and not u.fragment)
    opts = conninfo_to_dict(dsn)
    require(
        set(opts) <= {"user", "password", "host", "port", "dbname"}
        and opts.get("user")
        and opts.get("port")
    )
    require(opts.get("dbname") == database and ipaddress.ip_address(opts["host"]).is_loopback)
    # Set hostaddr explicitly: libpq otherwise also consumes PGHOSTADDR.
    require(not any(os.environ.get(k) for k in ("PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")))
    return dict(opts, hostaddr=opts["host"], connect_timeout=5, options="")


def check_shape(value, keys):
    require(type(value) is dict and set(value) == keys)


def validate(receipt):
    check_shape(
        receipt,
        {
            "schema",
            "targetClass",
            "status",
            "acceptanceClaim",
            "pins",
            "producerCommit",
            "producerSha256",
            "database",
            "readerSha256",
            "tenantSha256",
            "window",
            "startedAt",
            "finishedAt",
            "summary",
            "bindingSha256",
        },
    )
    require(
        receipt["schema"] == SCHEMA
        and receipt["targetClass"] == "disposable_fixture"
        and receipt["status"] == "RECORDED_ONLY"
        and receipt["acceptanceClaim"] is False
    )
    require(
        receipt["pins"] == PINS
        and receipt["producerSha256"] == check_source(receipt["producerCommit"])
    )
    db = receipt["database"]
    check_shape(
        db, {"databaseIdentitySha256", "databaseNameSha256", "databaseOid", "isolation", "readOnly"}
    )
    for v in (
        db["databaseIdentitySha256"],
        db["databaseNameSha256"],
        receipt["readerSha256"],
        receipt["tenantSha256"],
    ):
        require(type(v) is str and HEX.fullmatch(v))
    require(type(db["databaseOid"]) is str and re.fullmatch(r"[1-9][0-9]{0,9}", db["databaseOid"]))
    require(db["isolation"] == "read committed" and db["readOnly"] is True)
    w = receipt["window"]
    check_shape(w, {"start", "end", "includeStart"})
    lo, hi = timestamp(w["start"]), timestamp(w["end"])
    require(
        type(w["includeStart"]) is bool
        and lo <= hi <= timestamp(receipt["startedAt"]) <= timestamp(receipt["finishedAt"])
    )
    s = receipt["summary"]
    check_shape(s, COUNTS | {"coverage_complete", "coverage_start", "raw_exits_by_exit_time"})
    x = s["raw_exits_by_exit_time"]
    check_shape(x, EXIT_COUNTS)
    for v in [*(s[k] for k in COUNTS), *x.values()]:
        require(type(v) is int and 0 <= v < 2**63)
    watermark = timestamp(s["coverage_start"])
    require(watermark <= timestamp(receipt["finishedAt"]) and type(s["coverage_complete"]) is bool)
    if s["coverage_complete"]:
        require(watermark <= lo and not s["missing_audits"] and (lo < hi or w["includeStart"]))
    classified = s["credited"] + s["unresolved"] + s["raw_exits"]
    require(0 <= s["episodes"] - classified <= s["missing_audits"])
    total = x["updates"] + x["deletions"]
    require(x["carryover"] <= total and x["after_discard"] <= total)
    require(total - x["carryover"] == s["raw_exits"] + s["post_discard_exits"])
    require(
        s["later_decisions"] <= s["unresolved"] and s["post_discard_exits"] <= x["after_discard"]
    )
    require(
        receipt["bindingSha256"]
        == input_binding_sha256({k: v for k, v in receipt.items() if k != "bindingSha256"})
    )


def capture(*, database, tenant, start, end, include_start):
    import psycopg

    opts = connection_options(os.environ["INV_O6_READER_DSN"], database)
    tenant = UUID(str(tenant))
    lo, hi = timestamp(start), timestamp(end)
    require(lo <= hi and type(include_start) is bool)
    require(not git("status", "--porcelain").strip())
    commit = git("rev-parse", "HEAD").decode().strip()
    producer = check_source(commit)
    with psycopg.connect(**opts) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
        conn.execute("SET LOCAL search_path=pg_catalog,pg_temp")
        conn.execute("SET LOCAL statement_timeout='10s'")
        conn.execute("SET LOCAL TIME ZONE 'UTC'")
        conn.execute("SET LOCAL DateStyle='ISO, YMD'")
        name, oid, cluster, user, role_oid, started, isolation, readonly, eligible = conn.execute(
            """
            SELECT current_database(), d.oid::text, s.system_identifier::text, session_user,
                   r.oid::text, clock_timestamp(), current_setting('transaction_isolation'),
                   current_setting('transaction_read_only')='on',
                   session_user=current_user AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb
                     OR r.rolreplication OR r.rolbypassrls) AND pg_has_role(r.oid,'inv_o6_reader','USAGE')
                     AND NOT EXISTS (SELECT FROM pg_roles g WHERE g.oid<>r.oid AND
                         pg_has_role(r.oid,g.oid,'MEMBER') AND g.rolname<>'inv_o6_reader')
                     AND NOT has_any_column_privilege(r.oid,'o6.journal','SELECT')
                     AND NOT has_any_column_privilege(r.oid,'public.outbox_events','SELECT')
            FROM pg_database d, pg_roles r, pg_control_system() s
            WHERE d.datname=current_database() AND r.rolname=session_user
              AND inet_server_addr()=%s::inet AND inet_client_addr() <<= %s::inet
        """,
            (
                opts["hostaddr"],
                "127.0.0.0/8" if ipaddress.ip_address(opts["host"]).version == 4 else "::1/128",
            ),
        ).fetchone()
        require(
            name == database
            and eligible
            and readonly
            and isolation == "read committed"
            and hi <= started
        )
        require(
            conn.execute("SELECT version_num FROM public.alembic_version").fetchall()
            == [(REVISION,)]
        )
        require(conn.execute("""
            SELECT proowner='inv_o6_guard'::regrole AND prosecdef
            FROM pg_proc WHERE oid='o6.window_summary(uuid,timestamptz,timestamptz,boolean)'::regprocedure
        """).fetchone() == (True,))
        for signature, expected in (
            ("o6.window_summary(uuid,timestamptz,timestamptz,boolean)", SUMMARY_SHA),
            ("o6.require_binding(uuid,text)", HELPER_SHA),
        ):
            (definition,) = conn.execute(
                "SELECT pg_get_functiondef(%s::regprocedure)", (signature,)
            ).fetchone()
            require(sha256_text(definition) == expected)
        (summary,) = conn.execute(
            "SELECT o6.window_summary(%s,%s,%s,%s)", (tenant, lo, hi, include_start)
        ).fetchone()
        (finished,) = conn.execute("SELECT clock_timestamp()").fetchone()
    summary["coverage_start"] = utc(dt.datetime.fromisoformat(summary["coverage_start"]))
    identity = sha256_text("\0".join((cluster, name, oid)))
    receipt = {
        "schema": SCHEMA,
        "targetClass": "disposable_fixture",
        "status": "RECORDED_ONLY",
        "acceptanceClaim": False,
        "pins": dict(PINS),
        "producerCommit": commit,
        "producerSha256": producer,
        "database": {
            "databaseIdentitySha256": identity,
            "databaseNameSha256": sha256_text(name),
            "databaseOid": oid,
            "isolation": isolation,
            "readOnly": readonly,
        },
        "tenantSha256": sha256_text(str(tenant)),
        "readerSha256": sha256_text("\0".join((identity, user, role_oid))),
        "window": {"start": start, "end": end, "includeStart": include_start},
        "startedAt": utc(started),
        "finishedAt": utc(finished),
        "summary": summary,
    }
    receipt["bindingSha256"] = input_binding_sha256(receipt)
    validate(receipt)
    return receipt


def publish(receipt, directory, label):
    require(type(label) is str and LABEL_PATTERN.fullmatch(label))
    validate(receipt)

    def markdown(r):
        s = r["summary"]
        rows = [f"| {key} | {s[key]} |" for key in sorted(COUNTS)]
        rows.extend(
            f"| Exit time / {key} | {s['raw_exits_by_exit_time'][key]} |"
            for key in sorted(EXIT_COUNTS)
        )
        return "\n".join(
            [
                "# Disposable O6 window",
                "",
                f"{r['window']['start']} through {r['window']['end']}. Left endpoint included: {r['window']['includeStart']}.",
                f"Coverage complete: {s['coverage_complete']}. Coverage began at {s['coverage_start']}.",
                "",
                "| Measure | Count |",
                "| --- | ---: |",
                *rows,
                "",
                "Exit-time carryover and after-discard counts are subsets of updates and deletions.",
                f"Receipt binding: {r['bindingSha256']}. Operational O6 remains unregistered.",
                "",
            ]
        )

    return write_evidence(receipt, directory, label, render_markdown=markdown)


def read_original(path):
    def unique_object(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs))
        return result

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


class ReceiptParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid O6 evidence arguments; see --help.\n")


def main(argv=None):
    parser = ReceiptParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    cap = sub.add_parser("capture")
    cap.add_argument("--authorize-disposable-db", required=True)
    cap.add_argument("--tenant", required=True)
    cap.add_argument("--start", required=True)
    cap.add_argument("--end", required=True)
    cap.add_argument("--left", choices=("included", "excluded"), required=True)
    cap.add_argument("--out-dir", type=Path, required=True)
    cap.add_argument("--label", required=True)
    sub.add_parser("verify").add_argument("receipt", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "verify":
            validate(read_original(args.receipt))
        else:
            receipt = capture(
                database=args.authorize_disposable_db,
                tenant=args.tenant,
                start=args.start,
                end=args.end,
                include_start=args.left == "included",
            )
            publish(receipt, args.out_dir, args.label)
    except Exception:
        print(
            "O6 evidence refused: invalid source, authorization, window, observation or output",
            file=sys.stderr,
        )
        return 2
    print("RECORDED_ONLY")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
