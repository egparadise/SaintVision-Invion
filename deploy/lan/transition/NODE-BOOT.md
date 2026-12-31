# Linux fixed-node installation and supervised boot

**Always use the official pause command before stopping a supervised node.**
Docker stop alone may be undone after ten seconds. Stopping only the systemd
unit leaves it enabled for the next boot. Neither action is an official pause.

Before regular renewal, reserve both approvers for the full overlap window.
Read the [deadline and recovery limits](OPERATOR-QUARANTINE.md#before-starting-regular-renewal).

Use the reviewed normal-renewal package on a root-controlled local filesystem.
Each host runs one final Node. Use the Linux namespace owning the Docker daemon,
socket and signed bind sources. A Windows login or Docker Desktop starting does
not establish an unattended Linux boot. Do not enable this service on a WSL
installation until systemd, Docker, synchronized time and the original POSIX
objects have all been demonstrated there after a host reboot without login.

## Create, verify and enroll

1. Keep dispatch closed. Complete the transition approvals, choose an approved
   image and executable, verify both loaded image IDs locally and preserve the
   previous immutable container ID. Stop supervision as described below **before**
   stopping the previous node. Retain it stopped with Docker restart policy
   `no`. Check its state and the authoritative journal before proceeding.
   Never adopt an unrelated container as a predecessor.
2. Run as root with umask 077. Set `LAN` to the absolute installed
   `deploy/lan` directory, `ROOT` to the approved worker root and `PY` to
   the permanent absolute Python executable with the package dependencies.
   Use root-owned non-writable-by-others paths and interpreter, including all
   ancestors and libraries. Do not run from a temporary checkout.
3. Place the reviewed creation plan in a protected JSON file. Its fields are
   `name` (unused Docker name), `hostname`, `config` (absolute signed
   configuration directory containing the existing UID 1000 state directory),
   `address` (specific host IPv4), `port`, `reference` (local agent
   reference), `image` (approved local sha256 ID), `previous` (full prior
   ID) and `command` (approved array starting with `--serve`, including
   the workload `--image` ID and `--listen 0.0.0.0:8443`). No secret
   values in arguments. Use a new name or preserve the prior name under a
   reviewed rename while keeping the original ID. Run:

   ```sh
   "$PY" "$LAN/node_host_container.py" --plan "$PLAN"
   ```

   Record the returned immutable ID. The command creates without starting or
   pulling. It binds /config read-only, /state read-write and the local socket,
   sets UID/GID 1000, 128 MiB, 0.5 CPU, 64 PIDs, Docker restart `no` and
   local json-file logs (three files of 5 MiB). It does not sign anything.
   Inspect the created object and complete the independent layout and host
   signatures and existing initial start approval against that exact ID.
   The log check is separate from the unchanged signed projection. Follow
   the existing node_created_start and floor checks. No automatic starts
   during initial handover, registration or an unfinished rotation.

## Admit the service after registration

After finalization, confirm the old ID remains stopped, the new identity is
registered, and a current authenticated heartbeat has reached PC3. Use the
same steps after **each** renewal, relocation or authorized reissue. New leaf,
floor, host or layout bytes invalidate the old pin. Hold assignment until
checks finish. Require an enabled Docker system service, a persistent local
clock synchronizer and `timedatectl show -p NTPSynchronized --value` equal
to `yes`. Use a private handoff directory and new output files at every step.

On the Node:

```sh
"$PY" "$LAN/node_host_boot.py" request --worker-root "$ROOT" --previous "$OLD_ID" > "$REQUEST"
```

On PC3 use the existing tenant-scoped runtime DSN file. Do not copy this file
to the node. Check the request against the approved host, predecessor, channel
and completed registration. Reject isolation, withdrawal or pending changes.

```sh
"$PY" "$LAN/node_host_boot.py" admit --document "$REQUEST" --dsn-file "$RUNTIME_DSN_FILE" > "$GRANT"
```

Only sign a successful result. Have the independent operator sign the exact
file bytes including the output newline, prefixed by the ASCII domain
`saintvision/node-host-boot/v1` and one zero byte, using the existing offline
Ed25519 authority. Transfer only the public document and raw detached signature.
The current heartbeat must be at most 15 seconds old at admission. The grant
expires in five minutes. Start over at request if stale. Never put signing
keys or DB credentials on the node.

On the Node:

```sh
"$PY" "$LAN/node_host_boot.py" enable --worker-root "$ROOT" --document "$GRANT" --signature "$SIG"
systemctl is-enabled saintvision-node.service
systemctl is-active saintvision-node.service
```

Verify both commands and a new authenticated signal on PC3. Active service
alone does not prove that the node is ready. The root-owned boot-pin.json
records the persistent decision. We trust root on this PC because the recorded
activation time has no separate signature and a change by root within the
approval validity window cannot be detected.
Each start checks the signed host and layout,
current leaf validity, exact policy floor, local images, log policy, stopped
predecessor, ID and local containment. Initial-start and activation grant expiry
do not govern subsequent starts. Boot verifies the original host and layout bytes and signatures at the recorded
activation time. The short authorizations may since have expired. Current
certificate time bounds and containment still apply at every boot. Obtain current
host and layout approvals before any subsequent maintenance or reactivation. The system service waits for Docker and checks
time synchronization. It watches the exact ID and retries after 10 seconds
on exit. Docker restart remains disabled on the container. After any reboot,
verify synchronized time and the first authenticated signal against PC3
before reopening assignment. A clock error exceeding five seconds is rejected
by the server. Reconcile outstanding work and leases. Power loss does not
guarantee continuation of a computation.

## Planned stops, isolation and failure drills

Before a manual stop or fault drill that requires a node to stay down,
run the following first. Never stop just the
container. A deliberate automatic-recovery drill alone leaves supervision on.

```sh
"$PY" "$LAN/node_host_boot.py" pause --worker-root "$ROOT"
```

A normal pause disables the unit and stops the pinned container. Record
the successful JSON result for the remote operator. To resume the exact
unchanged device after this pause use `resume --worker-root "$ROOT"`.
The service revalidates the pin before starting. Isolation and retirement
cannot be resumed this way.

Before transition or scheduled renewal, use `pause --supervision-only
--worker-root "$ROOT"` instead. Keep the serving process available to sign
the check before the authorized workflow stops it. Verify the returned
inactive-disabled result with containerStopped=false. This discards the
old pin. After settlement run `unpause --worker-root "$ROOT"` with the same program and
repeat request, admit, signature and enable. Unpause alone cannot start it.
Keep stopped on failure. Do not replay initial creation evidence.

For isolation or retirement use `isolate` or `retire` instead of pause
to stop supervision and the pinned node. Verify disabled supervision, stopped original ID
and restart `no`. Retirement also removes the unit. Keep marker files and
the old root. Never copy them to a replacement. Use a separate approved root
and identity for permanent replacement. A remote DB change cannot mark an
unreachable machine. Immediately deny its channel on PC3 and keep it physically
isolated until local supervision has been blocked before reconnecting.
Never delay emergency containment to wait for a host.
The PC3 emergency channel denial does not acquire the worker's boot lock.
Initial and renewal starts recheck disabled supervision and local blocks under
the same boot.lock as isolation and retirement, through the Docker start only.
A busy lock after five seconds means the stop is unconfirmed. Keep the channel
denied, check the local process and container, and repeat containment after the
in-flight action ends. Never report a successful stop without the local receipt.
 For a new remote
withdrawal the independent onsite witness must include hostBoot in the signed
onsiteEvidence. Use inactive-disabled only after checking the local result,
or powered-off-physically-isolated only for an inaccessible powered-off machine
kept physically disconnected. Network loss alone does not prove either fact.

GitHub exercises a Docker daemon restart on disposable Linux hosts. Physical
PC reboot, firmware, startup without a user login and actual site timing remain
unverified. Test these separately with the owner before operational acceptance.

## Daily checks

Inspect `journalctl -u saintvision-node.service`, host journal retention,
`df -h "$ROOT" "$CONFIG" /var/lib/docker`, `df -i "$CONFIG"`,
`du -sh "$ROOT" "$CONFIG/state" "$ARCHIVE"` and `docker system df`.
Use the actual Docker data directory if different. Compare available space
and retained sizes with the local operating budget. Escalate shortages and
hold new assignments. Do not automatically delete state, receipts or backups.
Check `docker image inspect --format '{{.Id}}' "$WORKLOAD_IMAGE_ID"` daily
against the approved ID. Never run `docker image prune` on a node PC.
Removing a workload image during operation can leave a newly admitted job
failed without a clear image-specific reason. Creation and boot checks do
not continuously monitor image availability.
