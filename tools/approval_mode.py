"""Show or change who may approve: two independent people, or one designated operator.

Only the database installer runs the commands that write. `prepare-enable` reads the database and
writes the document the owner signs; `sign-enable` needs no database. Neither changes anything.
"""
import argparse
from base64 import b64decode, b64encode
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

from cryptography.exceptions import InvalidSignature
import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "deploy/lan")]
from node_overlap_authorization import public_key, utc  # noqa: E402
from node_overlap_recovery import canonical  # noqa: E402
from node_transition_approval import TRUST, digest, unique  # noqa: E402

PURPOSE = "saintvision/approval-mode/v1"
DOMAIN = PURPOSE.encode() + b"\0"
FIELDS = {"purpose", "tenant", "previousVersion", "operatorPersonId", "operatorSubject", "operatorClientId",
          "measurementId", "measurementResultSha256", "receiptSpki", "decisionSha256", "reason", "expires"}
HEX = re.compile(r"[0-9a-f]{64}")
LIFETIME = timedelta(hours=24)


class Refused(ValueError):
    """Carries a fixed code. Never a credential, a path or an account name."""


def need(condition, code):
    if not condition:
        raise Refused(code)


def uuid(value):
    try:
        need(str(UUID(value)) == value, "INVALID_INPUT")
    except (TypeError, ValueError, AttributeError) as exc:
        raise Refused("INVALID_INPUT") from exc
    return value


def sentence(value):
    need(isinstance(value, str) and 1 <= len(value.strip()) <= 300 and value.isprintable(), "REASON_REQUIRED")
    return value.strip()


@contextmanager
def installer(conn, tenant, *, read_only=False):
    with conn.transaction():
        if read_only:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("SET LOCAL search_path=pg_catalog,pg_temp")
        need(conn.execute("""SELECT (rolsuper OR rolbypassrls) AND current_user=session_user
            AND current_user NOT IN ('inv_app','inv_kernel') FROM pg_roles WHERE rolname=current_user""").fetchone()[0],
             "INSTALLATION_OPERATOR_REQUIRED")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        yield


def parse(raw):
    """The exact signed bytes, every field present and of its one form."""
    need(len(raw) <= 16384, "INVALID_DOCUMENT")
    try:
        doc = json.loads(raw, object_pairs_hook=unique)
        need(isinstance(doc, dict) and set(doc) == FIELDS and canonical(doc) == raw, "INVALID_DOCUMENT")
        for key in ("tenant", "operatorPersonId", "measurementId"):
            uuid(doc[key])
        for key in ("measurementResultSha256", "receiptSpki", "decisionSha256"):
            need(isinstance(doc[key], str) and HEX.fullmatch(doc[key]), "INVALID_DOCUMENT")
        for key in ("operatorSubject", "operatorClientId"):
            need(isinstance(doc[key], str) and doc[key] and doc[key].isprintable(), "INVALID_DOCUMENT")
        need(type(doc["previousVersion"]) is int and doc["previousVersion"] >= 0, "INVALID_DOCUMENT")
        need(doc["purpose"] == PURPOSE and sentence(doc["reason"]) == doc["reason"], "INVALID_DOCUMENT")
        need(isinstance(doc["expires"], str), "INVALID_DOCUMENT")
        utc(doc["expires"])
    except (ValueError, TypeError, RecursionError) as exc:
        raise Refused("INVALID_DOCUMENT") from exc
    return doc


def verify(raw, signature, trust):
    """The owner's pinned key for this purpose only. A key with another duty is not accepted."""
    doc = parse(raw)
    try:
        key, pin = public_key(trust / "approval-mode", "owner.pub", "owner.spki-sha256")
        signed = b64decode(signature, validate=True)
        need(b64encode(signed).decode("ascii") == signature, "INVALID_SIGNATURE")
        key.verify(signed, DOMAIN + raw)
        pins = {role: public_key(trust / "issuance", role + ".pub", role + ".spki-sha256")[1]
                for role in ("bootstrap", "product", "transfer")}  # a missing one cannot be told apart, so it refuses
    except (InvalidSignature, ValueError, OSError) as exc:
        raise Refused("INVALID_SIGNATURE") from exc
    need(len({pin, *pins.values()}) == 4, "KEY_HAS_ANOTHER_DUTY")
    need(pins["product"] == doc["receiptSpki"], "RECEIPT_KEY_DIFFERS")
    return doc


def status(conn, tenant):
    with installer(conn, tenant, read_only=True):
        row = conn.execute("""SELECT approval_mode,approval_mode_version,kill_switch FROM inv.tenant_controls
            WHERE tenant_id=%s""", (tenant,)).fetchone()
        need(row, "TENANT_NOT_FOUND")
        changes = conn.execute("""SELECT version,mode,changed_at,changed_by,reason,document_sha256,operator_person_id::text
            FROM inv.approval_mode_changes WHERE tenant_id=%s ORDER BY version""", (tenant,)).fetchall()
        last = changes[-1][:2] if changes else (0, "independent-two")
        unused = conn.execute("""SELECT
            (SELECT count(*) FROM inv.approval_requests WHERE tenant_id=%(t)s AND status IN ('pending','approved')
               AND expires_at>clock_timestamp())
            +(SELECT count(*) FROM inv.containment_approvals WHERE tenant_id=%(t)s AND status IN ('pending','approved')
               AND expires_at>clock_timestamp())
            +(SELECT count(*) FROM inv.git_operations WHERE tenant_id=%(t)s AND phase='pending'
               AND expires_at>clock_timestamp())""", {"t": tenant}).fetchone()[0]
        closed = conn.execute("SELECT closed_at FROM inv.bootstrap_closures WHERE tenant_id=%s", (tenant,)).fetchone()
        return dict(mode=row[0], version=row[1], historyIntact=[x[0] for x in changes] == list(range(1, len(changes) + 1))
                    and last == (row[1], row[0]), admissionClosed=row[2], unusedApprovals=unused,
                    firstCertificatePathClosedAt=closed and closed[0].isoformat(),
                    changes=[dict(version=v, mode=m, changedAt=at.isoformat(), changedBy=by, reason=why,
                                  documentSha256=sha, operatorPersonId=person)
                             for v, m, at, by, why, sha, person in changes])


def prepare(conn, tenant, user, measurement, receipt_spki, decision, reason, hours):
    need(re.fullmatch(r"usr_[0-9A-HJKMNP-TV-Z]{26}", user) and HEX.fullmatch(receipt_spki) and 1 <= hours <= 24,
         "INVALID_INPUT")
    with installer(conn, tenant, read_only=True):
        row = conn.execute("""SELECT c.approval_mode_version,g.person_id::text,g.subject_id,q.operator_client_id,
              q.result_sha256,clock_timestamp()
            FROM inv.tenant_controls c
            JOIN inv.business_subjects b ON b.tenant_id=c.tenant_id AND b.user_id=%s AND b.enabled
            JOIN inv.operator_grants g ON g.tenant_id=c.tenant_id AND g.subject_id=b.subject_id AND g.enabled AND g.can_approve
            JOIN inv.login_measurements q ON q.tenant_id=c.tenant_id AND q.measurement_id=%s AND q.passed
              AND q.operator_person_id=g.person_id AND q.operator_subject=g.subject_id
            WHERE c.tenant_id=%s AND c.approval_mode='independent-two'""", (user, measurement, tenant)).fetchone()
        need(row, "OPERATOR_OR_MEASUREMENT_NOT_READY")
    raw = canonical(dict(purpose=PURPOSE, tenant=tenant, previousVersion=row[0], operatorPersonId=row[1],
                         operatorSubject=row[2], operatorClientId=row[3], measurementId=measurement,
                         measurementResultSha256=row[4], receiptSpki=receipt_spki, decisionSha256=digest(decision),
                         reason=sentence(reason), expires=(row[5] + timedelta(hours=hours)).astimezone(timezone.utc).isoformat()))
    parse(raw)
    return raw


def enable(conn, tenant, raw, signature, confirm, trust=None):
    need(confirm == digest(raw), "CONFIRM_THE_DOCUMENT_HASH")
    doc = verify(raw, signature, trust or TRUST)
    need(doc["tenant"] == tenant, "OTHER_TENANT")
    with installer(conn, tenant):
        version = conn.execute(
            "SELECT inv.change_approval_mode(%s,'single-operator',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,session_user)",
            (tenant, doc["previousVersion"], doc["operatorPersonId"], doc["operatorSubject"], doc["operatorClientId"],
             doc["measurementId"], doc["measurementResultSha256"], doc["receiptSpki"], raw, signature,
             doc["reason"])).fetchone()[0]
        # Read after the lock was taken, so waiting for it cannot outlive the document.
        now: datetime = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        need(now < utc(doc["expires"]) <= now + LIFETIME, "DOCUMENT_EXPIRED")
    return dict(mode="single-operator", version=version, documentSha256=confirm)


def restore(conn, tenant, version, reason):
    with installer(conn, tenant):
        after = conn.execute("SELECT inv.change_approval_mode(%s,'independent-two',%s,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,"
                             "%s,session_user)", (tenant, version, sentence(reason))).fetchone()[0]
    return dict(mode="independent-two", version=after)


def close_bootstrap(conn, tenant, trust=None):
    from node_issuance_authority import close_bootstrap as close
    with installer(conn, tenant):
        user = conn.execute("SELECT session_user").fetchone()[0]
        return close(conn, tenant, user, trust or TRUST)


def close_admission(conn, tenant, reason):
    with installer(conn, tenant):
        gate = conn.execute("SELECT inv.close_admission(%s,%s,session_user)", (tenant, sentence(reason))).fetchone()[0]
    return dict(admissionClosed=True, gateVersion=gate)


def sign(raw, key):
    """`key` is the unlocked owner key. What is signed is shown first, so nothing is signed unseen."""
    doc = parse(raw)
    print(json.dumps(doc, ensure_ascii=False, indent=2), file=sys.stderr)
    return b64encode(key().sign(DOMAIN + raw)).decode("ascii")


def write(path, data):
    with open(path, "xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused("INVALID_INPUT")


def arguments():
    parser = Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    def command(name, *required, help):
        sub = commands.add_parser(name, help=help, allow_abbrev=False)
        for option in required:
            sub.add_argument("--" + option, required=True)
        return sub
    command("status", "tenant", help="show the mode and every change")
    sub = command("prepare-enable", "tenant", "user-id", "measurement", "receipt-spki", "decision", "reason", "out",
                  help="write the document the owner signs; changes nothing")
    sub.add_argument("--hours", type=int, default=12)
    command("sign-enable", "document", "key", "out", help="sign that document with the owner's locked key; no database")
    command("enable-single", "tenant", "document", "signature", "confirm", help="let the one signed operator approve")
    sub = command("restore-two", "tenant", "reason", help="go back to two independent people")
    sub.add_argument("--version", type=int, required=True, help="the current version shown by status")
    command("close-bootstrap", "tenant", help="close the first certificate path for good")
    command("close-admission", "tenant", "reason", help="close admission when approval is unavailable; never opens it")
    return parser


def run(args):
    if args.command == "sign-enable":
        from node_issuance_authority import unlock
        write(args.out, sign(Path(args.document).read_bytes(), lambda: unlock(Path(args.key))).encode())
        return dict(signed=True)
    tenant = uuid(args.tenant)
    need(os.environ.get("INV_PROVISION_DSN"), "DSN_REQUIRED")
    with psycopg.connect(os.environ["INV_PROVISION_DSN"], autocommit=True) as conn:
        if args.command == "status":
            return status(conn, tenant)
        if args.command == "prepare-enable":
            raw = prepare(conn, tenant, args.user_id, uuid(args.measurement), args.receipt_spki,
                          Path(args.decision).read_bytes(), args.reason, args.hours)
            write(args.out, raw)
            return dict(documentSha256=digest(raw))
        if args.command == "enable-single":
            return enable(conn, tenant, Path(args.document).read_bytes(),
                          Path(args.signature).read_bytes().decode("ascii"), args.confirm)
        if args.command == "restore-two":
            return restore(conn, tenant, args.version, args.reason)
        if args.command == "close-bootstrap":
            return close_bootstrap(conn, tenant)
        return close_admission(conn, tenant, args.reason)


def main(argv=None):
    try:
        print(json.dumps(run(arguments().parse_args(argv)), ensure_ascii=False))
        return 0
    except Refused as exc:
        reason = str(exc)
    except psycopg.Error as exc:
        # These messages are fixed sentences of 0091. Anything else may carry connection details.
        reason = (exc.diag.message_primary if exc.sqlstate in ("SA083", "SA084", "SA085")
                  else "BUSY_TRY_AGAIN" if exc.sqlstate == "55P03" else "CHECK_CONNECTION_AND_INPUT")
    except (ValueError, OSError, KeyError, ImportError):
        reason = "CHECK_CONNECTION_AND_INPUT"
    print(json.dumps({"refused": reason}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
