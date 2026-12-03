"""Fence outbox settlements with a publish claim identity (0069).

Numbered after the workspace migration 0068_first_workspace_intent so that the
chain stays linear (0067 -> 0068 workspace -> 0069 claims -> 0070 O6 authority);
it was first drafted as 0068_outbox_publish_claims, which no shared database
carries.  Its parent is the accepted workspace migration at
96afd799d49717fd40e4ddabd538d82accbe1958, which refuses every downgrade, so this
migration's reversibility ends at 0068_first_workspace_intent.

Until now a publisher's settlement (``mark_published`` / ``mark_publish_failed``)
was keyed on the row's status alone.  A report issued for one delivery attempt
could therefore land on a later one: a late acknowledgement after another
publisher re-claimed the row, a duplicate callback after the attempt was already
recorded, or a report from before an audited O6 requeue arriving after it.  No
existing column can tell those apart -- ``publish_attempts`` restarts at 0 on
requeue, so it does not identify an attempt.

Three nullable columns carry the identity of the current claim:

* ``publish_claim_id``  -- an opaque random token issued by
  ``claim_pending_events``.  A settlement must present it, and consumes it in the
  same ``UPDATE`` that records the outcome.
* ``publish_claimed_at`` -- database time of the claim.
* ``publish_claim_expires_at`` -- end of the lease issued with the claim.  Only
  after it may another publisher take the row over (issuing a new token, which
  invalidates the old one).  Storing the expiry makes takeover follow the lease
  the current claimant was given, not whatever lease a contender asks for.

Three checks keep the columns coherent and make a claim exist only on a
``pending`` row, so parking a row (``failed``) or publishing it must clear the
claim, and an audited requeue starts with no claim:

* the three columns are all NULL or all set
* ``publish_claim_expires_at >= publish_claimed_at``
* ``publish_claim_id IS NULL OR status = 'pending'``

Existing rows receive NULL in all three columns, which satisfies every check; no row
is rewritten and no data is lost.  ``outbox_events`` is granted to the
application role at table level (0002), so the new columns need no grant.

Reversible, and PRESERVED in the AC-11 fixture manifest, in the same way as
0053/0062: the downgrade refuses while any row carries a claim, naming the rows,
and otherwise drops the checks and three columns that are then NULL everywhere, so
nothing is discarded.  To downgrade, stop the publishers and settle or release
their claims first (a reviewed data fix may clear an abandoned claim; its row is
then simply claimed again, and consumers deduplicate republishes, ADR-007).

The guard is SQL, not Python, so it is enforced the same way online and in an
offline ``alembic downgrade --sql`` script: the generated script carries the
check ahead of the drops, inside the migration transaction.  It takes an ACCESS
EXCLUSIVE lock first, so no claim can be issued between the check and the drop,
and turns ``row_security`` off for the check, so a role subject to the table's
forced row-level security fails instead of seeing no rows and passing.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0069_outbox_publish_claims"
down_revision = "0068_first_workspace_intent"
branch_labels = None
depends_on = None

TABLE = "outbox_events"
#: Short names; the metadata naming convention adds the ``ck_outbox_events_`` prefix.
CLAIM_COMPLETE = "publish_claim_complete"
CLAIM_PENDING_ONLY = "publish_claim_pending_only"
CLAIM_LEASE_ORDERED = "publish_claim_lease_ordered"

#: Refuse the downgrade while any row carries a claim, naming up to ten of them.
#: Runs as SQL in both online and offline (``--sql``) mode.
DOWNGRADE_GUARD = f"""
DO $guard$
DECLARE
    claimed text;
BEGIN
    LOCK TABLE public.{TABLE} IN ACCESS EXCLUSIVE MODE;
    PERFORM set_config('row_security', 'off', true);
    SELECT string_agg(held.outbox_id::text, ', ' ORDER BY held.outbox_id)
      INTO claimed
      FROM (SELECT outbox_id
              FROM public.{TABLE}
             WHERE publish_claim_id IS NOT NULL
             ORDER BY outbox_id
             LIMIT 10) AS held;
    IF claimed IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'object_in_use',
            MESSAGE = format(
                'outbox event(s) still carry a publish claim (%s); dropping '
                'publish_claim_id would discard it silently and a late report would '
                'settle the row without a claim check', claimed),
            HINT = 'Stop the publishers and let them settle, or clear abandoned claims '
                   'with a reviewed data fix, then run this again.';
    END IF;
END
$guard$
"""


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("publish_claim_id", sa.String(64), nullable=True))
    op.add_column(TABLE, sa.Column("publish_claimed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        TABLE, sa.Column("publish_claim_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        CLAIM_COMPLETE,
        TABLE,
        "(publish_claim_id IS NULL) = (publish_claimed_at IS NULL) "
        "AND (publish_claim_id IS NULL) = (publish_claim_expires_at IS NULL)",
    )
    op.create_check_constraint(
        CLAIM_LEASE_ORDERED,
        TABLE,
        "publish_claim_expires_at IS NULL OR publish_claim_expires_at >= publish_claimed_at",
    )
    op.create_check_constraint(
        CLAIM_PENDING_ONLY,
        TABLE,
        "publish_claim_id IS NULL OR status = 'pending'",
    )


def downgrade() -> None:
    op.execute(DOWNGRADE_GUARD)
    op.drop_constraint(CLAIM_PENDING_ONLY, TABLE, type_="check")
    op.drop_constraint(CLAIM_LEASE_ORDERED, TABLE, type_="check")
    op.drop_constraint(CLAIM_COMPLETE, TABLE, type_="check")
    op.drop_column(TABLE, "publish_claim_expires_at")
    op.drop_column(TABLE, "publish_claimed_at")
    op.drop_column(TABLE, "publish_claim_id")
