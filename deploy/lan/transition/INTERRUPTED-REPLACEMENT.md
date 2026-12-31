# Interrupted-device replacement on a five-device fleet

Retire the old host service before stopping its container. Require Docker restart policy no and keep the retired root blocked. See [fixed-node boot and daily checks](NODE-BOOT.md).

This is a candidate procedure for an isolated rehearsal. The signed deployment, transition SQL and the matching control-service migration must be installed together. A test installation with an abbreviated migration history does not qualify for production.

## Keep the assignment gate closed

1. Record the original batch, five original commit receipts, affected slot, recovery attempt ID and grant SHA-256. Keep the original container, journal, policy and control ledger intact. After a stop without a current signed floor or a policy replacement without a matching signed floor, neither an in-place restart nor a successor is authorized. Record the exact interruption interval. Isolate that host and follow [operator quarantine](OPERATOR-QUARANTINE.md). Do not edit the old state to manufacture a matching floor.
2. Complete the other four peers with their own approvals. When a first finalization is required, the backup operator must supply the measured quarantine receipt using `--isolated-receipt`. Confirm its device, fingerprint, channel generation, order of revocation and isolation, timestamp and approval digest. A disabled channel without this receipt is insufficient. Retain the four signed final attestations.
3. After the stalled authorization expires, collect two failed authenticated probes at least one hour apart and an independent physical or network isolation report. The second probe must be at most 15 minutes old. Bind all three reports, the observation interval, grant hash and attempt ID in the v3 permanent withdrawal approved by a registered requester and two different custodians. Confirm the attempt termination and withdrawal committed together.
4. Use the packaged `retire-leaf-rotation-batch` command with four separate `--finalized-receipt` values and `--interrupted-commit-directory` pointing at all five original receipts, named by device ID with a .json extension. Preserve the signed interrupted archive. The withdrawn machine has no successful finalization row. Two missing machines, an ordinary withdrawal or four proofs alone cannot close this batch.

## Replace the vacant slot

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
