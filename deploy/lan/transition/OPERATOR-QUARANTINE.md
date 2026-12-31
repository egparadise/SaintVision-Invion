# Operator quarantine during fixed-layout publication

## Before starting regular renewal

Arrange for both independent approvers to remain available throughout the entire
certificate overlap. Record the overlap deadline and the common certificate
expiry (certificateNotAfter) before starting. If either approver cannot stay,
reschedule before starting the batch.

During installation, authorize-renewal-departure reports the UTC deadline and
remaining whole seconds on stderr at inspection, check and application. Keep
stdout separate for signing. If the overlap expires before the survivors switch,
stop the rollout and report the incident. This release cannot replace that
expired installation batch, issue fresh certificates for recovery or extend
the deadline. The remaining devices lose service at common certificate expiry.
Keep the signed files, receipts, journal and both revocation fingerprints.

Only one departure can be open at a time. A second revocation before the first
closure blocks continuation, even if the requests occurred at different times.
Always revoke urgently when necessary. If publication was interrupted, reapply
the same signed approval and verify the closure before planned further changes.
For a completed run whose delivery is still open, allow the control queue to
settle before requesting inspection. Restart the build worker after renewal
to load its current channel before accepting builds.

## Isolating a node

Block host supervision with isolate before the local stop. Fence an unreachable device remotely without delay and keep it physically isolated until locally blocked. See [fixed-node boot and daily checks](NODE-BOOT.md).

Keep assignments closed while resolving a device that lost its signed policy floor. Identify the device, recovery epoch, stopped interval and the SHA-256 of the certificate pinned to its channel.

The requester states the stopped interval; the console has no default. Do not delay a quarantine to find it out.

| Value | Meaning | Counts as stop evidence for first finalization |
|---|---|---|
| `after-policy-replacement-without-floor` | A renewal was interrupted after the policy was replaced | Yes |
| `after-container-stop-without-floor` | A renewal was interrupted after the container was stopped | Yes |
| `no-renewal-in-progress` | No renewal was under way. It does not say that the device stopped | No |
| `stop-not-confirmed` | The stop could not be confirmed | No |

All four quarantine the device in the same way. First finalization accepts only the first two values as stop evidence. The recorded interval cannot be changed. For ordinary permanent withdrawal, any of the four intervals is allowed. Both prepare and record require separate onsite stopConfirmation matching hostBoot as described in [permanent withdrawal](INTERRUPTED-REPLACEMENT.md#record-a-permanent-withdrawal). A server or console older than these values cannot read a record that holds one of them.

1. Use the existing containment proposal endpoint with operation `quarantine`, the device ID, current control version, reason code and quarantine evidence. For the normal sequence use `quarantine-before-revoke` and the current channel version. Two registered people other than the requester must approve the fixed content. The requester submits the approved operation to `POST /v1/nodes/{node_id}/quarantine`. Keep the returned receipt ID, database time, approval digest and previous state.
2. Read the node control view. Verify `nodeStatus=quarantined` and match `operatorQuarantineReceipt` to the request. Revoke the pinned certificate and check the channel is disabled.
3. If emergency revocation already took place, use `already-revoked` and include the audit event's version, exact database timestamp and certificate digest in the proposal. The tenant, device and version identify the audit row. Confirm that the revoked channel is still disabled. Each audit timestamp must advance in channel-version order. A later provision invalidates that revocation even if the same certificate was subsequently revoked again.
4. A disabled channel without an operator quarantine receipt is visible in the node control view. Keep assignments closed. For a lost device, revoke its certificate, confirm isolation and follow the two-person regular departure procedure before permanent withdrawal. Keep the slot vacant. An ordinary containment resume requires its own approval, current authenticated observations and settled work.

The current channel ledger records provisioning and revocation. Recording certificate issuance at the CA is a separate future improvement.

## Check project limits before reopening assignment

A departure with an unknown work outcome preserves unreleased leases. These
still count against project limits even after their lease deadlines. Inspect
`retainedLeases` in the closure output, grouped by project and kind. CPU amounts
are millicores and memory amounts are bytes. When `projectLimitReviewRequired`
is true, check each project's total usage and the capacity of the remaining
nodes. Keep the report with the restricted operator records.

If a project limit blocks assignment, obtain approval for the new total limits.
Use the existing provisioning environment with INV_PROVISION_DSN set outside
shell history. Run the following from the release checkout for each affected
project. Keep both target amounts explicit.

```bash
python tools/provision_project_execution.py --tenant "$TENANT" --project "$PROJECT" \
  --cpu-millis "$CPU_TOTAL" --memory-bytes "$MEMORY_TOTAL" --check
```

Exit 0 means no change. Exit 1 with a change plan and no blockers requires
review of the before and after values. Stop on blockers or any other result.
Use the exact confirmation code from that plan and record the audit ID.

```bash
python tools/provision_project_execution.py --tenant "$TENANT" --project "$PROJECT" \
  --cpu-millis "$CPU_TOTAL" --memory-bytes "$MEMORY_TOTAL" \
  --apply --confirm "$CONFIRM" --reason "$REASON"
```

Repeat the check and require exit 0. Keep assignment closed until its separate
release checks pass. Never fabricate a lease return or replay the unknown job.
