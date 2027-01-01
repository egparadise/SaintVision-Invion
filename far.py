"""Root inside a disposable Linux. Prepares four real SSH hosts for the Windows trial. usage: far.py WINDOWS_ADDRESS OUT PUBS"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ADDRESS, OUT, PUBS, FX = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), Path("/root/fx")
LINUX = ["node1", "node2", "node3", "node4"]
EX = {"node2": ["root.pub", "root.spki-sha256", "issuer.pub", "issuer.spki-sha256"], "node3": ["CP.json", "CP.csr", "signer.pub"]}


def must(*args):
    done = subprocess.run(args, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"prepare {args[:4]}: {done.stdout[-300:]} {done.stderr[-900:]}")
    return done.stdout


def at(slot, text, user="root"):
    done = subprocess.run(["docker", "exec", "-u", user, slot, "bash", "-c", text], capture_output=True, text=True)
    return done.stdout + done.stderr


hosts = {}
for slot in LINUX:
    stage = Path(tempfile.mkdtemp())
    shutil.copytree("access", stage / "access")
    for name in ("agent-old", "agent-read", "relay", "issue"):
        shutil.copy(PUBS / (name + ".pub"), stage / "access")
    if slot != "node2":
        shutil.copy(PUBS / "owner.pub", stage / "access")
    for name in ("bootstrap.pub", "bootstrap.spki-sha256"):
        shutil.copy(FX / "pc5/issuance" / name, stage / "access")
    must("docker", "cp", str(stage / "access"), f"{slot}:/home/owner/access")
    must("docker", "cp", str(FX / slot), f"{slot}:/tmp/binding")
    at(slot, "install -d -m 700 -o owner -g owner /home/owner/.ssh; install -m 600 -o owner -g owner /home/owner/access/agent-old.pub /home/owner/.ssh/authorized_keys; chown -R owner:owner /home/owner/access; "
             "install -d -m 755 /etc/saintvision; install -d -m 700 /etc/saintvision/founding-node /etc/saintvision/founding-node/public /etc/saintvision/node-transition-approval /etc/saintvision/node-transition-approval/issuance /srv/saintvision-node; "
             f"install -d -m 700 /srv/saintvision-node/{slot} /srv/saintvision-node/{slot}/worker; install -m 600 -o root -g root /tmp/binding/fixed-host.json /srv/saintvision-node/{slot}/worker/; install -m 600 -o root -g root /tmp/binding/trial-node.key /srv/saintvision-node/{slot}/worker/; "
             "printf '#!/bin/sh\\necho NTPSynchronized=yes\\n' > /usr/bin/timedatectl; chmod 755 /usr/bin/timedatectl; umask 077; "
             + "".join(f"echo 'public {slot} {n}' > /etc/saintvision/founding-node/public/{n}; " for n in [slot + ".csr", slot + ".json", slot + ".argv.json", *EX.get(slot, [])]))
    made = at(slot, f"cd; bash access/sv-access.sh create {slot} {ADDRESS}", "owner")
    if "ACCOUNTS OK" not in made:
        sys.exit(slot + made)
    if slot != "node2" and "sv-owner" not in at(slot, "cat /home/owner/.ssh/authorized_keys"):
        at(slot, "cat /home/owner/access/owner.pub >> /home/owner/.ssh/authorized_keys")
    hosts[slot] = dict(host=must("docker", "inspect", "-f", "{{.NetworkSettings.Networks.trial.IPAddress}}", slot).strip(),
                       finger=at(slot, "ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub").split()[1])
for name, target in (("state", "trial-state"), ("roster", "trial-rosters"), ("exchange", "node-transition-approval/issuance/exchange")):
    must("docker", "cp", str(FX / name), "node3:/etc/saintvision/" + target)
at("node3", "chown -R root:root /etc/saintvision; chmod -R go-rwx /etc/saintvision/trial-state /etc/saintvision/trial-rosters /etc/saintvision/node-transition-approval")
for name in ("pc5", "exchange", "cases"):
    shutil.copytree(FX / name, OUT / name)
shutil.copy(FX / "ids.json", OUT)
(OUT / "far.json").write_text(json.dumps(hosts))
print("FAR READY")
