# Renewable execution handover and unresolved Docker creates

Drain the node at the control plane before switching binaries. Preserve the private journal and engine data. These examples use a Bash array named `node_args` containing the installed node's exact --tenant, --node, --epoch, --profile, --state, --image, --executable, --public-key, --socket and --limits arguments. Do not include --serve. Run as the journal owner on the node.

## Check the candidate

1. Run `"$candidate" "${node_args[@]}" --adoption-check` while the old node is serving. Keep the JSON outside the journal. Require exit 0, Ready true and a decision for each outstanding command. The command reads the current binary, configuration, journal and Docker inspection without taking the service lock. A missing or ambiguous execution blocks replacement.
2. A retiring renewal key can finish existing work. Removed or revoked keys cannot. An old image may be listed in the root-owned limits file's `adoptOnlyImages` array using its exact sha256 digest. This never authorizes new work. Do not reuse a retired image for new starts.
3. Repeat immediately before switching. Keep admission drained. After starting the replacement repeat the command with the installed binary and actual arguments. Compare BinarySHA256, ConfigSHA256 and LimitsSHA256 and each still-running command's Container. A finished command must have a matching durable receipt. On mismatch keep admission closed and reconcile the evidence. Do not rerun a command.
4. The observation-only LAN scripts run the candidate with the journal mounted read-only and no engine socket. They reject pending work and compare the container, image and three hashes again after startup. Only a newly allocated volume can omit the journal. Never use these scripts to downgrade a live v2 worker.

## One uncertain create

A timeout or a 500 response to Docker Create is insufficient evidence of non-execution. Keep the leases reserved. If a container appears, use the normal node reconciliation path. Never delete a matching container to make the following checks pass.

1. Drain and stop the node service. Do not stop running workloads. Confirm that the command UUID belongs to the single create_unconfirmed intent. Use a local operator session and preserve the operator's OS login audit record.
2. Run `"$installed" "${node_args[@]}" --witness-create "$command_uuid"`. This requires exclusive journal ownership and a direct local dockerd socket. Keep the .witness file. If the socket reports a proxy or PID 1, the old process cannot be identified, or the original engine ID is unavailable, stop. A restart alone cannot compensate for missing evidence.
3. Wait for a separately authorized maintenance restart of that engine with its data intact. Never restart a shared engine just to free a slot. Time elapsed is not evidence. If maintenance is not authorized, keep the operation unresolved.
4. Run `"$installed" "${node_args[@]}" --resolve-create "$command_uuid"`. The command requires a different daemon incarnation, proof the old process is gone, the original engine ID, and no matching name or command label. Any failed check leaves the claim unresolved. A matching container must be handled by the original reconciliation path.
5. Preserve .witness, .resolution, .report and .receipt. The evidence names the command and signed intent, operator UID and login UID, UTC time, engine, socket, boot, PID and process start ticks. Restart the node and verify the control plane records one failed run with stop cause unknown, one receipt and no active leases. A duplicate resolution is rejected. A crash after the report has been written is handled by ordinary node restart. Never submit a fresh start for that command.

