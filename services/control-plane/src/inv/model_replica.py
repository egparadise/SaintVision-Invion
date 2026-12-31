"""Live contribution proofs supplement the PC3 execution snapshot."""

import time

from .errors import DomainError
from .model_manifest import ConfiguredModelVerifier, rejected
from .model_source import capture_channels
from .node_channels import assert_channel, proof
from .storage_sampling import SampleItem, new_challenge, verify_sample


def while_busy(call, *args, **kwargs):
    # A worker admits only one sample at a time. Concurrent retries of a
    # sealed request may wait briefly for that slot, never for DB locks.
    for delay in (0.02, 0.04, 0.08, 0.16, None):
        try:
            return call(*args, **kwargs)
        except DomainError as error:
            if error.code != "NODE-0050" or delay is None:
                raise
            time.sleep(delay)


class SignedModelVerifier(ConfiguredModelVerifier):
    def __init__(self, client, **kwargs):
        super().__init__(**kwargs)
        self.client = client


def capture_replica_channels(conn, verifier, db, locations):
    if not isinstance(verifier, SignedModelVerifier):
        return ()
    if verifier.client is None:
        rejected()
    return capture_channels(conn, db.tenant if hasattr(db, "tenant") else
                            conn.execute("SELECT current_setting('inv.tenant_id') AS t").fetchone()["t"],
                            db.recovery_epoch, locations)


def replica_challenge(channel, project, run_id, locations):
    rows = [r for r in locations if r.node_id == channel.node_id]
    if len(rows) != 1 or rows[0].relative_path != "data.bin":
        rejected()
    row = rows[0]
    return new_challenge(
        channel=channel, project_id=project, run_id=run_id,
        contribution_id=row.contribution_id, root_version=row.contribution_version,
        catalogued=1, items=(SampleItem(row.location_id, row.location_version,
                                        row.relative_path, row.byte_size, row.sha256),),
    )


def verify_replica_channels(verifier, principal, project, run_id, locations, channels):
    if isinstance(verifier, SignedModelVerifier) and (
        not channels or {c.node_id for c in channels} != {r.node_id for r in locations}
    ):
        rejected()
    for channel in channels:
        if channel.tenant_id != str(principal.tenant_id):
            rejected()
        challenge = replica_challenge(channel, project, run_id, locations)
        envelope, der = while_busy(verifier.client.storage_sample, channel, challenge)
        result = verify_sample(challenge, envelope, certificate_der=der)
        if not result.sample_healthy or result.sampled != 1 or result.examined != 1:
            rejected()


def recheck_replica_channels(conn, channels):
    if len(channels) < 2:
        for channel in channels:
            assert_channel(conn, channel)
        return
    # Take all channel locks in node order before sampling the database clock.
    # A slow lock acquisition must not hide an expired certificate.
    rows = {row["node_id"]: row for row in conn.execute(
        """SELECT * FROM inv.node_channels WHERE node_id=ANY(%s)
           ORDER BY node_id COLLATE "C" FOR SHARE""",
        (sorted({c.node_id for c in channels}),),
    ).fetchall()}
    now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    for channel in channels:
        row = rows.get(channel.node_id)
        if not row or not row["enabled"] or row["certificate_not_after"] <= now or proof(row) != channel:
            raise DomainError("NODE-0033", "Node channel authority changed or expired", 403)
