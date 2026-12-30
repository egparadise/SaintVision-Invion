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


## When the installation window has also expired

A replacement signature alone cannot renew a batch. Capture the signed
predecessor checkpoint first. Put it in the successor draft, then use
node_transition_pack.py with the same still-valid offline public material and
a new output directory. Inspect the fresh batch ID, digest, installation
deadline and final policy hashes. Sign that new approval. Run supersede and
then adopt-batch with the new bundle. Both re-read the relevant DB state.
Adoption verifies the nonce and TLS pin of every device whose channel already
advanced and carries forward its committed version. It journals only that
verified set. Install and stage the remaining devices, then commit. A mixed
fleet must retain its approved keys, final policy, reservations and channel
targets. Changed payload, expired serving leaf or missing live proof stops the
procedure. Device claims and terminal markers use atomic publication; exact
claim replay is safe following a process loss.

## Delayed enrollment

Commit switches nodes 2, 3 and 4. Enroll node 1 when ready. Keep servicing
and renewing the registered identities while the fifth machine awaits installation.
A deferred slot reserves its unique node ID and network endpoint in the database;
both signed CSR and leaf digests are null. It can neither register nor take another
slot's identity. A four-node system remains incomplete.

Once a deferred device has an independently verified CSR and initial certificate,
create a successor with the original ID and endpoint and both digests. Run
checkpoint, sign the measured predecessor and run supersede. The transaction
transfers the original reservation and binds the digests once. A previously
bound credential is immutable. An unbound slot needs no installed-device mount:
the checkpoint explicitly requires both registration and channel to be absent.
All installed roles use their individually signed paths.

After the switch, retain the committed batch digest. Succession rechecks the
new installed chain and current control credential, key-role separation and the
signed versions, pins, endpoints and live nonce responses of registered devices.
This supports a normally renewed fleet: capture its current evidence in the
new approval. If its state changes after signing, stop and obtain a fresh
checkpoint. Enroll only the outstanding slot. Complete requires all five
registrations and five fresh authenticated responses. An expired or unreachable
registered device requires separate recovery before approving this handover.

The offline issuance grant precedes signing a leaf. The later serving grant
binds the resulting exact leaf bytes, installation window and executable.
Issue near the planned maintenance window and recheck remaining time before
starting. Delayed approval never extends certificate validity.

## Individually preserved registrations

Before migration, reconcile every registration against a device and its independently documented origin. If an unlinked registration cannot be identified, stop. A stale heartbeat alone does not identify its origin. Keep the original source documents and measurements in the private approval directory.

For each confirmed offline registration that must be preserved, prepare one JSON grant using the fields in `tools/node_preserved_registration.py`. Reapply `preserve_registration.sql` transactionally to install the revision ledger and guards. Run `python tools/node_preserved_registration.py --state STATE --inspect NODE` on the backup host to measure the row in a read-only snapshot. Finish any active handover for that scope before admission. Record the reason and hash the private identity evidence. Two distinct approvers, each different from the requester, independently verify the source and sign the purpose string, one NUL byte, and the exact grant bytes. Install their public keys and SPKI pins independently in the verifier's protected trust directory. Store detached signatures as a JSON map from approver identifiers to hexadecimal signatures. Never include these operating documents in a public commit.

After review, install the ledger and permanent guards from `preserve_registration.sql` as the schema owner. Invoke `python tools/node_preserved_registration.py --state STATE --approval GRANT --signatures SIGNATURES --identity-evidence EVIDENCE` from the reviewed tools directory. A successful transaction records both signatures and the exact row digest. If any check fails, roll back the whole transaction and reconcile the inventory again.

Every membership addition and regular batch rechecks the preserved registration in the same tenant and epoch. An unchanged preservation survives subsequent generations and the admission grant's expiry. Retain the two independently installed verification keys and pins. Later checks verify the original signatures against the recorded admission time. No new signatures are needed for the four- and five-device stages in that scope. A changed row, new association, or changed epoch requires investigation before proceeding. Retain the audit and protection triggers through rollback. Keep the preserved row out of scheduling, resume, identity reuse and the count of active devices.

After an additive schema change, inspect the same row again. The proposal contains the predecessor grant digest, column names and types, and a digest of the values. Each approver must inspect the new values on the protected database before signing the rebind grant. Keep raw values out of exported evidence. A type change, renamed column, or removed column requires a separate migration. Preserve all prior grants and revisions when rolling back and keep the v2 verifier installed.

## Replace an expired addition approval

Read the locked operation's admission phase, original grant digest and optional prepared handover receipt. Obtain a new detached signature for purpose `saintvision/node-membership-addition-succession/v1`. Keep the operation ID, tenant, epoch, generation, previous archive, complete member sets, added identity and certificate unchanged. Bind the predecessor grant digest and exact phase. When a successor batch was already prepared, bind its candidate digest and the SHA-256 of the stored node evidence. Otherwise use JSON null for both. The expiry must still be in the future.

Run the packaged `node_membership_claim.py --replace-approval --state STATE --approval SUCCESSOR --signature SIGNATURE` under the same operator account. This transaction rechecks the reservation, inventory, channel state and pending batch, records the supersession, and changes the accepted grant digest. After it commits, use the new files with the regular handover command and `--resume`. If the receipt is stale, measure the current phase again and obtain a fresh signature. Keep the original evidence for audit.
