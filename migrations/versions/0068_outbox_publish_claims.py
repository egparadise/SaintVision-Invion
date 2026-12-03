"""Fence outbox settlements with a publish claim identity (0068).

Until now a publisher's settlement (``mark_published`` / ``mark_publish_failed``)
was keyed on the row's status alone.  A report issued for one delivery attempt
could therefore land on a later one: a late acknowledgement after another
publisher re-claimed the row, a duplicate callback after the attempt was already
recorded, or a report from before an audited O6 requeue arriving after it.  No
existing column can tell those apart -- ``publish_attempts`` restarts at 0 on
requeue, so it does not identify an attempt.

Two nullable columns carry the identity of the current claim:

* ``publish_claim_id``  -- an opaque random token issued by
  ``claim_pending_events``.  A settlement must present it, and consumes it in the
  same ``UPDATE`` that records the outcome.
* ``publish_claimed_at`` -- database time of the claim, for the lease after
  which another publisher may take the row over (issuing a new token, which
  invalidates the old one).

Two checks keep the pair coherent and make a claim exist only on a ``pending``
row, so parking a row (``failed``) or publishing it must clear the claim, and an
audited requeue starts with no claim:

* ``(publish_claim_id IS NULL) = (publish_claimed_at IS NULL)``
* ``publish_claim_id IS NULL OR status = 'pending'``

Existing rows receive NULL in both columns, which satisfies both checks; no row
is rewritten and no data is lost.  ``outbox_events`` is granted to the
application role at table level (0002), so the new columns need no grant.

Reversible, and PRESERVED in the AC-11 fixture manifest, in the same way as
0053/0062: the downgrade refuses while any row carries a claim, naming the rows,
and otherwise drops the checks and two columns that are then NULL everywhere, so
nothing is discarded.  To downgrade, stop the publishers and settle or release
their claims first (a reviewed data fix may clear an abandoned claim; its row is
then simply claimed again, and consumers deduplicate republishes, ADR-007).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0068_outbox_publish_claims"
down_revision = "0067_audit_reader_revoke"
branch_labels = None
depends_on = None

TABLE = "outbox_events"
#: Short names; the metadata naming convention adds the ``ck_outbox_events_`` prefix.
CLAIM_COMPLETE = "publish_claim_complete"
CLAIM_PENDING_ONLY = "publish_claim_pending_only"

#: Rows whose claim the downgrade would discard; ten identities are enough to act on.
CLAIMED = f"""
SELECT outbox_id
  FROM {TABLE}
 WHERE publish_claim_id IS NOT NULL
 ORDER BY outbox_id
 LIMIT 10
"""


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("publish_claim_id", sa.String(64), nullable=True))
    op.add_column(TABLE, sa.Column("publish_claimed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        CLAIM_COMPLETE,
        TABLE,
        "(publish_claim_id IS NULL) = (publish_claimed_at IS NULL)",
    )
    op.create_check_constraint(
        CLAIM_PENDING_ONLY,
        TABLE,
        "publish_claim_id IS NULL OR status = 'pending'",
    )


def downgrade() -> None:
    context = op.get_context()
    if not context.as_sql:
        claimed = op.get_bind().exec_driver_sql(CLAIMED).fetchall()
        if claimed:
            listed = ", ".join(row[0] for row in claimed)
            raise RuntimeError(
                f"outbox event(s) still carry a publish claim ({listed}); dropping "
                f"{TABLE}.publish_claim_id would discard it silently and a late report "
                "would settle the row without a claim check. Stop the publishers and let "
                "them settle, or clear abandoned claims with a reviewed data fix, then run "
                "this again."
            )
    op.drop_constraint(CLAIM_PENDING_ONLY, TABLE, type_="check")
    op.drop_constraint(CLAIM_COMPLETE, TABLE, type_="check")
    op.drop_column(TABLE, "publish_claimed_at")
    op.drop_column(TABLE, "publish_claim_id")
