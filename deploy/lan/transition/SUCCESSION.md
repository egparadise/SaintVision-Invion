# Resuming an unfinished node CA transition

Use a reviewed verifier on the control host and on each node. Keep the existing
operator public key installation independent of every proposal. This ledger
schema is for a fresh, independently reviewed installation. An older installed
ledger needs a separately reviewed migration before use.

1. Freeze operator writes to every device configuration. Expose the five actual
   configuration directories under the installed trust directory's
   `device-views/node1` through `device-views/node5` using authenticated,
   read-only Linux mounts. Verify each remote host identity, export path and
   read-only flags independently. Include unregistered machines. An empty
   directory is meaningful only on the corresponding verified device.
   Keep the mounts live and the freeze in effect until the handover finishes.
2. Run `node_transition.py checkpoint --predecessor OLD --approval OLD_PLAN
   --signature OLD_SIG --state STATE --bundle BUNDLE`. This read-only command
   prints the public evidence to be inspected locally. Verify device identity,
   leaf, CA and policy hashes against each machine and its expected installation
   stage. Check the DB channels, registration, reservations, journal and CP
   public material. Stop on an unexpected value, missing mount, stale export,
   changed reservation, or disputed installation state.
3. Copy the original plan, keep its immutable fields, use a fresh operation
   UUID and a short validity window, and put the exact checkpoint result in
   `succession`. Independently sign those exact bytes using the original
   domain separator and the separately held operator key. Run
   `node_transition.py supersede` with the new approval, detached signature,
   state and bundle. The verifier re-reads all five mounts, takes database
   locks, checks the predecessor digest and phase and transfers reservations
   and public preimages in one transaction. A completed operation is final.
4. Confirm the two ledger rows, predecessor link and reservation owner. Place
   the new signed approval on each node through the approved delivery path.
   A pre-transition node uses the normal verify, restart and receipt steps.
   An already installed node can emit a fresh receipt when its actual installed
   files match the newly signed checkpoint. Reconfirm the live TLS probe at
   stage. Resume the first incomplete action with the current authorization.
5. Keep the old approval and all evidence for audit. A further interruption
   can be handled with another independently signed checkpoint and new UUID.
   A changed plan or missing reliable preimage requires independent recovery
   review. An expired predecessor grants no continuing execution authority.

Both scope locks are released by PostgreSQL on process loss. The enrollment
delivery can be replayed after the database commits. The registration guard
blocks new registrations, identity rewrites, deletions and truncation during
the transition. Normal authenticated heartbeat updates remain available. Protective changes to offline, draining and quarantined status remain available.
Before uninstalling guards, confirm there are zero unfinished scopes and
archive the ledger and preimages under the approved retention policy.
