# Operator quarantine during fixed-layout publication

Block host supervision with isolate before the local stop. Fence an unreachable device remotely without delay and keep it physically isolated until locally blocked. See [fixed-node boot and daily checks](NODE-BOOT.md).

Keep assignments closed while resolving a device that lost its signed policy floor. Identify the device, recovery epoch, stopped interval and the SHA-256 of the certificate pinned to its channel.

1. Use the existing containment proposal endpoint with operation `quarantine`, the device ID, current control version, reason code and quarantine evidence. For the normal sequence use `quarantine-before-revoke` and the current channel version. Two registered people other than the requester must approve the fixed content. The requester submits the approved operation to `POST /v1/nodes/{node_id}/quarantine`. Keep the returned receipt ID, database time, approval digest and previous state.
2. Read the node control view. Verify `nodeStatus=quarantined` and match `operatorQuarantineReceipt` to the request. Revoke the pinned certificate and check the channel is disabled.
3. If emergency revocation already took place, use `already-revoked` and include the audit event's version, exact database timestamp and certificate digest in the proposal. The tenant, device and version identify the audit row. Confirm that the revoked channel is still disabled. Each audit timestamp must advance in channel-version order. A later provision invalidates that revocation even if the same certificate was subsequently revoked again.
4. A disabled channel without an operator quarantine receipt is visible in the node control view. Keep assignments closed. For a device without a current signed floor, recovery remains isolation, authorized permanent withdrawal and registration with a fresh identity and key. An ordinary containment resume requires its own approval, current authenticated observations and settled work.

The current channel ledger records provisioning and revocation. Recording certificate issuance at the CA is a separate future improvement.
