# Interrupted-device replacement on a five-device fleet

**This release keeps the withdrawn slot vacant.** Continue operating with the remaining nodes. For an existing interrupted archive, retain all five original commit receipts, the signed withdrawal and the four finalizations. The next regular batch must match those four verified members and their channels. Replacement registration is planned for the next release. Do not use the registration rehearsal below on an operational fleet.

Retire the old host service before stopping its container. Require Docker restart policy no and keep the retired root blocked. See [fixed-node boot and daily checks](NODE-BOOT.md).

This is a candidate procedure for an isolated rehearsal. The signed deployment, transition SQL and the matching control-service migration must be installed together. A test installation with an abbreviated migration history does not qualify for production.

## Existing interrupted records only

Do not initiate a v3 interrupted withdrawal. The operator command refuses both new preparation and first recording, including a previously signed but unrecorded request. Existing records remain readable and verifiable. Keep assignment closed, revoke the lost device, follow [operator quarantine](OPERATOR-QUARANTINE.md), and use the installed pilot's `authorize-renewal-departure` with two approvals. Settle pending survivor recoveries before closure. During installation the overlap must still be valid. Stop and escalate if the deadline passed or another device left before closure.

If a legacy interrupted withdrawal was already recorded but its batch remains open, finish it with the retirement command in step 4. Retain the original signed evidence from steps 1 through 3. Do not start a new interrupted withdrawal.

If stage was interrupted after the database update, repeat that same stage command before planned revocation to synchronize the journal. Emergency revocation takes priority. If the channel was already revoked with a mismatched journal, stop renewal and report the discrepancy.

1. Record the original batch, five original commit receipts, affected slot, recovery attempt ID and grant SHA-256. Keep the original container, journal, policy and control ledger intact. After a stop without a current signed floor or a policy replacement without a matching signed floor, neither an in-place restart nor a successor is authorized. Record the exact interruption interval. Isolate that host and follow [operator quarantine](OPERATOR-QUARANTINE.md). Do not edit the old state to manufacture a matching floor.
2. Complete the other four peers with their own approvals. When a first finalization is required, the backup operator must supply the measured quarantine receipt using `--isolated-receipt`. Confirm its device, fingerprint, channel generation, order of revocation and isolation, timestamp and approval digest. A disabled channel without this receipt is insufficient. Retain the four signed final attestations.
3. After the stalled authorization expires, collect two failed authenticated probes at least one hour apart and an independent physical or network isolation report. The second probe must be at most 15 minutes old. Bind all three reports, the observation interval, grant hash and attempt ID in the v3 permanent withdrawal approved by a registered requester and two different custodians. Confirm the attempt termination and withdrawal committed together.
4. Use the packaged `retire-leaf-rotation-batch` command with four separate `--finalized-receipt` values and `--interrupted-commit-directory` pointing at all five original receipts, named by device ID with a .json extension. Preserve the signed interrupted archive. The withdrawn machine has no successful finalization row. Two missing machines, an ordinary withdrawal or four proofs alone cannot close this batch.

## Record a permanent withdrawal

Revoke and isolate the device first. Keep assignments closed. Then record its regular departure with `authorize-renewal-departure` and close it. An ordinary withdrawal is refused with `DEPARTURE_NOT_CLOSED` until that is done. After the departure is closed, the withdrawal can be recorded before or after the remaining devices renew.

Place the original commit receipts of every device in the latest batch in one protected directory, named by device ID with a .json extension. Put the slot to device map in ROSTER. It names the devices still in service, the device to withdraw and any device already withdrawn from the same batch. Leave out other departed devices.

Collect the three observation records described above. The onsite record also needs `stopConfirmation`, matching its `hostBoot` value:

| `hostBoot` | `stopConfirmation` |
| --- | --- |
| `inactive-disabled` | `{"nodeContainer": "stopped", "restartPolicy": "disabled", "workContainers": "none-running"}` |
| `powered-off-physically-isolated` | `{"power": "disconnected", "equipment": "recovered"}` |

Use the second row for a broken device which cannot start. The stopped interval in a quarantine receipt is never accepted as this confirmation, and it never blocks the withdrawal. Then, on the control host:

```sh
python tools/node_withdrawal_command.py prepare --state STATE --commits COMMITS --roster ROSTER --node NODE --requester REQUESTER --isolated-at UTC --first-probe FIRST --second-probe SECOND --onsite-evidence ONSITE --output DOCUMENT
```

`prepare` runs every check of `record`, including the database guards, and rolls it back. A refused document is not written, so nobody signs it. The document expires 15 minutes after the second probe at the latest and is invalid after a restart of the control host. The registered requester and two offline approvers sign its exact bytes. Then run:

```sh
python tools/node_withdrawal_command.py record --state STATE --commits COMMITS --approval DOCUMENT --signatures SIGNATURES --first-probe FIRST --second-probe SECOND --onsite-evidence ONSITE
```

Keep the printed receipt. After a lost response, repeat the identical command. It returns the stored receipt. The command takes the original fleet and versions from the committed batch, never from the signed document alone.

When batches finished since the departure or since the previous withdrawal, the document also signs a lineage. `prepare` builds it from the finished batch archives. Every batch, close, departure, replacement and withdrawal in between must be present, signed and recorded. A gap, another fleet or an open departure is refused. When two devices departed, withdraw them in either order.

The survivors do not need another renewal before assignment reopens. Each survivor still needs its completed close for the live channel, contact after the withdrawal, the signed backup and isolated restore, and a new two-person clear approval.

## Record the verified restore and reopen assignment

Take the encrypted backups after the withdrawal, and restore the database with the independent restore tool. Keep its manifest and its printed result unchanged. The backup signer signs purpose `saintvision/post-withdrawal-backup/v1`. The restore signer signs purpose `saintvision/post-withdrawal-restore/v2`, which adds `manifestSha256`, `resultSha256` and `restoredAt` to the earlier fields. Signature files hold 64 raw bytes.

```sh
python tools/node_withdrawal_command.py record-restore --state STATE --commits COMMITS --backup BACKUP --backup-signature BACKUP_SIG --restore RESTORE --restore-signature RESTORE_SIG --backups DIR --recovery-identity KEY --manifest MANIFEST --restore-result RESULT
```

The command compares the result with this database, the latest withdrawal, every live survivor, the current gate version and the restore time. It also decrypts the database backup and compares it with the restored archive. It does not reopen assignment. For that, propose `clear` at `POST /v1/operations/containment-approvals`, collect two approvals, and call `POST /v1/operations/kill-switch/clear`. The administration screen uses the same calls.

## Replace the vacant slot

This is not supported in this release. Both commands below stop with a reason and change nothing, because the fleet could not renew its certificates after the registration. Keep the slot vacant. The rest of this section describes the next release and is used only by the disposable rehearsal.

Generate a fresh device identity and a random 32-byte challenge encoded as 64 lowercase hexadecimal characters. On the replacement host run the packaged command below in a protected, root-owned directory. The destination must be new.

```sh
python tools/node_fleet_handover.py --generate-replacement-csr DIR --node-id NEW --nonce NONCE
```

Retain node-key.pem on that host with private access. Send only node.csr and possession.sig for review. Use the existing issuing authority for the replacement URI and the vacant slot address. Preserve available old certificates as STATE/historical-certificates/FINGERPRINT.pem. Compare the new public key with all five committed keys and every retained historical key. Review the number of unavailable historical certificates before signing. No previously audited certificate fingerprint can be registered again.

Use the exact registration document defined by `node_replacement_registration.approved` with purpose `saintvision/interrupted-slot-replacement/v1`. Include the entire interruptedWithdrawal object from the authenticated batch archive, the SHA-256 of that archive, the slot, new identity, CSR digest, certificate fingerprint, challenge, scope, fresh authorization ID, requester, expiry and uncheckedFingerprints count. Use the same requester and two independent offline approval signature format as for withdrawal. The effective fleet must contain four surviving peers and precisely the vacated slot. Keep the original registered rows.

```sh
python tools/node_fleet_handover.py --state STATE --membership GRANT --membership-signature SIGNATURES --slot SLOT --csr CSR --leaf CERT --possession PROOF --delivery DELIVERY --until enrolled
```

Retain the response, including the coverage count. After a lost response following enrollment commit, use the identical command with `--resume`. Install the public delivery on the new host using its local key, a new journal, the approved fixed host binding and the approved serving image. Leave the retired container isolated. Obtain a signed floor using the registration challenge, and poll authenticated heartbeat and resources through the current channel. Run the same command with `--resume --until handed-over --floor FLOOR` in place of `--until enrolled`. An already handed-over authorization is spent.

Take a new encrypted database backup and both config and state backups for all five current identities. Verify an isolated restore and record the separately signed restore and backup evidence against the current gate version. The replacement member uses its enrollment ID and the hash of its signed floor as the operation and close evidence. Refresh authenticated observations and require a new two-person clear approval. A consumed four-member restore cannot authorize the new roster. Confirm a short job succeeds on the new device, the four other identities are unchanged and the retired credential is still refused.

Certificate issuance history beyond provisioned channel fingerprints is not reconstructed. Future channel audits could also capture public-key hashes. A read-only device implementation that signs a stopped disk without accepting work remains a future option.
