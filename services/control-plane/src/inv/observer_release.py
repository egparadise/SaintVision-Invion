"""PC3 observer configuration and process health. Never log connection data."""

from datetime import datetime, timezone
import os
from pathlib import Path
from uuid import UUID

from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID
import psycopg

from .db import Database
from .identity import strict_object, trusted_file
from .node_transport import NodeTLSClient

ROOT = Path("/run/saintvision-observer")
PULSE = Path("/run/observer-health/last")


def client(root=ROOT):
    config = strict_object(trusted_file(root / "observer.json"))
    if set(config) != {"tenantId"}:
        raise ValueError()
    for name in ("key.pem", "ca.pem", "client.pem", "observer.json"):
        info = (root / name).lstat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o777 != 0o600 or not trusted_file(root / name):
            raise ValueError()
    return str(UUID(config["tenantId"])), NodeTLSClient(
        ca_file=root / "ca.pem", certificate_file=root / "client.pem",
        key_file=root / "key.pem", timeout=5,
    )


def database():
    path = ROOT / "runtime.dsn"
    info = path.lstat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o777 != 0o600:
        raise ValueError()
    raw = trusted_file(path).decode().strip()
    if not raw:
        raise ValueError()
    dsn = psycopg.conninfo.make_conninfo(raw, connect_timeout=2, tcp_user_timeout=2000)
    return Database(dsn, recovery_epoch=os.environ["INV_RECOVERY_EPOCH"]), dsn


def credentials(db):
    tenant, tls = client()
    leaf = x509.load_pem_x509_certificate(trusted_file(ROOT / "client.pem"))
    names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    usages = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    if (names.get_values_for_type(x509.UniformResourceIdentifier) !=
            [f"spiffe://saintvision.ai/tenant/{tenant}/control-plane/epoch/{db.recovery_epoch}"]
            or ExtendedKeyUsageOID.CLIENT_AUTH not in usages
            or not leaf.not_valid_before_utc <= datetime.now(timezone.utc) < leaf.not_valid_after_utc):
        raise ValueError()
    return tenant, tls, leaf.not_valid_after_utc


def verify_database(db, tenant):
    with db.transaction(tenant) as conn:
        if not conn.execute("SELECT 1 FROM inv.tenants WHERE tenant_id=%s", (tenant,)).fetchone():
            raise ValueError()
        if not conn.execute("SELECT pg_has_role(current_user,'inv_kernel','USAGE') AS ok").fetchone()["ok"]:
            raise ValueError()
        for table in ("nodes", "node_resource_snapshots", "node_channels", "node_probes"):
            conn.execute("SELECT node_id FROM inv." + table + " LIMIT 0")


class DuplicateObserver(Exception):
    pass


def singleton(dsn, tenant):
    # A dedicated session holds the lock without keeping a transaction open.
    conn = psycopg.connect(dsn, autocommit=True, connect_timeout=2, tcp_user_timeout=2000,
                           options="-c statement_timeout=1500")
    try:
        if not conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", ("inv.observer:" + str(UUID(tenant)),)
        ).fetchone()[0]:
            raise DuplicateObserver()
        return conn
    except Exception:
        conn.close()
        raise


def heartbeat():
    from time import monotonic

    pending = PULSE.with_suffix(".tmp")
    pending.write_text(str(monotonic()))
    pending.replace(PULSE)
