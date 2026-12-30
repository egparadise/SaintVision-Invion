# Offline operations and verification

**Permanent device failure blocks the whole renewal.** Revoking a certificate before
preparation disables its channel, but preserves the registration and the preceding
batch membership. After the control plane commits, retirement requires a signed final
receipt from every original member. Preserve the control commitment, device closures,
and audit history. All leaves in the batch share a deadline. Waiting for one leaf to
expire can take all devices offline. The current R3 authority change requires its
original three rotation slots and two enrollment slots. It cannot recover an arbitrary
surviving subset. A separately reviewed departure procedure is required before rollout.

The repository plan is a synthetic HOLD template. The recovery lead coordinates
the five device owners, the separate offline approval signer and the CA custodian.
The owner must name a custody deputy before first use. The login CA remains a
separate authority. Use an encrypted offline USB or encrypted offline vault for
each of the root and issuer. Use different media, passphrases and recovery
copies. Test opening an encrypted recovery copy offline, compare the public
pins, reseal it, record the custodian and date. Never use two writable copies
of the root issuance history concurrently. Protect offline Linux grant files
under /etc/saintvision/node-transition-approval from writes by issuance users.

| Step | Operator and command | Check and stop |
|---|---|---|
| 1 | Independent approver installs operator.pub and operator.spki-sha256 through a separate channel. | Compare the DER SubjectPublicKeyInfo SHA-256 in person. All pins are 64 lowercase hex digits without colons. Stop on any difference. |
| 2 | Root custodian runs `python ceremony.py root ROOT`. Issuer custodian runs `python ceremony.py issuer ISSUER` on separate media. | Each command needs its own signed grant binding the absolute new directory. Confirm the encrypted PKCS8 and public root or CSR. Stop on a pre-existing directory. |
| 3 | Root custodian runs `python ceremony.py sign-issuer ROOT ISSUER/request.pem CSR_SHA ROOT_DER_SHA chain.pem`. | Check the independently signed CSR and root pins and all role SPKI pins. Compare the new chain against the public record under ROOT/issued-SPKI/chain.pem. If the record is incomplete, freeze issuance and reconcile custody. If already complete, recover its public chain. |
| 4 | Device owners generate CSRs locally and sign off on the device-to-key mapping. Recovery lead assembles the private plan and both reservations. | Record all 11 distinct SPKI pins, prior leaf pins, approved chain digest, approval reference and slot identities. Verify the existing nodes' key continuity. |
| 5 | Issuer custodian runs `python prepare_leaf.py SLOT CSR CHAIN ISSUER_KEY OUTPUT CHAIN_SHA --plan PLAN --approved-plan-sha256 PLAN_SHA --old-leaf OLD` for CP and slots 2 through 4. For 1 and 5 use `--reservation BOTH --approved-reservation-sha256 BOTH_SHA` in place of `--old-leaf OLD`. | Require the isolated signed issuance grant for that slot. Confirm EKU, URI, pin, validity and IP where applicable. Stop on a mismatch. |
| 6 | Control operator uses the reviewed serving adapter, at the exact commit and executable pins in the independently reviewed release manifest. See deploy/lan/transition/SUCCESSION.md. | Require an independent rollout approval for the measured binaries, pinned public material and exact batch before serving. |
| 7 | Monitoring owner runs `python expiry.py --chain CHAIN --inventory INVENTORY` plus six `--leaf ROLE INSTALLED_PEM` and five `--policy ROLE INSTALLED_JSON` arguments. | Compare the inventory SHA-256 independently before installing expiry-inventory.sha256. Use live authenticated device mounts. Record their identities, mount times and the UTC sample time. A snapshot supports only a snapshot result. |

An independent approval signer signs the exact issuance-grant.json bytes
prefixed by UTF-8 `saintvision/offline-node-issuance/v1` and one zero byte,
using the dedicated Ed25519 approval key. Install the raw detached signature
as issuance-grant.sig. The grant contains purpose, action, state APPROVED,
activation AUTHORIZED, a UUID approvalRef, a timezone-aware expiry and bindings.
For root and issuer creation the binding is the absolute directory. Sign-issuer
binds request (CSR bytes SHA-256), root (DER cert SHA-256), issuer (SPKI
SHA-256) and a separate keyPins map in the grant. For leaf issuance the bindings
are plan, chain, reservations (null for existing identities) and slot as a
string. The signed plan includes the matching approvalRef and newAuthorityPin
(the SHA-256 of the exact PEM chain bytes). keyPins names root, issuer, login,
policy, approval, CP and device slots 1 through 5. No sample grant authorizes
a live operation.

Use a UTC clock. Run the alarm hourly and after every renewal. Alert the primary
custodian and recovery lead for exit 1, page both and the named deputy for exit
2, and alert independently if no successful invocation is seen in two hours.
CA warning is 90 days, critical is 60 days, and new leaf issuance stops at 45
days. Renew leaves and their final policies together at 72 hours remaining;
24 hours is critical. The final policy expires at the earliest approved leaf
expiry. The separate short installation window is at most four hours. No
standalone 48-hour policy reissue is required by this plan.

When the fifth device has no key yet, the protected offline issuer grant and
the independently pinned issuance plan may explicitly declare
`"deferredEnrollment":["5"]`. Keep the slot 5 key pin, CSR digest and SPKI
digest null. Still reserve both distinct equipment identities and endpoints.
The other ten signing, trust and device roles retain their full pairwise key
checks. The ceremony refuses to issue for the deferred identity. To issue its
first leaf, obtain a fresh, fully bound approval and verify its SPKI is unique
across all eleven roles. Obtain the subsequent serving approval after issuance.

### First closure and recurring renewal

The recovery owner schedules the first closure in the same
maintenance window as the CA transition. Issue the initial control-plane and
three replacement leaves with at most 72 hours of encoded validity, including
clock skew. Keep the assignment writer stopped through the three-device and
four-device closures and the first five-device closure. Open assignment only
after checking the backups and all five final receipts for the six-day leaves.
The per-device two-person resume policy remains in force. A heartbeat alone
does not establish readiness to open assignment.

| Last closed batch | Next action | Deadline with a fresh issuer |
|---|---|---|
| Initial three-device transition | Close the first three-device normal renewal before enabling assignment | Eligible immediately. At most 71 h 55 min remain after issuance. |
| Three-device renewal | Enroll the first additional device and close the four-device renewal | Eligible immediately. Stop before the earliest current expiry. |
| Four-device renewal | Enroll the final device under its own approval and close the five-device renewal | Same 71 h 55 min maximum from the latest issuance. |
| First five-device renewal | Run one more five-device renewal and close on six-day leaves | Eligible immediately while the short leaves are valid. |
| Final five-device renewal | Continue normal six-day renewal | With full-term leaves the next window opens about 71 h 55 min after issuance and closes about 143 h 55 min after issuance. |

For a fixed-layout device, verify both the signed container layout and the signed host binding before every renewal. The recovery owner checks both approval expiries at the daily certificate check and obtains fresh signatures before either expires. Both signatures must remain valid through observation and finalization.

Read the actual certificate times for every node and the control plane.
The checks apply to each member of the proposed batch. Its window opens
when every pair's earlier leaf expiry is within 72 hours; its deadline is
the earliest expiry across the fleet. Issuer expiry or a shorter leaf can
shorten these intervals. The approval expiry can be earlier still. If the final device
is delayed, renew the existing closed cohort while eligible and before the
deadline. Obtain a fresh membership approval bound to the resulting closed
batch before claiming the addition. An already claimed or enrolled addition
requires its supported succession procedure.

For each subsequent six-day cohort, the recovery owner checks the earliest
node or control-plane expiration each day. Starting 72 hours before expiration,
run the normal batch, confirm all final receipts and authenticated heartbeats,
and record the next deadline. Finish before expiration. The expiry checker is
an alert, and this procedure relies on an operator to execute renewal. If the
window is missed, keep assignments closed for affected devices, preserve the
current journals, establish which leaves and authorities expired, and use the
separately authorized recovery path appropriate to that state. Never label an
expired partial batch complete.

Before the first closure, a full database restore is only eligible after
checking for intervening work, leases, results and approval records. An unknown
count stops restoration. Heartbeat time, probe start, observed clock skew and
the online/offline state derived solely from those probes can be re-observed.
For later membership additions retain the live fleet database and previous
completed batches. Pause or supersede the pending addition and reconcile its
signed reservations and actual channel state. Rewinding the fleet to a
pre-addition dump would also discard results produced by existing nodes.

### Preserve an identified registration without admitting it

All operations below require an independently confirmed origin. Keep the origin
report and both people's approval keys outside the repository. Install each
reviewed public key and independently checked SPKI pin in the root-owned
approval trust directory under its verified person UUID. The requester cannot
approve. Both people sign the same private payload under the separate
`saintvision/node-preserved-registration/v1` purpose. Each authorization covers
one exact tenant, epoch, offline node, absent channel, full row digest, source
evidence digest, reason and expiry. The evidence document records the confirmed
node, tenant, epoch and source digest. The operator checks its source record.

Install `deploy/lan/transition/preserve_registration.sql` after the ledger.
The install account needs trigger privileges on the listed relations, and the
verifier needs tenant-scoped SELECT, row/table locks and INSERT on the preservation
ledger. Grant no application writes to that ledger. Before the first membership
claim run the installed `node_preserved_registration.py --state STATE --approval
PAYLOAD --signatures SIGNATURE_MAP --identity-evidence EVIDENCE`. The signature
map binds each verified person UUID to the hex encoding of their detached
signature. The command takes its trust directory from the installation.

The command measures, verifies and remeasures the same locked row in one
transaction. After commit, the immutable ledger and guards continue across
the four- and five-device batches and ordinary renewals without reusing either
signature for another row. Approval expiry bounds the admission transaction.
A changed identity, epoch, or proposed reactivation needs a separate reviewed
procedure. Leave the preserved row and its guards in place on rollback. An
unexpected additional registration, new association, missing origin evidence
or missing second approver stops the operation.

### Maintenance writer evidence

The recovery owner records the stopped containers and database login names in
the protected writer-windows directory for the tenant and recovery epoch.
Use the ordered Docker inspection fields defined in `node_writer_window.FIELDS`
for each container. Include the exact tenant, epoch, UTC expiry and purpose
`saintvision/node-writer-maintenance-window/v1` alongside `writers` and `logins`
in `stopped.json`. Have the offline operator sign the ASCII purpose, one zero byte
and the exact file bytes with the independently pinned approval key. Install the
binary signature as `stopped.sig` beside the document in the root-owned directory.
Each write checkpoint verifies the signature again and checks the live processes.
Close other client sessions to the service database, including a second operator
shell. A listed writer login connected elsewhere in the cluster also blocks the
step. Keep the writer processes stopped and prevent automatic starts through the
maintenance window; inspecting sessions records a point-in-time observation.

### An addition that cannot finish before expiry

Complete enrollment before expiry whenever possible. While an addition is
claimed, finish it or obtain a signed cancellation before starting an ordinary
cohort renewal. An enrolled device needs signed succession. Cancellation is
limited to a claimed device with no registration, channel, handover or work.
Two distinct authorized people other than the requester sign the same cancellation.
Retain the original claim, reservation, identity and certificate fingerprint.

After cancellation, renew and close the existing cohort before its earliest
expiry. Obtain a new transition operation and addition approval for the same
physical slot, with a fresh node identity, fresh CSR key and fresh reservation.
Bind the addition to the newly finalized archive. The membership generation is
derived from cohort size; the retry has its own attempt number. Reusing the old
archive, identity, certificate or CSR key is forbidden. Verify a new authenticated
heartbeat and the negative check for the cancelled identity before closing.
