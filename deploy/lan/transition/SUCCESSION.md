# Resuming an unfinished node CA transition

Before a transition or renewal run `pause --supervision-only`. For a planned outage drill use `pause` to disable supervision and stop the container. After settlement re-pin the current credentials with a fresh authenticated heartbeat. See [fixed-node boot and daily checks](NODE-BOOT.md).

**Permanent device failure blocks the whole renewal.** Revoking a certificate before
preparation disables its channel, but preserves the registration and the preceding
batch membership. After the control plane commits, retirement requires a signed final
receipt from every original member. Preserve the control commitment, device closures,
and audit history. All leaves in the batch share a deadline. Waiting for one leaf to
expire can take all devices offline. The current R3 authority change requires its
original three rotation slots and two enrollment slots. It cannot recover an arbitrary
surviving subset. A separately reviewed departure procedure is required before rollout.

## Selecting the floor observation

Offline R3 uses the approved backup, ledger and fixed device evidence through
baseline, seal, first record and begin. An expired or stopped predecessor can enter
this procedure. After the replacement starts, the packaged worker invokes
`observe-floor` with a fresh nonce. Its fixed-layout observer requires the
installed image executable to be owned by UID 0, PID 1 to serve as UID 1000,
and the private journal to be owned by UID 1000. It verifies the signed layout,
generation, executable hash and live policy floor.

For a separate legacy plain renewal, run
`python tools/node_plain_floor.py --container CID --tenant TENANT --node NODE --epoch EPOCH --nonce NONCE`
on the Linux Docker host before preparing renewal material. Use the full
container ID and a fresh random 32-byte nonce encoded as lowercase hex.
Verify the node signature and nonce using the existing renewal verifier.
The command checks the running executable, PID and journal owners before
invoking the legacy observer. A mismatch blocks plain renewal. Preserve the
running container. A copy with identical bytes has a different inode and cannot
attest that PID. The compatibility test starts a disposable process from a
staged executable. Its proof applies only to that process.

A replaced node signs version 3 of the observation. The earlier renewal tool
accepts only version 2 and stops without writing anything. Prepare every renewal
after the transition with `tools/lan_pilot.py` from the package that
`tools/package_normal_renewal.py` assembles, not with the unassembled file of this
repository. Hold normal renewal until every device of the batch has finished the
transition. Never use both tools in one batch and never retry with the earlier one.

Before the first record, stop writers and establish the restricted connection window.
The transition operator checks session visibility with its current effective role.
Verify effective usage of PostgreSQL's statistics reader for this session. A role
membership that requires a role switch leaves other sessions' activity hidden.
Then the PostgreSQL 16 installation DBA prepares the server, outside a transaction:

1. Connect to each database that accepts connections, the control database included,
   and run `VACUUM (FREEZE, ANALYZE)` and then `VACUUM (FREEZE)`. The guard compares
   the WAL position of the whole server, and an automatic analyze that is already due
   would otherwise start during a scan. ANALYZE rewrites `pg_statistic`, so that table
   needs the second pass.
2. Run `CHECKPOINT`.
3. Read whether automatic maintenance is still running. Start only when this prints 0.
   Otherwise wait and read it again. Never cancel a worker.

   ```sql
   SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'autovacuum worker';
   ```

4. Disconnect before baseline, dump, seal and insert.

This uses the DBA's existing privileges to vacuum all relations and issue a
checkpoint. Keep application grants and server autovacuum settings intact. Automatic
maintenance can still start later. The scan is then refused, which is safe. When the
rules in "Backup retry limit before the first database record" permit another attempt,
repeat this whole preparation first. When they do not, stop.
The first scan coincided with page-pruning WAL in the synthetic fleet. Its source
has not been established.

On a preparation error, keep writers stopped. From a separate DBA session, commit
`ALTER ROLE … NOLOGIN PASSWORD NULL` for the temporary login, terminate its sessions
with `pg_terminate_backend(pid, 5000)`, and check `pg_stat_activity` again for other
sessions in the target database. Coordinate their closure with the maintenance owner.
Check NOLOGIN and zero sessions before restoring the saved connection permissions and
connection limit. Reconcile a lost insert response first. If there is no first record,
restart at preparation with a new credential, baseline and backup. A committed first
record requires forward recovery. See [the restore guard procedure](../node-restore-guard.md).

Use a reviewed verifier on the control host and on each node. Keep the existing
operator public key installation independent of every proposal. This ledger
schema is for a fresh, independently reviewed installation. An older installed
ledger needs a separately reviewed migration before use.

## Installing the database guards

Schedule a maintenance window and verify the private backup and independent review before the one-time installation. Use the approved package from its read-only checkout and verify its commit through the independent review record. A DBA connects directly to the intended primary through a protected libpq service entry. Use peer authentication or a mode-0600 password file. Keep passwords and connection strings out of arguments, chat, logs and shell tracing. Set the service name in the session and run `python tools/install_transition_guards.py --ledger-owner APPROVED_ROLE`. End the DBA session after the command. The command returns zero only after commit.

The ledger owner must already have CREATE on the target database. The installer refuses existing namespaces, event triggers, untrusted table owners and conflicting reader roles. The DBA session uses the restricted role for the pinned ledger DDL, then takes ownership of those objects in the same transaction before installing the guards. The application keeps its existing grants. The maintenance operator retains data access to the reviewed ledgers. Its DDL rights stop at the protected objects. Existing installations require separate migration review. A refusal rolls back the complete installation.

A PostgreSQL table owner can disable a trigger on that table. The installation checks that the DBA owns each affected application table and that the ledger owner lacks trigger privileges. Protect DBA and table-owner credentials outside the application. On normal rollback retain the immutable ledger, tenant policies and guards. Physical removal in a disposable restore test requires the table owner's authority. The installation grant does not authorize removing guards from a production database.

### Application rights of the transition operator

On revision 0091, run the guard installer first. It grants the operator access to the ledgers
and reads needed to check channel history, retired registrations and renewal departures.
The DBA then applies the following additional grants with `psql -v operator=APPROVED_ROLE` on the
control database before starting the transition.

```sql
-- transition operator rights
GRANT USAGE ON SCHEMA inv TO :"operator";
GRANT pg_read_all_stats TO :"operator" WITH INHERIT TRUE, SET FALSE;
GRANT SELECT (tenant_id,resource_id,node_id) ON inv.resources TO :"operator";
GRANT SELECT (tenant_id,resource_id,released_at) ON inv.resource_leases TO :"operator";
GRANT SELECT (tenant_id,project_id,run_id,node_id,command_id,claim_id) ON inv.tool_claims TO :"operator";
GRANT SELECT (tenant_id,command_id,claim_id) ON inv.node_stop_receipts TO :"operator";
GRANT SELECT (tenant_id,node_id,phase) ON inv.execution_deliveries TO :"operator";
GRANT SELECT (tenant_id,project_id,run_id,state) ON inv.runs TO :"operator";
GRANT SELECT (tenant_id,node_id,node_state) ON inv.execution_sessions TO :"operator";
GRANT SELECT,INSERT,UPDATE ON inv.nodes,inv.node_channels TO :"operator";
GRANT INSERT (tenant_id,node_id) ON inv.node_controls TO :"operator";
GRANT SELECT,UPDATE (singleton) ON inv.control_epoch TO :"operator";
GRANT INSERT ON inv.node_channel_audit TO :"operator";
GRANT USAGE ON ALL SEQUENCES IN SCHEMA inv TO :"operator";
```

Save the block as a file, apply it in one transaction with
`psql --single-transaction -v ON_ERROR_STOP=1 -v operator=APPROVED_ROLE -f FILE`, and then read the
result back. This query changes nothing:

```sql
-- transition operator check
SELECT c.relname, string_agg(a.attname, ',' ORDER BY a.attname) AS readable
FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
WHERE c.relnamespace='inv'::regnamespace AND c.relkind='r'
  AND c.relname NOT IN ('nodes','node_channels','control_epoch')
  AND has_column_privilege(:'operator', c.oid, a.attnum, 'SELECT')
GROUP BY 1 ORDER BY 1;
```

After both steps the query must print exactly these rows. A missing column stops the transition later. An additional table
or column means the role has a right that this procedure did not give; find out why first.

```text
execution_deliveries|node_id,phase,tenant_id
execution_sessions|node_id,node_state,tenant_id
node_channel_audit|action,certificate_sha256,node_id,recorded_at,tenant_id,version
node_stop_receipts|claim_id,command_id,tenant_id
project_nodes|enabled,node_id,tenant_id
renewal_departure_closures|archive,archive_sha,authorization_id,closed_at,epoch,tenant
renewal_departures|applied_at,approval,approval_sha,authorization_id,batch_sha,epoch,generation,original_commit,previous_sha,removed_node,revoked_version,signatures,tenant
resource_leases|released_at,resource_id,tenant_id
resources|node_id,offered,resource_id,tenant_id
runs|project_id,run_id,state,tenant_id
tool_claims|claim_id,command_id,node_id,project_id,run_id,tenant_id
```

The unfinished work check uses the seven column grants in the DBA block. The full result above
also includes the reads installed for founding and renewal. Stop on any difference.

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

For the integrated release, upgrade through 0088 before inspection. Use the
current inspector and packaged verifier together. On the original seven-column
schema the v2 grant is unchanged. From 0087 the initial grant also signs the
exact ten-column `columns` map returned by `--inspect`. Include it verbatim.
The channel-less row must retain NULL observed_version, NULL
observed_certificate and true link_guard at every inventory check. A live
device retains its previous observation until a successful authenticated
heartbeat writes the channel version and certificate together. A staged
rotation alone is insufficient. The lock guard stays true.

An existing seven-column approval on an upgraded DB needs the signed
predecessor-bound rebind below. Do not drop fields, edit an old approval or
ignore schema drift. Stop on any unrecognized initial column or type.

Before migration, reconcile every registration against a device and its independently documented origin. If an unlinked registration cannot be identified, stop. A stale heartbeat alone does not identify its origin. Keep the original source documents and measurements in the private approval directory.

For each confirmed offline registration that must be preserved, prepare one JSON grant using the fields in `tools/node_preserved_registration.py`. Verify that the revision ledger and permanent guards were created by the reviewed installer. A previously installed v1 ledger requires its separately reviewed upgrade. Run `python tools/node_preserved_registration.py --state STATE --inspect NODE` on the backup host to measure the row in a read-only snapshot. Finish any active handover for that scope before admission. Record the reason and hash the private identity evidence. Two distinct approvers, each different from the requester, independently verify the source and sign the purpose string, one NUL byte, and the exact grant bytes. Install their public keys and SPKI pins independently in the verifier's protected trust directory. Store detached signatures as a JSON map from approver identifiers to hexadecimal signatures. Never include these operating documents in a public commit.

The one-time installer creates the ledger and permanent guards. Invoke `python tools/node_preserved_registration.py --state STATE --approval GRANT --signatures SIGNATURES --identity-evidence EVIDENCE` from the reviewed tools directory. A successful transaction records both signatures and the exact row digest. If any check fails, roll back the whole transaction and reconcile the inventory again.

Every membership addition and regular batch rechecks the preserved registration in the same tenant and epoch. An unchanged preservation survives subsequent generations and the admission grant's expiry. Retain the two independently installed verification keys and pins. Later checks verify the original signatures against the recorded admission time. No new signatures are needed for the four- and five-device stages in that scope. A changed row, new association, or changed epoch requires investigation before proceeding. Retain the audit and protection triggers through rollback. Keep the preserved row out of scheduling, resume, identity reuse and the count of active devices.

After an additive schema change, inspect the same row again. The proposal contains the predecessor grant digest, column names and types, and a digest of the values. Each approver must inspect the new values on the protected database before signing the rebind grant. Keep raw values out of exported evidence. A type change, renamed column, or removed column requires a separate migration. Preserve all prior grants and revisions when rolling back and keep the v2 verifier installed.

## Replace an expired addition approval

Read the locked operation's admission phase, original grant digest and optional prepared handover receipt. Obtain a new detached signature for purpose `saintvision/node-membership-addition-succession/v1`. Keep the operation ID, tenant, epoch, generation, previous archive, complete member sets, added identity and certificate unchanged. Bind the predecessor grant digest and exact phase. When a successor batch was already prepared, bind its candidate digest and the SHA-256 of the stored node evidence. Otherwise use JSON null for both. The expiry must still be in the future.

Run the packaged `node_membership_claim.py --replace-approval --state STATE --approval SUCCESSOR --signature SIGNATURE` under the same operator account. This transaction rechecks the reservation, inventory, channel state and pending batch, records the supersession, and changes the accepted grant digest. After it commits, use the new files with the regular handover command and `--resume`. If the receipt is stale, measure the current phase again and obtain a fresh signature. Keep the original evidence for audit.


## Linux custody on a Windows-hosted device

Before registering a Windows-hosted slot, run `node_linux_custody.py host --config CONFIG --state STATE` as root in the Linux namespace that actually owns the Docker bind sources. Keep the JSON in a private root-owned file. Repeat with `--before PRIVATE_FILE` after a separately authorized Linux VM restart. Verify UID 0 for the config source and UID 1000 for the state, key and journal. A changed inode requires signed relocation. Windows ACLs and a running Windows Docker service do not establish these Linux properties.

On the control host, verify the remote export identity through the authenticated transport, then run `node_linux_custody.py view --mount SLOT_VIEW`. Compare the public CA, leaf and policy digests to the independently measured device. For an unregistered slot the leaf can be absent, so a matching empty directory cannot establish the remote identity. Record both checks privately before enrollment. If either measurement is unavailable, keep that slot pending while previously closed devices continue their signed renewal schedule.

After the first committed transition record the expired predecessor certificates cannot restore authenticated service. Preserve the database, device journal, job files and container. Use a current successor approval to finish the interrupted step. A stopped node remains unavailable until its exact signed runtime and journal have been checked and restarted. Treat a corrupt database as a separate owner-led disaster recovery decision. Reject old approval generations following restoration.

## Backup retry limit before the first database record

Complete the independent PC3 backup and verify its restore first. Only after that check succeeds, and before writing the first transition record, stop ordinary writers and fence admission for the admission backup. On PC3, the PostgreSQL 16 installation DBA completes the whole preparation described under "Before the first record" above: `VACUUM (FREEZE, ANALYZE)`, `VACUUM (FREEZE)`, `CHECKPOINT` and the check that no autovacuum worker is running. The DBA closes the preparation connections before capturing the first baseline and repeats the preparation before every later permitted attempt. Keep cluster autovacuum settings unchanged. Take a new baseline and a new protected backup, validate the backup and compare the complete inventory, rows, sequences and WAL position. Keep the ordinary writer fence in place throughout.

Before opening the inspection login, restore the independent archive to an isolated
target and compare the restored inventory, schema and recovery identity. The DBA
retains the original archive and records the successful rehearsal in a private
JSON report. The exact fields are `purpose` (`pc3-independent-restore/v1`),
`operation` (the approved UUID), `approvalSHA256` (approval file bytes),
`backupSHA256` (independent archive bytes), `restoreResult` (`verified`),
`databaseOid` (source integer) and `systemIdentifier` (source decimal string).
After checking the evidence separately, the installation administrator pins the
exact report bytes by writing their SHA-256 in ASCII to
`/etc/saintvision/node-transition-approval/restore-verifications/<operation>.sha256`.
Keep these input files root-owned with mode 0600 or 0400. Supply
`--independent-backup`, `--backup-sha256`, `--restore-report`, `--approval`
and `--signature` to baseline, seal and insert. Each call checks the pin,
archive and original signed approval before measurement. A new operation
requires a new verified record. The inspection dump remains separate.

A `DURING_SCAN_CHANGE` always rejects the scan. Never reuse it for seal,
insert or restore. The only optional restart check is for the first record.
Keep a single root-owned mode 0700 directory STATE per operation, with an
empty mode 0700 STATE/attempts (also the insert --attempts directory).
For attempts N=1 and 2 use fresh mode 0700 STATE/capture-N and supply
`--capture-dir STATE/capture-N` on baseline, seal and insert. Count all
attempts including INTERVENING_WAL. Keep the same STATE, approval and key.
On the third capture omit --capture-dir and stop on any refusal.

The same limit applies to HANDOFF_CHANGED only at the final pre-marker
insert check, after the sealed state matched and the sequences were rechecked.
The insert is refused. There is no review for a changed database identity,
a missing protected interval or a failure after the attempt marker.

Only immediately after a confirmed DURING_SCAN_CHANGE or eligible insert
HANDOFF_CHANGED refusal with a fresh private refused-scan file from that
invocation, have the DBA run this command against a separate
maintenance database on the same running primary. Use a protected libpq
service with read access to an already installed, trusted pg_walinspect.
Keep the inspection login unchanged and writers fenced. Never install the
extension during the window or grant the inspection login WAL access.

```sh
python tools/node_first_record_command.py review-scan --capture-dir STATE/capture-N --approval APPROVAL --guard-key KEY
```

Only exit 0 with RESTART_FROM_BASELINE_ONLY permits starting over. This
requires exactly one block-free Standby RUNNING_XACTS covering the exact
interval. A missing extension, ambiguous interval, any other WAL, existing
attempt marker, failed check or lost response means stop. Keep the old
archive and pin as rejected evidence and repeat the entire capture below,
including a fresh independent pin for the new archive. Never reuse a
restart-only file. The ordinary restore guard has no such restart path.
INTERVENING_WAL retains its separate complete comparison requirement.
The hosted expired fleet proves refusal to clear. Original service readiness,
successful authenticated heartbeats and the subsequent approved clear require
separate field evidence.

Allow one initial attempt and at most two fresh attempts in the same maintenance window. Retry only a confirmed WAL-only refusal before any transition record was written. For each retry repeat the DBA preparation, discard the failed baseline as authorization, take a new backup in a new private location and repeat all checks. Never relabel an older dump with a fresh baseline. On a row or inventory difference, loss of the fence, an unknown first-write outcome, insufficient remaining window or the third refusal, stop with assignment closed. Keep the backups and report the refusal code and elapsed time for each attempt. Reconcile uncertain commits against the operation ledger before any further action.

### Return to the original service after three refused captures

Keep assignment closed. Confirm from a fresh DBA session that the original
operation has no first record, succession, operation or reservation and that
the admission host has no insert-intent marker. Reconcile any uncertain result
before proceeding. Retain all three refusal reports, backups and pins. Close
the inspection login, clear its password, terminate its sessions and verify
zero remaining sessions. Restore the recorded database CONNECT grants and
connection limit. Check the original CP and node configuration, channel versions
and journal identities against the pre-window inventory. Start the original
services under the saved configuration and verify their original health and
authenticated heartbeats. If they were already offline or any check fails,
keep the affected assignments closed. Only after verification use the normal
two-person clear procedure for the maintenance hold created in this window.
Preserve earlier administrative blocks and quarantines. A committed first
record requires forward recovery and excludes this return procedure.

## Approvals during the maintenance window

Before containment, check outstanding work for the entire tenant. The reconciler may cancel nonterminal runs under kill. Retain claims until a real stop receipt arrives and confirm all work is settled before starting the transition. Obtain the separate two-person approval for each retained registration exclusion, then use the normal containment service to request, approve and execute tenant kill. Kill requires one requester and two additional distinct people. The same three roles are needed for clear. A successful observation may mark a node online while the tenant kill still denies dispatch.

Keep the same consumed kill approval and tenant control version through the maintenance stages. An early clear, including one followed by another kill, invalidates that window. After all five six-day certificates are finalized and the backup has been verified, obtain fresh votes for clear and execute it using the product service. For one preserved row the ordinary sequence has three approval events: one exclusion, one kill and one clear.

### Work at the restart boundary

During the CA transition the CP checks the approved tenant kill, maintenance window,
and pending work before its writes. For an ordinary rotation, batch preparation
checks the selected devices for unreleased leases, claims without stop receipts,
open deliveries and nonterminal runs. This check takes place during preparation.
An assignment can arrive after it returns if the gate is open.

The fixed worker's restart stops the pinned container, checks its identity and
exited state, starts the same container, then checks it is running. The standard
worker invokes Docker restart on its configured container. Neither local restart
queries the CP for newly admitted work. Stopping the node cancels its HTTP
execution context. Reconciliation asks Docker to stop the active job with zero
grace time. Keep dispatch closed and settle outstanding work through restart
when an uninterrupted job is required.

The default five-device checks cover busy refusal, successful short jobs on both
sides of an idle restart, and a separate cancelled job during an active restart.
The 22-second uninterrupted-job acceptance is pending long-job support. Run the
distinct workflow dispatch with `run_fleet`, `long_cpu_acceptance` and the
repository command manifest to collect its own result.

## Restoring database-scoped transition roles

The backup reader holds SELECT on every application table and sequence. The installation
also sets a default privilege, so a table, monthly partition or sequence that the installation
DBA creates later gives this reader SELECT and nothing else. Migrations need no grant for it.
A table created by another owner, or in a new schema, is not covered. Neither is an
installation made before this rule existed.

Run the profile check on the source periodically and immediately before every backup. It fails
and names what the reader lacks. Do not take the backup until it passes.

```sh
INV_AUDIT_DSN="$SOURCE_DSN" INV_TRANSITION_OPERATOR="$OPERATOR" python tools/check_transition_definer_profile.py --expect transition
```

Only when the check names missing SELECT rights, and after reviewing that list, run `sync-reader`
as a separate step. It adds exactly the missing rights and prints them. Then run the check above
again and take the backup only when it passes:

```sh
python tools/install_transition_guards.py sync-reader --ledger-owner "$OPERATOR"
```

On the live source `sync-reader` applies the installer's own rule, SELECT on every table, view
and sequence of `inv`, `public` and `sv_transition`, because `pg_dump` reads all of them. It is
wider than the fill for an existing archive described below, which never accepts a view.

Use a trusted custom-format archive and an isolated PostgreSQL 16 primary.
Provision the independently reviewed application roles, memberships, ledger
operator and shared function owners before restoration. Create a fresh target
database owned by the installation DBA with `CONNECTION LIMIT 0`. Keep
applications and dispatch stopped and other DBA sessions out of this database.
Keep the original database and its role memberships intact.

Point libpq at the new target. On another cluster, prepare archive grantees
before running `pg_restore --exit-on-error`. Use the database OID from the
verified source inventory and the operator from the installation record.

Run the three steps as one block, so that a failed step stops the ones after it. `TARGET_SERVICE`
is the name of a libpq service for the new target, and both tools use only that service. Set
`EXPECTED_TARGET_DB` and `EXPECTED_TARGET_SYSTEM_ID` from the record made when the target was
created. Never fill them in from the connection that this block is about to check. Export all
six variables first:

```sh
bash -euo pipefail -c '
  : "${OPERATOR:?}" "${SOURCE_OID:?}" "${TARGET_SERVICE:?}" "${VERIFIED_ARCHIVE:?}" "${EXPECTED_TARGET_DB:?}" "${EXPECTED_TARGET_SYSTEM_ID:?}"
  test -f "$VERIFIED_ARCHIVE"
  test ! -L "$VERIFIED_ARCHIVE"
  unset PGHOST PGHOSTADDR PGPORT PGDATABASE PGUSER PGPASSWORD
  export PGSERVICE="$TARGET_SERVICE"
  actual="$(psql -X -v ON_ERROR_STOP=1 -Atqc "SELECT current_database() || chr(124) || system_identifier::text FROM pg_control_system()")"
  test "$actual" = "$EXPECTED_TARGET_DB|$EXPECTED_TARGET_SYSTEM_ID"
  python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR" --prepare-source-oid "$SOURCE_OID"
  pg_restore --exit-on-error --dbname "service=$TARGET_SERVICE" "$VERIFIED_ARCHIVE"
  python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR"
'
```

If any step fails, do not use that target database again. Find the cause, create a new empty
target and start from the beginning.

Preparation on an empty target creates inaccessible old-name roles for every role an
installation can have, including the overlap roles. `--archive-has-overlap` is still accepted
and changes nothing. Each placeholder carries a comment naming itself, the source and this
target. A DBA-owned database setting records their OIDs in the same transaction.
Rebinding checks the pinned function body, owner, execute ACL,
installed ledger operator and expected role grants, then transfers ownership
of the kill proof and the overlap routines, and all grants, within the restored database. It removes only the inert placeholders
recorded for this target and checks the transition definer profile in the
same transaction. Repeat the rebind command to verify the resulting state.

A dump without `--create` does not carry the rights on the database itself, so a new target
starts with PostgreSQL's default, which lets every role create temporary objects. Rebinding
removes that default from `PUBLIC`, as migration 0079 does, and nothing else. The profile check
then looks at every role that can log in and every role this project creates, including rights
that are inherited or reachable through `SET ROLE`. Superusers and the database owner have the
right by nature and are only listed. Any other holder stops the rebind. The tool never revokes
such a grant; a DBA has to find out why it exists.

### Oldest schema that can be installed on

The installation needs migration 0075, because the idle proof of a post-overlap publication reads
`inv.execution_sessions`. On an older schema it refuses and changes nothing; migrate first. An
installation made on 0074 by an earlier release holds the earlier overlap functions. No command
replaces them yet, so the profile check and a rebind refuse such a database. A rebind also refuses
any restored schema older than 0075, before it changes an owner, a right or a role.

For a fresh deployment, migrate to the approved head before installing the guards.
Before upgrading an existing installation across 0087, finish any transition and
check the installed transition profile against the target package. Stop if the
registration guard or its reader grants differ. An older guard cannot record
authenticated channel changes during a transition. A migration does not replace
that guard. Keep the original backup and require a reviewed guard upgrade before
proceeding. On 0075 through 0086 the current guard accepts the original heartbeat
columns. From 0087 it also checks the active channel and the probe consumed in
the heartbeat transaction. The registration reader cannot read probe nonces.

### Functions that keep a superuser owner

Migration 0079 fixes the name lookup path of every definer function. It does not change who
owns them. These functions are still owned by the superuser that ran the migrations, so a defect
inside one of them would have that role's rights and not only those the function needs:

- `apply_capability_offer`, `business_admin_allowed`, `business_execution_permission`
- `model_location_readiness`, `model_registry_snapshot`, `model_version_measurement`
- `node_by_certificate`, `project_kernel_link`, `subject_kernel_link`, `workspace_input_state`
- `inv.operator_quarantine_now`
- retired, without an EXECUTE grant: `apply_resource_offer`, `run_committed_outputs`

Their definitions and EXECUTE grants are pinned in `tools/definer-policy.json`, and
`tools/check_definer_functions.py` refuses any difference. Moving them to an owner with only the
needed rights is separate work and has not been done.

An archive taken while the reader lacked SELECT on newer tables is refused, and the refusal
prints `readerMissing`. Such an archive takes two separate steps. The first runs every check,
rolls all of it back and prints the list that would be filled with its SHA-256:

```sh
python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR" --list-new-table-select
```

An archive that lacks the right on a newer view, materialized view or foreign table is refused.
Review each name. Every entry must be a table, partition or sequence added after the
installation, or a `DEFAULT` entry, which stands for the default privilege that older
installations lack. A monthly partition that already existed at installation cannot be told
from a later one by the tool, so compare partition names with the installation record. Then
confirm exactly that list by its hash:

```sh
python tools/install_transition_guards.py rebind --ledger-owner "$OPERATOR" --fill-new-table-select "$CONFIRMED_SHA256"
```

The hash covers the list and the source database OID. If the list has changed, the command is
refused and nothing changes. It fills SELECT for the reader only, prints `readerFilled` and
stores the list and its hash as a comment on the new reader role. Keep both outputs with the
restore evidence. A table that existed at installation, a table outside `inv` and `public`, or
any other difference is refused in both steps.

A failed restore or rebind keeps the target closed. Retain the archive and
refusal evidence. A DBA can correct an independently verified provisioning
error and retry on a fresh target. Drop the failed target first. The next preparation for the
same source then replaces the placeholders that target left behind, provided each one carries
this tool's record of it and is still unused. A placeholder without that record, one that has
gained any right, or one whose target still exists stops the preparation. Inspect such roles
by hand. Keep partial archive restores closed.

The rehearsal removes the per-database roles it created, whether it passed or failed. It
records their names and OIDs in the transactions that create them. If one was replaced or
renamed, is used by another database or shares a membership with another role, it removes none
of them, reports why and does not pass. `sync-reader` likewise refuses a backup reader with any
membership besides its own inspection login. The rehearsal lists
other roles whose database no longer exists and never removes them, because one of them can
bypass row security. The same list is available at any time:

```sh
python tools/install_transition_guards.py list-leftover-roles
```

A rehearsal that is killed, for example by a power loss, cannot remove anything. Its closed
`inv_drill_` database and its roles stay, including one that can bypass row security. Neither
that role nor its only member can log in. The database and each role carry a record that names
their own OID, the rehearsal and whether it ran with `--keep`. Only these records identify a
rehearsal; a similar name or a closed database does not. `list-leftover-roles` shows such rehearsals
under `abandonedRehearsals`; a running one is not listed. Remove one by its number:

```sh
python tools/install_transition_guards.py reclaim-rehearsal --target-oid 12345
```

A rehearsal kept with `--keep` is listed under `keptRehearsals` instead and is refused unless
`--kept` is added after its inspection. Placeholders of a real restore are never removed here;
the next preparation for the same source replaces them. A rehearsal killed before its first
record leaves only an empty closed database, which is not listed and has to be dropped by hand.

The command refuses a running rehearsal and anything without a record, and follows
the same rules for roles as the rehearsal itself. After a problem is resolved it can be repeated.

The database rehearsal checks content, grants, the role rebind and the reviewed
definer profile before running its transactional service probes. Operational
assignment and service startup still require the separate recovery procedure.

### First release signed on the operator's Windows PC

When the backup custodian does not hold the operator key, run `node_first_release_cli.py issue`
with `--sign-exchange DIR` instead of `--operator-key`. After reading every backup it writes
`DIR/NONCE/request.json`, prints the request digest on stderr and waits with its measurement,
backups and issuance lock in place. Carry the request unchanged into a private folder under
`SaintVisionIssuance` on the Windows PC and run there:

```
python tools/node_first_release_signing.py --folder FOLDER --request-sha256 DIGEST
```

Take DIGEST from the custodian's screen, never from the carried file. Check the displayed target,
deadline and hashes, type SIGN and enter the passphrase of the existing operator key. Return
`response.json` to the same `DIR/NONCE` as a root-owned file, renamed into place once complete.
The custodian measures again, verifies the signature and then publishes the permit as before.

The permit still lives for at most five minutes from the request, including the node's own
finalization. The answer can be read only by the process that asked. After a timeout, a stopped
custodian or an interrupted signature, run `issue` again: it makes a new request, and no earlier
request or answer can be used. Each request is signed once.

### Interrupted post-overlap publication

Finish normal publication before the signed overlap deadline. Once that policy
expires, a running peer rejects the heartbeat even with the correct next client
certificate. For a first fixed publication, complete inventory, backup and
restore verification and issue the per-device first release **before** collecting
the new recovery signatures. Keep both authorizations valid. Never pre-sign a
recovery grant while waiting for a large backup to be read.

For preparation, confirmation, admission and each live apply or resume, keep
the current two-person kill in force. The CP checks its consumed votes, epoch,
tenant and visible device, then locks the device before the channels. Any open
lease, pending delivery, nonterminal claimed run or session without a stopped
state blocks recovery. Finish or reconcile that work normally and measure again.
The second transaction holds the gate and device through the synchronous host
call. Its CP-signed idle response is single-use, bound to the grant and valid
for less than 20 seconds. The worker checks the live journal before publication
and again before stop. Once the signed final floor is live no further restart
is permitted. Read-only settle, including recovery of the completion marker,
does not acquire a new stop authorization or require an idle fleet.

An expired recovery authorization is reported as OverlapGrantExpired. Never
extend its timestamps. If never admitted, prepare a new request and obtain two
fresh independent approvals and a new signature. For an admitted attempt, first
try settle against the exact archive and fresh signed final floor. Otherwise
prepare --supersedes with the prior attempt ID and obtain new approvals and a
new signature over its record and the current signed observation. Only one
such succession is permitted. Reissue an expired first release separately.
If the successor cannot finish, keep assignment closed and isolate the device.

Each SSH exchange has a 10-second connection timeout and a 120-second
client deadline. A timeout rolls back that transaction and releases its row
locks. The remote stop can still finish later. Leave dispatch closed. The
committed attempt blocks even an approved clear or a direct gate update
until its archive is settled, its sole successor settles, or a verified
regular departure closes the expired attempt of a revoked, isolated device.
A successor alone never releases the gate. Check the live floor again before
taking any action. All normal clear approvals and restore checks still apply.

The fleet function owner cannot log in. It has UPDATE(node_id) on inv.nodes
solely for the row lock because this table has no dedicated lock column.
The installed function never changes the identifier.

A freshly signed floor from the serving device is required before resuming the
same authority or approving its single successor. If the process dies after
replacing the policy or after stopping the fixed container, retain the disk,
journal, container ID and CP attempt. Keep assignment closed. A stopped device
cannot produce that floor. Revoke the lost device, isolate it and use
authorize-renewal-departure with two approvals. Confirm the attempt is in
the signed list. Settle survivor attempts before closing the departure.
Keep the slot vacant. Do not start a v3 interrupted withdrawal.

If stage stopped between the database update and journal publication, repeat
the identical stage command before a planned revocation. Never delay emergency
revocation. If already revoked with a mismatched journal, stop renewal, retain
the evidence and report it. Do not edit either record.

### Install approval trust before starting a replacement

With the replacement stopped, run the reviewed installer as root. Obtain the
public key separately and verify its SPKI SHA-256 through an independent channel.
Copying an old directory can silently change its group.

```sh
python3 tools/install_node_approval_public.py --config "$NEW_CONFIG" \
  --public-key "$APPROVAL_PUBLIC_KEY" --confirmed-spki-sha256 "$VERIFIED_SPKI"
```

The installer publishes `transition-approval` as 0:1000 mode 0750 and both
`operator.pub` and `operator.spki-sha256` as 0:1000 mode 0440. It refuses an
existing destination or a mismatched pin. On failure keep the device stopped
and check the new configuration directory and the approved key. After startup
require a successful `observe-floor` with a fresh nonce before handover.

### 교체 장비 첫 기동 중 정책 파일 게시

실행 중인 노드가 새 정책 바닥을 게시할 때에는 저널의 `.peer-policy-<십진수>` 파일 한 개를
`.peer-policy`로 바꾼다. 기동 도구는 서명된 보존 저널과 작업 파일을 다시 읽는다.
임시 파일을 관찰했으면 최대 2초 안에 그 inode가 예상 정책 내용으로 게시되고 임시 파일이 없는
두 번의 대조 결과가 일치해야 한다. 완료 기록에는 새 nonce로 관찰한 서명 바닥도 필요하다.
프로세스가 죽어 임시 파일이 남으면 기동을 거절한다. 현장에서는 정지 상태와 기존 기동 의도,
승인, 저널을 보존하고 점검한다. 임시 파일을 수동으로 지우거나 이름을 바꿔 완료 처리하지 않는다.

| Host read at a restart boundary | Evidence required before continuing |
| --- | --- |
| Initial created-container handover | Signed container and mount identity, approved public files, preserved job journal or an approved empty new journal. After start, compare the journal again and obtain a fresh signed floor. |
| Install or finalize | Compare the fixed credentials, stop the bound container, read the prior durable floor, start once and check publication of the exact active policy. |
| Resume a stopped publication | Compare stopped identity, credentials and durable floor against the frozen tuples before start. Check the exact published floor before observing the service. |
| Running resume, settlement and attestation | Validate two independently challenged observations, including the node signature, process, credentials and mount. Use the second signed observation for the caller. |

The publication deadline is two seconds. Each accepted observation requires two matching
complete reads. An exact prior floor during replacement, or a missing first floor in a
signed, previously empty journal, can precede publication. A Docker or observer error,
invalid signature, changed job record or unknown file ends the operation. Preserve the
intent and the journal for inspection if the node exits with its staging file present.

## Candidate two manual renewal window (0078)

The duty CP operator schedules the six-day leaf rotation. No timer starts it.
Use the earliest actual expiry E across the participating node and control
leaves, peer policies and issuing chain. Work backwards in UTC. Reserve B for
the *entire* measured serial batch (both publications per node, transfers,
verification, retry and recovery) and S for clock, reconciliation and incident
margin. Close admission for long work by **E minus (26 h + B + S)** at the
latest. For example with B = 2 h and S = 1 h, the latest closure is 29 h
before E, or hour 115 of a full 144 h leaf. These are illustrative budgets.
Prefer draining at the opening of the configured 72 h renewal window, around
hour 72 for a six-day leaf. That window sets the earliest permitted preparation.
Do not add it to the required remaining validity. If the allowed preparation
time is later than E minus (B + S), stop and escalate. Recompute using every
actual expiry and require enough time for the complete fleet. The CP operator
must confirm the drain with the designated administrator. The administrator
uses the ordinary approved drain procedure, preserving any earlier isolation.
If a node cannot be drained safely, defer the batch and escalate before expiry.
Never cancel a running job to meet this deadline.

The short renewal fence is separate from advance draining. It waits 60 seconds
by default and 0076 caps the wait at 15 minutes. On timeout the CP abandons
only its own waiting fence. Running work and administrative controls survive.
A fresh approved batch is required after abandonment. Once restarting begins,
failure leaves the fence closed. Resume the same attempt or complete the
two-person quarantine procedure before handoff. Inspect overdue attempts using
status. Never clear a fence simply because its deadline passed.

1. Before hold and before each exchange, verify that CP, its database and the
   device use synchronized UTC clocks and differ pairwise by at most two
   seconds. If the difference exceeds two seconds or cannot be measured,
   stop and restore time synchronization before issuing any response.
   Finish migrations through 0078 and verify the backup reader. The installer
   provisions one immutable inv.node_renewal_scopes row per publication and
   device, using the approved batch.json and rotation.json byte digests,
   signed host container ID, tenant, epoch, node, attempt UUID, target channel
   version and new node certificate DER digest. Use the overlap policy version
   and digest for install and the final pair for finalize. Bind worker_oid to
   the dedicated CP runtime login with inv_kernel and SET ROLE permission on
   inv_renewal_worker (INHERIT FALSE on the latter membership). The runtime
   cannot provision its own scope. Keep the first-transition permits unchanged.
2. From the reviewed checkout with repository, tools and services/control-plane/src
   on PYTHONPATH run python tools/node_renewal_control.py with hold, issue,
   verify, status or handoff. Every call takes --dsn-file, --tenant, --epoch,
   --node, --attempt, --batch (digest) and --publication. Protect private files
   with root ownership and mode 0600. Use a fresh root-only exchange directory.
   Supply --ca, --control-cert and --control-key for hold using the currently
   serving CP credentials. Hold probes the existing channel before pausing
   admission. If the node is down, use node recovery. A failed observation
   creates no hold. Check status after interruption. Repeat hold for the same
   waiting attempt without extending its original deadline. To give up, wait
   until status shows waiting and overdue, then run abandon with the same scope.
   It cannot release a restarting attempt or remove any administrator block.
   Proceed only when hold reports restarting.
3. Add --renewal-attempt UUID --renewal-batch /path/to/batch.json
   --stop-exchange /path/to/exchange to the fixed worker install or finalize.
   Relay the nonce.request.json to issue with --request, --exchange, --node-cert
   (currently serving leaf), --control-key and --control-cert. Transfer the
   resulting nonce.reply.json atomically. The existing CP signer uses a
   dedicated stop domain. The host checks the actual executable and journal
   with --adoption-check and accepts only completed work. No response, a
   reused nonce, clock disagreement or expiry prevents stop. Wait for the
   outstanding 20-second window to expire before requesting a fresh challenge
   for the same attempt. Preserve partial publication records for recovery.
4. After install, stage the installed node receipt before checking its channel.
   After the last reply expires run verify with --exchange, --node-cert,
   --control-key, --control-cert and --ca. Relay the new nonce.observe.json
   to the installed observe-floor command with --worker-root and --nonce.
   Return its signed JSON as nonce.floor.json. A v3 servingInstanceSHA256
   change with the same executable, target policy and authenticated heartbeat
   is required. The original servingProcessSHA256 still describes argv.
   Unchanged means no restart was proved and leaves admission closed.
   Only verified releases this renewal fence. Check other independent holds.
   Complete all installs before CP commit, then repeat for each finalize.
   For an interrupted restart, handoff requires actual approved quarantine.

| Case | Earlier acceptance | Candidate two acceptance |
| --- | --- | --- |
| Forced interruption | Renewal restarted a busy node. One cancelled receipt, exit 137 or 143 and no duplicate start were required. | A separate disposable Docker restart injects the failure. The same receipt, exit and single-start checks remain, including receipt equality after renewal. |
| Regular renewal | Idle was checked before preparation. | Hold admission, check DB sessions and adoption again, observe the job terminate before any stop, and compare its success receipt and terminal run before and after restart. |
| Wait expires | Busy preparation was refused. | Keep that refusal and also require abandonment without stop or cancellation of the active lease. |

### Whole-fleet checks for fixed workers

Keep assignment closed and every member powered throughout the overlap.
Do this for both the authorized bridge and ordinary renewal. Finish any
separately approved enrollment before gathering observations. Use the normal
package on the control plane and workers. Run with umask 077, root-owned
private directories and fresh filenames. Stop on any command failure.
Transfer proofs and grants over the existing trusted operator channel.
Never put their contents in a log.

1. Generate one fresh challenge on the control plane with
   `n=$(openssl rand -hex 32)`. On each active worker run
   `python "$NORMAL/deploy/lan/worker_leaf_rotation.py" inspect-source --worker-root "$ROOT" --nonce "$n" > "$OUT/$NODE.json"`.
   Gather exactly these files in a new directory and pass it with
   `--peer-floor-observations "$SOURCES" --peer-floor-nonce "$n"` to the
   existing batch preparation command. The service must respond over its
   current channel, be idle in the journal and database, and retain a valid
   certificate throughout overlap. Check free space of at least 64 MiB on
   each worker root, configuration and state filesystem and CP state.
   Allow at most two seconds of clock spread including probe round trips.
2. Stage the proposed files privately without installing them. Generate a
   different shared challenge `m=$(openssl rand -hex 32)` and collect
   `python "$NORMAL/deploy/lan/worker_leaf_rotation.py" inspect-install --worker-root "$ROOT" --bundle "$BATCH/nodes/$NODE" --nonce "$m" > "$OUT/$NODE.json"`
   in a new proofs directory. The worker checks the actual proposal files,
   hashes and policies against its live floor. Run on the control plane
   `python "$NORMAL/tools/node_fleet_preflight.py" --state "$STATE" --bundle "$BATCH" --proofs "$PROOFS" --nonce "$m" > "$PRIVATE/checked.json"`.
   This check must succeed for all members before the first installation.
3. Immediately before each installation, run
   `python "$NORMAL/tools/node_fleet_preflight.py" --state "$STATE" --bundle "$BATCH" --checked "$PRIVATE/checked.json" --node "$NODE" > "$PRIVATE/$NODE.permit"`.
   Add `--fleet-check "$PERMIT"` to the existing worker install command
   with that node's signed permit. Keep all stop and idle checks. The permit
   lasts 60 seconds. Repeat step 2 with fresh evidence after 600 seconds,
   using the same batch and including staged members on their new channels.

Keep the production default of 14,400 seconds. The maximum of 21,600
seconds would extend simultaneous trust in both credentials. At preparation
and collective inspection require strictly more than 600 seconds of policy
life plus 30 seconds of skew allowance, 15 seconds of preparation and
45 seconds per remaining host (20 for stop and 25 for other work).
Only the original three-host offline closure uses 15 seconds per host.
For five hosts require more than 870 seconds initially, then more than
855, 810, 765, 720 and 675 immediately before successive installations.
These are admission margins, not guarantees against an outage. If the
remaining time is insufficient, stop before the next host. Never force
an expired partial batch through commit, replacement, adoption or a full
restore. Keep dispatch closed and escalate for a separately reviewed recovery.

In disposable run 52830918964 the five serial install/stage intervals
were 23.43, 21.97, 21.98, 22.00 and 3.43 seconds. The first four took
89.38 seconds after 3.25 seconds of preparation. The fifth started with
867.37 seconds remaining, 237.37 above the 630-second policy boundary.
The 45-second regular slot reserves 21.57 seconds beyond the slowest
observed interval. The replacement fixture alone uses 960 seconds,
90 above the 870-second collective threshold. This sample measured time
only and did not pass the later withdrawal step. The overlap includes
serial staging. Waiting for real expiration plus 3,600 seconds of isolation
leaves 1,140 seconds in the 5,700-second child and 2,040 seconds in the
110-minute job for everything else. Never shorten isolation for acceptance.
