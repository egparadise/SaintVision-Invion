# Authenticated business inventory

Apply 0087 after the 0085 revision at integration. Claude A replaces the temporary
0082 parent. There is no 0086. Refresh the combined policy, census and pins on
that exact graph and rerun both the node transition and five-device suites.

The inventory key is the pair of tenant and device identifiers. Names and
addresses never establish a binding. A successful TLS probe records the channel
version and fingerprint in the same update as the heartbeat. The optional
catalogue step runs after commit, locks the node before its channel, and has a
50 ms lock timeout and 250 ms statement timeout. A failed projection logs only a
category and is retried at the next observation. Existing links require no write.
The immutable link records the DB login and time. It conveys no scheduling right.

* Initial transition and membership expansion use the exact current certificate
  and version in closed_node_steps, joined to the completed operation for the
  tenant and epoch. node_transition_closure closes the initial nodes and later
  retirements. node_batch_bridge records the added member at handover.
* The replacement path uses replacement_enrollments with signed readiness and
  the withdrawal in the same tenant and epoch. The old identity stays retired.
* A regular renewal requires the exact verified finalize scope in 0076. A new
  recovery epoch requires a new matching observation and current closing proof.
  Recovery preflight only checks the epoch. It cannot create that proof.
* Install the transition ledger before rotation on site. Without it an initial
  audited version 1 is eligible. The rotation tool can overlap policies without
  this ledger, so it is impossible to distinguish that interval until the
  current channel changes. After a version change confirmation is required.
  Old observations never follow the new channel. Partial or unreadable ledger
  objects block availability.

For a legacy record set INV_NODE_OPERATOR_DSN to the trusted inventory operator
connection. Run `python tools/link_business_node.py --tenant UUID` to list
unlinked records. Add `--node ID` to compare both records. Check identity, OS,
certificate and versions, then repeat with `--confirm DIGEST`. The digest
excludes the changing heartbeat times. The command rechecks the current channel,
freshness and reported OS under locks. No manual grant goes to the web roles.

Business reads show availabilityReason and kernelStatus. CPU and memory come
from authenticated snapshots no older than 15 seconds. Pool estimates are bounded
by project access, offers, observed usage and unreleased reservations. No disk or
GPU spare is inferred from legacy declarations. Registration and activation
recheck the live node and OS. Activation changes catalogue metadata only.
