"""Root of the disposable Linux. usage: hosts.py up|create WINDOWS_ADDRESS SLOT...   and hosts.py split   after the first closure"""
import json, shutil, subprocess, sys, tempfile
from pathlib import Path

T, K, OLD, PUBS = Path("/etc/saintvision/node-transition-approval"), "/var/lib/saintvision-issuance", Path("/root/pc2"), Path("/mnt/c/bus/pub")


def must(*args):
    done = subprocess.run(args, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"prepare {args[:5]}: {done.stdout[-300:]} {done.stderr[-900:]}")
    return done.stdout


def at(slot, text, user="root"):
    done = subprocess.run(["docker", "exec", "-i", "-u", user, slot, "bash"], input=text, capture_output=True, text=True)
    return done.stdout + done.stderr


action, *rest = sys.argv[1:]
if action == "up":
    (OLD / "T/issuance/sealed").mkdir(parents=True, exist_ok=True, mode=0o700)
    for d in (OLD, OLD / "T", OLD / "T/issuance", OLD / "T/issuance/sealed"):
        d.chmod(0o700)
    for slot in rest[1:]:
        fresh = slot == "fresh"   # the new PC2: same name and address, nothing of the old one
        slot = "node2" if fresh else slot
        mounts = {"node3": ["-v", f"{T}:{T}", "-v", "/root/rehearsal:/root/rehearsal"], "node2": [] if fresh else ["-v", f"{OLD}/T:{T}", "-v", f"{K}:{K}"]}.get(slot, [])
        must("docker", "run", "-d", "--name", slot, "--hostname", "pc" + slot[-1], "--network", "trial", "--ip", "172.30.0.1" + slot[-1], *mounts, "host26" if slot in ("node2", "node3") else "host24")
        must("docker", "cp", "kit", slot + ":/root/kit")
        at(slot, "chown -R root:root /root/kit; install -d -m 700 -o owner -g owner /home/owner/.ssh")
    print("UP")
elif action == "create":
    for slot in rest[1:]:
        stage = Path(tempfile.mkdtemp())
        shutil.copytree("access", stage / "access")
        for name in ["agent-old", "agent-read", "relay", *(["issue"] if slot in ("node2", "node3") else []), *(["owner"] if slot != "node2" else [])]:
            shutil.copy(PUBS / (name + ".pub"), stage / "access")
        for name in ("bootstrap.pub", "bootstrap.spki-sha256"):
            shutil.copy(PUBS / name, stage / "access")
        must("docker", "cp", str(stage / "access"), slot + ":/home/owner/access")
        at(slot, "install -m 600 -o owner -g owner /home/owner/access/agent-old.pub /home/owner/.ssh/authorized_keys; chown -R owner:owner /home/owner/access")
        made = at(slot, f"cd; bash access/sv-access.sh create {slot} {rest[0]}", "owner")
        if "ACCOUNTS OK" not in made:
            sys.exit(slot + made)
    hosts = {s: dict(host="172.30.0.1" + s[-1], finger=at(s, "ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub").split()[1]) for s in ("node1", "node2", "node3", "node4")}
    print("CREATED " + json.dumps(hosts))
elif action == "split":
    # Until here one machine played both PC2 and PC3. What only PC2 keeps leaves PC3's disk.
    for p in sorted((T / "issuance").iterdir()):
        if p.name in ("bootstrap", "regular", "spent") or p.suffix in (".pub", ".spki-sha256"):
            must("cp", "-a", str(p), str(OLD / "T/issuance/"))
    (OLD / "T/issuance/exchange").mkdir(mode=0o700)
    for name in ("regular", "spent", "sealed"):
        must("rm", "-rf", str(T / "issuance" / name))
    print("SPLIT", sorted(p.name for p in (T / "issuance").iterdir()))
elif action == "lose":
    must("docker", "rm", "-f", "node2")
    must("rm", "-rf", str(OLD), K + "/root", K + "/issuer")
    print("LOST")
