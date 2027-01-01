"""Operator-controlled Linux boot for an enrolled fixed Node, independent of initial start."""
import argparse
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from node_fixed_backup import signed_document
from node_fixed_files import read
from node_fixed_host import inspect_target
from node_fixed_runtime import docker_action, expected_floor, journal_floor
from node_host_container import BootRefusal, boot_lock, check_policy, local_image, stopped
from node_signed_layout import canonical
from node_transition_approval import HEX, TRUST, digest, require, secure, unique

PURPOSE = "saintvision/node-host-boot/v1"
UNIT = "saintvision-node.service"
UNIT_PATH = Path("/etc/systemd/system") / UNIT


FIRST = "saintvision/founding-first-start/v1"


def confirm_first(root, binding, admitted_at=None):
    from node_fixed_host import check_binding
    require("journalObject" in binding, "durable founding markers required")
    check_binding(binding)
    require(not any(os.path.lexists(root/n) for n in (
        "initial-created-start.json", "initial-created-start.done", "initial.json", "initial.sig",
        "created-start.json", "created-start.sig")), "mixed initial history")
    raw = secure(root/"founding-start.json").read_bytes()
    sig = secure(root/"founding-start.sig").read_bytes()
    grant = signed_document(raw, sig, FIRST, TRUST, at=admitted_at)
    require(raw == canonical(grant) == secure(root/"founding-start.done").read_bytes()
            and set(grant) == set("purpose operation founding tenant epoch node slot host container expires".split())
            and all(grant[k] == binding[k] for k in ("container","tenant","node","epoch","expires"))
            and grant["host"] == digest(canonical(binding)) and HEX.fullmatch(grant["founding"])
            and grant["slot"] in ("node1","node2","node3","node4","node5")
            and binding["generation"] == 1, "unconfirmed founding start")


def pin(root, previous, *, admitted_at=None):
    rotation = root/"leaf-rotation.json"
    if os.path.lexists(rotation):
        require(json.loads(secure(rotation).read_bytes(), object_pairs_hook=unique)["phase"] == "finalized",
                "unfinished renewal")
    binding, entry = inspect_target(root, admitted_at=admitted_at)
    initial = root/"initial-created-start.done"
    if os.path.lexists(initial):
        prior = json.loads(secure(initial).read_bytes(), object_pairs_hook=unique)
        require(prior["container"] == binding["container"] and prior["previous"] == previous,
                "initial predecessor differs")
    cid = binding["container"]
    require(previous != cid, "previous identity differs")
    if previous is None:
        confirm_first(root, binding, admitted_at)
    else:
        require(not any(os.path.lexists(root/name) for name in (
            "founding-start.done","founding-start.json","founding-start.sig")), "mixed founding history")
        stopped(previous)
    check_policy(cid)
    args = entry["Config"]["Cmd"]
    local_image(args[args.index("--image") + 1])
    leaf = x509.load_pem_x509_certificate(read(binding, "node-cert.pem"))
    now = datetime.now(timezone.utc)
    require(leaf.not_valid_before_utc <= now < leaf.not_valid_after_utc, "node certificate outside validity")
    policy = read(binding, "peer-policy.json")
    if "journalObject" in binding:
        from node_fixed_files import checked_file, directory, verify_directory
        with directory(binding,"state") as fd:
            journal = os.open("journal",os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY,dir_fd=fd)
            try:
                verify_directory(journal,binding,"journal")
                identity, info = checked_file(journal,"identity.json")
                require(info.st_uid==1000 and stat.S_IMODE(info.st_mode)==0o600 and
                        json.loads(identity,object_pairs_hook=unique)==dict(
                            Tenant=binding["tenant"],Node=binding["node"],Epoch=binding["epoch"]),
                        "journal identity differs")
            finally:
                os.close(journal)
        actual = json.loads(policy,object_pairs_hook=unique)
        uri = f'spiffe://saintvision.ai/tenant/{binding["tenant"]}/node/{binding["node"]}/epoch/{binding["epoch"]}'
        require((actual["tenantId"],actual["nodeId"],actual["recoveryEpoch"])==
                (binding["tenant"],binding["node"],binding["epoch"]) and
                leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                .get_values_for_type(x509.UniformResourceIdentifier)==[uri], "boot identity differs")
    require(journal_floor(binding) == expected_floor(policy), "current journal floor required")
    return dict(tenant=binding["tenant"], epoch=binding["epoch"], node=binding["node"],
                container=cid, previous=previous, layout=binding["layout"],
                host=digest(secure(root/"fixed-host.json").read_bytes()),
                policy=digest(policy), certificate=leaf.fingerprint(hashes.SHA256()).hex()), entry


def admission(conn, facts):
    """Run on the control host. Only the public result goes to the offline signer."""
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (facts["tenant"],))
    row = conn.execute("""
        SELECT n.heartbeat_at,clock_timestamp() FROM inv.nodes n
        JOIN inv.node_channels c USING(tenant_id,node_id)
        WHERE n.tenant_id=%s AND n.node_id=%s AND n.recovery_epoch=%s
          AND c.recovery_epoch=n.recovery_epoch AND c.enabled AND n.status='online'
          AND n.observed_certificate=c.certificate_sha256 AND c.certificate_sha256=%s
          AND n.observed_version=c.version AND abs(n.clock_skew_seconds)<=5
          AND n.heartbeat_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp()
        """, (facts["tenant"], facts["node"], facts["epoch"], facts["certificate"])).fetchone()
    require(row, "current enrolled channel heartbeat required")
    return dict(purpose=PURPOSE, target=facts, observed=row[0].astimezone(timezone.utc).isoformat(),
                expires=(row[1].astimezone(timezone.utc)+timedelta(minutes=5)).isoformat())


def save(path, data, mode=0o600):
    secure(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        os.fchmod(stream.fileno(), mode)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)
    directory = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def system(*args):
    subprocess.run(["/usr/bin/systemctl", *args], check=True, timeout=60)


def unit(root):
    paths = (Path(sys.executable), Path(__file__).resolve(), root)
    require(all(p.is_absolute() and re.fullmatch(r"[/a-zA-Z0-9_.-]+", str(p)) for p in paths),
            "fixed absolute service paths required")
    secure(paths[1])
    return f"""[Unit]
Description=SaintVision approved fixed node
Requires=docker.service
PartOf=docker.service
Wants=network-online.target time-sync.target
After=docker.service network-online.target time-sync.target
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart={paths[0]} -E -s {paths[1]} watch --worker-root {root}
# docker wait maps systemd's SIGTERM to exit 143 on an intentional stop.
# Restart=always still restarts a client that exits outside a stop job.
SuccessExitStatus=143
Restart=always
RestartSec=10
NoNewPrivileges=yes
UMask=0077
PrivateTmp=yes

[Install]
WantedBy=multi-user.target docker.service
""".encode()


def blocked(root):
    return any(os.path.lexists(root / key) for key in ("boot-retired", "boot-isolated", "boot-paused"))


def enable(root, raw, signature):
    require(not blocked(root), "boot blocked")
    grant = signed_document(raw, signature, PURPOSE, TRUST)
    now = datetime.now(timezone.utc)
    observed = datetime.fromisoformat(grant["observed"])
    require(now-timedelta(seconds=315) <= observed <= now and
            datetime.fromisoformat(grant["expires"]) <= observed+timedelta(seconds=315),
            "stale activation")
    facts, entry = pin(root, grant["target"]["previous"])
    require(entry["running"] and not entry["restarting"] and facts == grant["target"]
            and observed >= datetime.fromisoformat(entry["started"].replace("Z", "+00:00")),
            "current serving identity required")
    content = unit(root)
    if os.path.lexists(UNIT_PATH):
        require(secure(UNIT_PATH).read_bytes() == content, "different host service installed")
    require(not blocked(root), "boot blocked")
    save(root/"boot-pin.json", canonical(dict(admittedAt=now.isoformat(), document=raw.hex(),
                                             signature=signature.hex())))
    save(root/"boot-container", facts["container"].encode())
    save(UNIT_PATH, content, 0o644)
    system("daemon-reload")
    system("enable", "--now", UNIT)
    system("is-enabled", "--quiet", UNIT)
    system("is-active", "--quiet", UNIT)


def pinned(root, *, resuming=False):
    # Historical time applies only to the verified, root-protected activation.
    # A reissued host or layout changes its signed target and needs fresh admission.
    receipt = json.loads(secure(root/"boot-pin.json").read_bytes(), object_pairs_hook=unique)
    at = datetime.fromisoformat(receipt["admittedAt"])
    require(at.tzinfo == timezone.utc and at <= datetime.now(timezone.utc), "invalid activation time")
    grant = signed_document(bytes.fromhex(receipt["document"]), bytes.fromhex(receipt["signature"]),
                            PURPOSE, TRUST, at=at)
    target = grant["target"]
    observed = datetime.fromisoformat(grant["observed"])
    require(observed <= at <= observed+timedelta(seconds=315), "invalid activation interval")
    facts, entry = pin(root, target["previous"], admitted_at=at)
    require(facts == target and secure(root/"boot-container").read_text("ascii") == target["container"],
            "boot target changed")
    require(not blocked(root) or (resuming and not any(os.path.lexists(root/k)
            for k in ("boot-isolated","boot-retired"))), "boot blocked")
    return facts, entry


def watch(root):
    require(not blocked(root), "boot blocked")
    synced = subprocess.check_output(["/usr/bin/timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                                     timeout=5)
    require(synced.strip() == b"yes", "clock not synchronized")
    with boot_lock(root):
        facts, entry = pinned(root)
        cid = facts["container"]
        if not entry["running"]:
            require(entry["status"] == "exited" and not entry["restarting"], "unexpected container state")
            docker_action("start", cid)
    final, state = pinned(root)
    require(final == facts and state["running"] and not state["restarting"], "identity changed during start")
    # systemctl stop only stops supervision. The authorized workflow owns the node stop.
    os.execv("/usr/bin/docker", ["docker", "--host=unix:///var/run/docker.sock", "wait", cid])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("request", "admit", "enable", "watch", "pause", "retire", "isolate", "unpause", "resume"))
    parser.add_argument("--worker-root", type=Path)
    lineage = parser.add_mutually_exclusive_group()
    lineage.add_argument("--previous")
    lineage.add_argument("--founding-first", action="store_true")
    parser.add_argument("--document", type=Path)
    parser.add_argument("--signature", type=Path)
    parser.add_argument("--dsn-file", type=Path)
    parser.add_argument("--supervision-only", action="store_true")
    args = parser.parse_args()
    require(not args.supervision_only or args.action == "pause", "invalid stop option")
    if args.action == "admit":
        import psycopg
        with psycopg.connect(secure(args.dsn_file).read_text().strip()) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            print(canonical(admission(conn, json.loads(secure(args.document).read_bytes(), object_pairs_hook=unique))).decode())
        return
    root = secure(args.worker_root)
    require(root == Path(os.path.normpath(root)), "canonical worker root required")
    if args.action == "watch":
        watch(root)
    elif args.action == "request":
        require(args.previous is not None or args.founding_first, "explicit lineage required")
        facts, entry = pin(root, args.previous)
        require(entry["running"] and not entry["restarting"], "live node required")
        print(canonical(facts).decode())
    elif args.action == "enable":
        with boot_lock(root):
            enable(root, secure(args.document).read_bytes(), secure(args.signature).read_bytes())
    else:
        def current_unit():
            if secure(UNIT_PATH).read_bytes() != unit(root):
                raise BootRefusal("service target changed; retry against the current worker root; stop not confirmed")

        current_unit()
        with boot_lock(root):
            current_unit()
            if args.action in ("unpause","resume"):
                paused = secure(root/"boot-paused")
                verify_disabled()
                if args.action == "resume":
                    require(paused.read_bytes() == b"full-stop", "new admission required")
                    pinned(root, resuming=True)
                    paused.unlink()
                    system("enable", "--now", UNIT)
                else:
                    require(not os.path.lexists(root/"boot-pin.json"), "renewal pause required")
                    paused.unlink()
                return
            # A durable block precedes disable, so a crash cannot arm a restart.
            marker = {"pause":"paused","isolate":"isolated","retire":"retired"}[args.action]
            save(root/("boot-"+marker), b"maintenance" if args.supervision_only else b"full-stop")
            system("disable", "--now", UNIT)
            verify_disabled()
            cid = secure(root/"boot-container").read_text("ascii")
            require(HEX.fullmatch(cid), "invalid admitted container")
            if not args.supervision_only:
                docker_action("stop", cid)
                stopped(cid)
            if args.supervision_only or args.action != "pause":
                (root/"boot-pin.json").unlink(missing_ok=True)
            if args.action == "retire":
                UNIT_PATH.unlink()
                system("daemon-reload")
            print(json.dumps(dict(hostBoot="inactive-disabled", action=args.action,
                                  containerStopped=not args.supervision_only)))


def verify_disabled():
    def read_state():
        status = subprocess.check_output(["/usr/bin/systemctl","show",UNIT,
                                          "-p","ActiveState","-p","SubState","-p","UnitFileState",
                                          "-p","MainPID","-p","ControlPID"], text=True, timeout=10)
        return dict(line.split("=", 1) for line in status.splitlines())

    idle = dict(UnitFileState="disabled", MainPID="0", ControlPID="0")
    state = read_state()
    if state == dict(idle, ActiveState="failed", SubState="failed"):
        # Never reset an active, reloading, stopping or auto-restarting unit.
        system("reset-failed", UNIT)
        state = read_state()
    require(state == dict(idle, ActiveState="inactive", SubState="dead"),
            "service must be inactive and disabled")


if __name__ == "__main__":
    try:
        main()
    except BootRefusal as error:
        sys.exit(f"node-boot-refused: {error}")
    except Exception:
        sys.exit("node-boot-refused")
