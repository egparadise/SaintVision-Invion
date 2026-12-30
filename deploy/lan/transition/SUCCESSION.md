# Resuming an unfinished node CA transition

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

Before the first record, stop writers and establish the restricted connection window.
The transition operator checks session visibility with its current effective role.
Verify effective usage of PostgreSQL's statistics reader for this session. A role
membership that requires a role switch leaves other sessions' activity hidden.
On the control database, the PostgreSQL 16 installation DBA runs `VACUUM (FREEZE)`
outside a transaction, then `CHECKPOINT`, and disconnects before baseline, dump,
seal and insert. This uses the DBA's existing privileges to vacuum all relations
and issue a checkpoint. Keep application grants and server autovacuum settings intact.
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

Complete the independent PC3 backup and verify its restore first. Only after that check succeeds, and before writing the first transition record, stop ordinary writers and fence admission for the admission backup. On PC3, the PostgreSQL 16 installation DBA completes `VACUUM (FREEZE)` outside a transaction, then `CHECKPOINT`, and closes the preparation connection before capturing the first baseline. Keep cluster autovacuum settings unchanged. Take a new baseline and a new protected backup, validate the backup and compare the complete inventory, rows, sequences and WAL position. Keep the ordinary writer fence in place throughout.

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

Stop immediately on `DURING_SCAN_CHANGE`, even if a WAL write is suspected.
Only `INTERVENING_WAL` follows a complete equal inventory and data comparison.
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
until its archive is settled, its sole successor settles, or a signed v3
withdrawal closes that exact interrupted attempt after isolation and expiry.
A successor alone never releases the gate. Check the live floor again before
taking any action. All normal clear approvals and restore checks still apply.

The fleet function owner cannot log in. It has UPDATE(node_id) on inv.nodes
solely for the row lock because this table has no dedicated lock column.
The installed function never changes the identifier.

A freshly signed floor from the serving device is required before resuming the
same authority or approving its single successor. If the process dies after
replacing the policy or after stopping the fixed container, retain the disk,
journal, container ID and CP attempt. Keep assignment closed. A stopped device
cannot produce that floor. Isolate it and obtain the signed interrupted-device
withdrawal after expiry. The three signers bind the attempt ID, grant digest and
stopped interval. The CP commits withdrawal and the terminal link together.
Re-enrollment requires the vacated slot and a fresh identity, key and certificate.
Field rollout remains blocked pending the five-device replacement rehearsal.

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
