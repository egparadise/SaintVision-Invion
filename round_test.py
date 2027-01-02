"""Root on a disposable host that plays 서명 장비. Four containers with real sshd, sudo, accounts and the gate."""
from base64 import b64decode, b64encode
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from uuid import uuid4

from drive import Checks, drive

check, FX = Checks(), Path(sys.argv[1])
TRUST, LINUX, PY = Path("/etc/saintvision/node-transition-approval"), ["node1", "node2", "node3", "node4"], "/opt/saintvision/venv/bin/python"
ids = json.loads((FX / "ids.json").read_text())
case = {p.name: json.loads(p.read_text()) for p in (FX / "cases").iterdir()}
os.umask(0o077)


def run(*args, **k):
    return subprocess.run(args, capture_output=True, text=True, **k)


def at(slot, text, user="root"):
    done = run("docker", "exec", "-u", user, slot, "bash", "-c", text)
    return done.stdout + done.stderr


def must(text, *args, **k):
    done = run(*args, **k)
    if done.returncode:
        sys.exit(f"준비 실패 {text}: {done.stdout[-300:]} {done.stderr[-900:]}")
    return done.stdout


# 서명 장비 side
shutil.copytree(FX / "pc5", TRUST)
shutil.copytree(FX / "exchange", TRUST / "issuance/exchange")
run("chmod", "-R", "go-rwx", "/etc/saintvision/node-transition-approval")
public5 = TRUST / "founding-node/public"
public5.mkdir(parents=True)
for name in ("node5.csr", "node5.json", "node5.argv.json", "bootstrap.pub", "bootstrap.spki-sha256", "transfer.pub", "transfer.spki-sha256"):
    (public5 / name).write_text("public " + name)
keys = Path(tempfile.mkdtemp(dir="/root"))
for name in ("agent-old", "agent-read", "relay", "issue"):
    must("key", "ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(keys / name))
gateway = json.loads(must("net", "docker", "network", "inspect", "trial"))[0]["IPAM"]["Config"][0]["Gateway"]
EX = {"node2": ["root.pub", "root.spki-sha256", "issuer.pub", "issuer.spki-sha256"], "node3": ["CP.json", "CP.csr", "signer.pub"]}
hosts = {}
for slot in LINUX:
    stage = Path(tempfile.mkdtemp())
    shutil.copytree("access", stage / "access")
    for name in ("agent-old", "agent-read", "relay", "issue"):
        shutil.copy(keys / (name + ".pub"), stage / "access")
    for name in ("bootstrap.pub", "bootstrap.spki-sha256"):
        shutil.copy(FX / "pc5/issuance" / name, stage / "access")
    must("copy", "docker", "cp", str(stage / "access"), f"{slot}:/home/owner/access")
    must("copy", "docker", "cp", str(FX / slot), f"{slot}:/tmp/binding")
    at(slot, f"install -d -m 700 -o owner -g owner /home/owner/.ssh; install -m 600 -o owner -g owner /home/owner/access/agent-old.pub /home/owner/.ssh/authorized_keys; chown -R owner:owner /home/owner/access; "
             f"install -d -m 755 /etc/saintvision; install -d -m 700 /etc/saintvision/founding-node /etc/saintvision/founding-node/public /etc/saintvision/node-transition-approval /etc/saintvision/node-transition-approval/issuance /srv/saintvision-node; "
             f"install -d -m 700 /srv/saintvision-node/{slot} /srv/saintvision-node/{slot}/worker; install -m 600 -o root -g root /tmp/binding/fixed-host.json /srv/saintvision-node/{slot}/worker/; umask 077; "
             + "".join(f"echo 'public {slot} {n}' > /etc/saintvision/founding-node/public/{n}; " for n in [slot + ".csr", slot + ".json", slot + ".argv.json", *EX.get(slot, [])]))
    made = at(slot, f"cd; bash access/sv-access.sh create {slot} {gateway}", "owner")
    check(f"{slot} 계정", "ACCOUNTS OK" in made, made)
    ip = must("ip", "docker", "inspect", "-f", "{{.NetworkSettings.Networks.trial.IPAddress}}", slot).strip()
    known = keys / (slot + ".known")
    known.write_text(slot + " " + at(slot, "cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub"))
    hosts[slot] = dict(host=ip, user="sv-relay", port=22, alias=slot, knownHosts=str(known), identity=str(keys / "relay"))
must("state", "docker", "cp", str(FX / "state"), "node3:/etc/saintvision/trial-state")
must("roster", "docker", "cp", str(FX / "roster"), "node3:/etc/saintvision/trial-rosters")
must("exchange", "docker", "cp", str(FX / "exchange"), "node3:/etc/saintvision/node-transition-approval/issuance/exchange")
at("node3", "chown -R root:root /etc/saintvision; chmod -R go-rwx /etc/saintvision/trial-state /etc/saintvision/trial-rosters /etc/saintvision/node-transition-approval")
(TRUST / "relay-hosts.json").write_text(json.dumps(dict(hosts=hosts)))


def turn(name):
    """What the product's import does on the controller: this batch is now the prepared one."""
    at("node3", f"umask 077; echo /etc/saintvision/trial-state/{name} > /etc/saintvision/node-transition-approval/layout-state; rm -rf /etc/saintvision/trial-roster; cp -r /etc/saintvision/trial-rosters/{name} /etc/saintvision/trial-roster")


def pc5(*args, answers=(), timeout=150):
    return drive([PY, "-B", "round_wrap.py", *args], answers, timeout, env={**os.environ, "PYTHONIOENCODING": "utf-8"})


sys.path[:0] = ["/opt/pc5/fieldtrial", "/opt/pc5/tools", "/opt/pc5/deploy/lan"]
import sv_round as client                                                  # noqa: E402
from node_issuance_authority import sign                                    # noqa: E402
from cryptography.hazmat.primitives.serialization import load_pem_private_key  # noqa: E402
cfg = dict(hosts=hosts, nodes=ids["nodes"])
Path("/etc/saintvision/relay.json").write_text(json.dumps(cfg))
entry = Path("/opt/saintvision/renewal-endpoint")      # only the fifth node runs on this host
entry.write_text(f"#!/bin/bash\nexec {PY} -B {Path.cwd()}/node5_endpoint.py \"$@\"\n")
entry.chmod(0o755)


def raw(slot, *words, data=None):
    try:
        return str(client.call(cfg, slot, *words, data=data))
    except ValueError as error:
        return str(error)


ssh = lambda slot, text: run(*[w for w in client.relay.ssh(hosts[slot])[:-3]], text, stdin=subprocess.DEVNULL).stdout
B = case["first"]["batch"]

# S3
from public_trial import before_gather
early_request = before_gather(at,pc5,check)
code, out = pc5("gather")
check("공개 파일을 모음", code == 0 and "GATHERED 26" in out, out)
check("제어 서버에 그대로 놓임", at("node3", "cat /etc/saintvision/founding-public/{root.pub,node1.csr,transfer.pub}") == "public node2 root.pub\npublic node1 node1.csr\npublic transfer.pub")
code, out = pc5("gather")
check("되풀이해도 같음", code == 0 and "GATHERED 26" in out, out)
at("node1", "echo changed > /etc/saintvision/founding-node/public/node1.json")
code, out = pc5("gather")
check("달라진 파일은 덮어쓰지 않음", code and "a different file" in out and "public node1 node1.json" in at("node3", "cat /etc/saintvision/founding-public/node1.json"), out)
at("node1", "echo '-----BEGIN PRIVATE KEY-----' > /etc/saintvision/founding-node/public/node1.json")
code, out = pc5("gather")
check("개인키는 내보내지 않음", code and "node1 public-send: refused: round: public file required" in out, out)
at("node1", "rm /etc/saintvision/founding-node/public/node1.json; ln -s /etc/shadow /etc/saintvision/founding-node/public/node1.json")
check("링크는 따라가지 않음", "refused" in raw("node1", "public-send"))
at("node1", "rm /etc/saintvision/founding-node/public/node1.json; umask 077; echo 'public node1 node1.json' > /etc/saintvision/founding-node/public/node1.json")
check("받기는 node3만", "refused" in raw("node1", "public-receive", data={}))

# S3 to S12: the public founding files between the hosts
E = "/etc/saintvision/handover"
make = lambda slot, name, *files: at(slot, f"umask 077; mkdir -p {E}/{name}; " + "; ".join(f"echo '{slot} {name} {f}' > {E}/{name}/{f}" for f in files))
pc = TRUST / "handover"
code, out = pc5("carry")
check("아직 없으면 옮기지 않음", code == 0 and "CARRIED 0" in out, out)
make("node3", "installation", "installation.json", "installation.sha256", "inventory.json")
code, out = pc5("carry")
check("설치 계획이 두 곳으로 감", code == 0 and "CARRIED 5" in out and (pc / "installation/inventory.json").read_text() == "node3 installation inventory.json\n"
      and at("node2", f"ls {E}/installation; stat -c %a:%u {E} {E}/installation {E}/installation/installation.json").split() == ["installation.json", "installation.sha256", "700:0", "700:0", "600:0"], out)
code, out = pc5("carry")
check("다시 해도 그대로", code == 0 and "CARRIED 0" in out, out)
fd = os.open(pc / "installation/installation.sig", os.O_CREAT | os.O_WRONLY, 0o600); os.write(fd, b"signature"); os.close(fd)
make("node2", "installation", "chain.pem")
make("node2", "history-temporary", "history.json")
code, out = pc5("carry")
check("서명과 체인과 이력", code == 0 and "CARRIED 4" in out and at("node3", f"cat {E}/installation/installation.sig") == "signature" and "node2 installation chain.pem" in at("node3", f"cat {E}/installation/chain.pem"), out)
make("node3", "plan-full", "plan.json", "legacy.json", "use01b.json")
make("node2", "plan-full", *(r + ".pem" for r in ("CP", "node1", "node2", "node3", "node4", "node5")))
make("node3", "bundles", *(s + ".tar" for s in ("node1", "node2", "node4", "node5")))
make("node3", "limits", *(s + ".json" for s in ("node1", "node2", "node3", "node4", "node5")))
make("node4", "limits", "node4.json")
code, out = pc5("carry")
check("다른 한도 파일이 먼저 있으면 아무것도 옮기지 않음", code and "서로 다름: limits/node4.json" in out and "CARRIED" not in out and not at("node1", f"ls {E}/bundles 2>/dev/null"), out)
at("node4", f"rm -r {E}/limits")
at("node2", "umask 077; mkdir -p /etc/saintvision/node-transition-approval/issuance/bootstrap/trial; echo sealed > /etc/saintvision/node-transition-approval/issuance/bootstrap/trial/closure.json")
code, out = pc5("carry")
check("본 계획, 인증서, 봉인, 노드 묶음", code == 0 and "CARRIED 21" in out and at("node3", f"cat {E}/closure/closure.json").strip() == "sealed" and at("node1", f"ls {E}/bundles").strip() == "node1.tar" and at("node4", f"ls {E}/bundles").strip() == "node4.tar", out)
check("한도 파일은 자기 것만, node3의 것은 그대로", all(at(s, f"ls {E}/limits; cat {E}/limits/{s}.json").strip() == f"{s}.json\nnode3 limits {s}.json" for s in ("node1", "node2", "node4"))
      and [p.name for p in (pc / "limits").iterdir()] == ["node5.json"] and (pc / "limits/node5.json").read_text() == "node3 limits node5.json\n" and len(at("node3", f"ls {E}/limits").split()) == 5)
at("node2", f"echo other > {E}/plan-full/legacy.json")
make("node2", "plan-temporary", "CP.pem")
code, out = pc5("carry")
check("내용이 다르면 아무것도 옮기지 않음", code and "서로 다름: plan-full/legacy.json" in out and "CARRIED" not in out and not at("node3", f"ls {E}/plan-temporary 2>/dev/null"), out)
make("node3", "plan-full", "legacy.json"); at("node2", f"rm {E}/plan-full/legacy.json; echo '-----BEGIN PRIVATE KEY-----' > {E}/plan-temporary/CP.pem")
code, out = pc5("carry")
check("개인키는 나르지 않음", code and "public file required" in out and not at("node3", f"ls {E}/plan-temporary 2>/dev/null"), out)
at("node2", f"rm {E}/plan-temporary/CP.pem; ln -s /etc/shadow {E}/plan-temporary/CP.pem")
code, out = pc5("carry")
check("링크는 나르지 않음", code and "CARRIED" not in out, out)
at("node2", f"rm {E}/plan-temporary/CP.pem")
code, out = pc5("carry")
check("고친 뒤 이어 감", code == 0 and "CARRIED 1" in out, out)
for slot, words in (("node1", ("handover-store", "plan-full", "plan.json")), ("node3", ("handover-store", "plan-full", "plan.json")), ("node2", ("handover-send", "plan-full", "plan.json")),
                    ("node3", ("handover-send", "plan-full", "../x.json")), ("node3", ("handover-send", "other", "plan.json")), ("node1", ("handover-store", "bundles", "node2.tar")), ("node3", ("handover-send", "limits", "node3.json")), ("node1", ("handover-store", "limits", "node2.json"))):
    check("표에 없는 것은 거절: " + slot + " " + " ".join(words), "refused" in raw(slot, *words, data=dict(files={words[2]: "eA=="})) or "거절" in raw(slot, *words, data={}))

from public_trial import hosts_trial
def stage5(path, data):
    (pc / path).parent.mkdir(exist_ok=True)
    (pc / path).write_bytes(data)
hosts_trial(at, pc5, stage5, lambda path: client.digest((pc / path).read_bytes()), check, early_request)
if os.getenv("CARRY_ONLY"):
    check.done("PUBLIC SSH COMPLETE")

# before the seal
(TRUST / "relay.json").write_text(json.dumps(cfg))
check("닫기 전에는 갱신 명령이 안 됨", all("refused" in raw("node3", *w, data={}) or "거절" in raw("node3", *w, data={}) for w in (("observe", "source", "a" * 64), ("place", B), ("export", B))))
early = [raw("node1", "boot-send", "request", "node1"), raw("node3", "boot-store", "request", "node1", data=dict(file="e30="))]
check("닫기 전에는 부팅 파일도 나르지 않음", all("refused" in x or "거절" in x for x in early) and "1" == at("node3", "test -e /etc/saintvision/boot-relay; echo $?").strip(), early)
key = lambda name="encrypted.key": load_pem_private_key((FX / "pc5/bootstrap" / name).read_bytes(), b"trial passphrase")
ca = (FX / f"pc5/issuance/regular/{ids['tenant']}/ca.pem").read_bytes()
scope = {k: ids[k] for k in ("tenant", "epoch", "nodes")}
packet = lambda s, k: dict(scope=s, ca=b64encode(ca).decode(), signature=sign(client.SEAL, dict(scope=s, ca=client.digest(ca)), k))
swapped = dict(scope, nodes={**ids["nodes"], "node1": ids["nodes"]["node2"], "node2": ids["nodes"]["node1"]})
check("다른 사람이 서명하면 닫지 않음", "refused" in raw("node1", "seal", data=packet(scope, key("other.key"))))
check("서명이 맞아도 이 PC의 노드와 다르면 닫지 않음", "signed scope differs" in raw("node1", "seal", data=packet(swapped, key())))
check("그동안 창설 명령은 그대로", "ENTRY layout-endpoint" in ssh("node1", "sudo -n /opt/saintvision/layout-endpoint"))
code, out = pc5("seal", answers=[(r"BACKUP DONE 를 적으세요: ", "no")])
check("백업을 끝냈다고 적지 않으면 서명도 닫기도 없음", code and "멈췄습니다" in out and "passphrase" not in out and "ENTRY" in ssh("node1", "sudo -n /opt/saintvision/layout-endpoint"), out)
at("node4", "mv /srv/saintvision-node/node4/worker/fixed-host.json /tmp/fh")
code, out = pc5("seal")
check("한 대라도 답하지 않으면 시작하지 않음", code and "node4 facts" in out and "BACKUP DONE" not in out, out)
at("node4", "mv /tmp/fh /srv/saintvision-node/node4/worker/fixed-host.json")
code, out = pc5("seal", answers=[(r"BACKUP DONE 를 적으세요: ", "BACKUP DONE"), (r"passphrase: ", "trial passphrase")])
check("서명 한 번으로 네 대를 닫음", code == 0 and "RENEWAL ONLY node1 node2 node3 node4" in out, out)
check("창설 명령이 닫힘", all("ENTRY" not in ssh(s, "sudo -n /opt/saintvision/layout-endpoint") for s in LINUX))
check("백업 명령도 닫힘", "ENTRY" not in ssh("node1", f"sudo -n /opt/saintvision/founding-backup-endpoint send {B} node1 config"))
code, out = pc5("seal")
check("다시 해도 암호 없이 같은 결과", code == 0 and "passphrase" not in out and "RENEWAL ONLY" in out, out)
check("닫은 뒤 다른 대상으로 바꾸지 못함", "different file" in raw("node1", "seal", data=packet(dict(scope, nodes={**ids["nodes"], "node5": "nod_" + "7" * 26}), key())))

# After the seal: the three public files of a boot registration, and nothing else
import time                                                                # noqa: E402
from datetime import datetime, timedelta, timezone                         # noqa: E402
from cryptography.hazmat.primitives import serialization as ser            # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
operator = Ed25519PrivateKey.generate()
spki = operator.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
(keys / "operator.pub").write_bytes(operator.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
(keys / "operator.spki-sha256").write_text(client.digest(spki))
for s in LINUX:
    for name in ("operator.pub", "operator.spki-sha256"):
        must("operator", "docker", "cp", str(keys / name), f"{s}:{TRUST}/{name}")
    at(s, f"chown root:root {TRUST}/operator.*; chmod 600 {TRUST}/operator.*")
PURPOSE, Z = "saintvision/node-host-boot/v1", lambda t: t.astimezone(timezone.utc).isoformat()
line = lambda doc: client.canonical(doc).rstrip(b"\n") + b"\n"
b64 = lambda data: b64encode(data).decode()


def wanted(slot, **more):
    return dict(dict(tenant=ids["tenant"], epoch=ids["epoch"], node=ids["nodes"][slot], container="1" * 64, previous=None, layout="2" * 64, host="3" * 64,
                     policy="4" * 64, certificate="5" * 64), **more)


def admitted(target, age=0, **more):
    begun = datetime.now(timezone.utc) - timedelta(seconds=age)
    return dict(dict(purpose=PURPOSE, target=target, observed=Z(begun), expires=Z(begun + timedelta(seconds=300))), **more)


def keep(slot, kind, about, data):
    done = subprocess.run(["docker", "exec", "-i", slot, "/usr/local/sbin/sv-round", "boot-keep", kind, about], input=data, capture_output=True)
    return (done.stdout + done.stderr).decode()


def registered(slot, target, sign_with=operator, timeout=90):
    """The owner at three machines: NB-10a has been kept, NB-10b and NB-235a follow what the window says."""
    made, began = {}, time.monotonic()

    def admit():
        made["at"] = time.monotonic()
        made["grant"] = line(admitted(target))
        made["kept"] = keep("node3", "grant", slot, made["grant"])

    def signed():
        home = TRUST / "handover" / ("boot-" + client.digest(made["grant"]))
        made["same"] = (home / "grant.json").read_bytes() == made["grant"]
        part = home / "grant.part"
        part.write_bytes(sign_with.sign(PURPOSE.encode() + b"\0" + made["grant"]))
        part.chmod(0o600)
        part.replace(home / "grant.sig")
    code, out = pc5("boot", slot, answers=[(r"요청을 놓음 [0-9a-f]{64}", admit), (r"서명할 폴더", signed)], timeout=timeout)
    made["carried"] = time.monotonic() - made.get("at", began)
    return code, out, made


old, new = line(wanted("node1", container="9" * 64)), line(wanted("node1"))
check("이 노드의 요청만 간직함", "BOOT_KEPT request node1 " + client.digest(old) in keep("node1", "request", "node1", old) and "refused" in keep("node1", "request", "node1", line(wanted("node2")))
      and "refused" in keep("node2", "request", "node1", new) and "refused" in keep("node1", "request", "node1", new.rstrip(b"\n")))
time.sleep(1.1)
check("다시 만든 요청은 나란히 놓임", "BOOT_KEPT" in keep("node1", "request", "node1", new) and len(at("node1", "ls /etc/saintvision/boot-relay/node1").split()) == 2)
for s in ("node1", "node3", "node4"):
    target = wanted(s)
    keep(s, "request", s, line(target))
    code, out, made = registered(s, target)
    name = client.digest(made.get("grant", b""))
    files = at(s, f"cd /etc/saintvision/boot-relay/{s}; sha256sum grant-{name}.json; stat -c '%s %a %u' grant-{name}.json grant-{name}.sig; stat -c '%a %u' . ..")
    check(f"{s}: 요청, 확인, 서명이 모두 원문대로 놓임", code == 0 and f"BOOT FILES DONE {s} {name}" in out and made["same"] and "BOOT_KEPT grant" in made["kept"] and files.split()[0] == name
          and "64 600 0" in files and files.count("700 0") == 2, out + files)
    left_ = re.search(r"남은 시간 ([0-9]+)초", out)
    print(f"TIME {s}: admit부터 서명이 놓일 때까지 {made['carried']:.1f}초, 창이 적은 남은 시간 {left_ and left_[1]}초", flush=True)
    check(f"{s}: 나르는 시간이 30초 안", left_ and int(left_[1]) >= 270, out)
bad, good = lambda target, kind, data: raw(target, "boot-store", kind, "node1", data=dict(file=b64(data))), wanted("node1")
listed = lambda: [at(s, "find /etc/saintvision/boot-relay -type f | sort | xargs sha256sum") for s in LINUX]
before = listed()
for name, data in (("다른 노드", admitted(wanted("node2"))), ("다른 목적", admitted(good, purpose="saintvision/founding-first-start/v1")), ("모르는 칸", admitted(good, key="x")), ("지난 확인", admitted(good, age=301)),
                   ("긴 기한", admitted(good, expires=Z(datetime.now(timezone.utc) + timedelta(seconds=900)))), ("앞선 시각", admitted(good, age=-60)), ("다른 세대", admitted(wanted("node1", epoch="other"))),
                   ("대상이 글자", admitted("x")), ("요청을 확인으로", good)):
    check("확인 거절: " + name, "refused" in bad("node1", "grant", line(data)), name)
check("확인 거절: 다듬은 글", all("refused" in bad("node1", "grant", x) for x in (line(admitted(good)).rstrip(b"\n"), json.dumps(admitted(good), indent=1).encode(), b"", b"x" * 40000, b"-----BEGIN PRIVATE KEY-----\n")))
check("요청 거절", all("refused" in bad("node3", "request", x) for x in (line(wanted("node2")), line(wanted("node1", container="x")), line(wanted("node1", token="x")), line(admitted(good)))))
name = re.search(r"grant-([0-9a-f]{64})[.]sig", at("node1", "ls /etc/saintvision/boot-relay/node1"))[1]
put_sig = lambda grant, data: raw("node1", "boot-store", "signature", "node1", data=dict(grant=grant, signature=b64(data)))
fresh = line(admitted(good))
check("서명 거절: 확인이 먼저", "refused" in put_sig(client.digest(fresh), operator.sign(PURPOSE.encode() + b"\0" + fresh)) and listed() == before)
check("확인은 놓임", "sha256" in bad("node1", "grant", fresh))
other = Ed25519PrivateKey.generate()
check("서명 거절: 다른 키, 다른 목적, 길이", all("refused" in put_sig(client.digest(fresh), x) for x in (other.sign(PURPOSE.encode() + b"\0" + fresh), operator.sign(b"other\0" + fresh), operator.sign(fresh), b"x" * 63, b"x" * 65)))
check("서명은 한 번 놓이고 달라지지 않음", "sha256" in put_sig(client.digest(fresh), operator.sign(PURPOSE.encode() + b"\0" + fresh)) and "sha256" in put_sig(client.digest(fresh), operator.sign(PURPOSE.encode() + b"\0" + fresh)))
at("node1", f"echo ' ' >> /etc/saintvision/boot-relay/node1/grant-{client.digest(fresh)}.json")
check("놓인 확인이 바뀌었으면 서명을 받지 않음", "refused" in put_sig(client.digest(fresh), operator.sign(PURPOSE.encode() + b"\0" + fresh)))
code, out, made = registered("node2", wanted("node2"), timeout=12)
check("요청이 없으면 놓지 않고 기다림", code and "요청을 놓음" not in out and "TIMEOUT" in out, out)
keep("node2", "request", "node2", line(wanted("node2")))
code, out, made = registered("node2", wanted("node2"), sign_with=other)
check("잘못 서명하면 놓이지 않음", code and "wrong signature" in out and "BOOT FILES DONE node2" not in out and not re.search("[.]sig", at("node2", "ls /etc/saintvision/boot-relay/node2")), out)
check("이 요청에 대한 것이 아닌 확인은 간직하지 않음", "no such request here" in keep("node3", "grant", "node2", line(admitted(wanted("node2", container="8" * 64)))))
never = line(admitted(wanted("node1", container="7" * 64)))
check("묻지 않은 확인은 노드가 받지 않음", "did not ask" in bad("node1", "grant", never))
asked_ = f"/etc/saintvision/boot-relay/node1/request-{client.digest(line(good))}.json"
later = line(admitted(good, age=1))
at("node1", f"touch -d '16 minutes ago' {asked_}")
check("15분이 지난 요청의 확인은 받지 않음", "did not ask" in bad("node1", "grant", later))
check("사람이 그 PC에서 다시 간직하면 받음", "BOOT_KEPT" in keep("node1", "request", "node1", line(good)) and "sha256" in bad("node1", "grant", later))
came = f"/etc/saintvision/boot-relay/node1/received-{client.digest(line(good))}.json"
at("node3", f"touch -d '2 hours ago' {came}")
aged = at("node3", f"stat -c %Y {came}")
check("같은 요청이 다시 와도 새것이 되지 않음", "sha256" in bad("node3", "request", line(good)) and aged == at("node3", f"stat -c %Y {came}") and "No such" not in aged, aged)
four = lambda n: raw("node3", "boot-store", "request", "node4", data=dict(file=b64(line(wanted("node4", container=f"{n:064x}")))))
room = [four(n) for n in range(33)]
count = at("node3", "ls /etc/saintvision/boot-relay/node4 | grep -c received-").strip()
check("받은 요청은 자리마다 32개까지", "sha256" in room[30] and "too many boot files" in room[31] + room[32] and count == "32" and "sha256" in four(0), (room[29:], count))
fill = [bad("node1", "grant", line(admitted(good, age=2 + n))) for n in range(33)]
count = at("node1", "ls /etc/saintvision/boot-relay/node1 | grep -c 'grant-.*json'").strip()
check("받은 확인도 32개까지", "too many boot files" in fill[-1] and count == "32", (fill[-1], count))


def asks(text):
    try:
        return client.boot_request(cfg, "node1", text)["node"]
    except ValueError as error:
        return str(error)


check("PC5가 조직과 세대를 따로 대조", asks(line(good)) == ids["nodes"]["node1"] and "세대" in asks(line(wanted("node1", epoch="00000000-0000-4000-8000-000000000001")))
      and "조직" in asks(line(wanted("node1", tenant="00000000-0000-4000-8000-000000000001"))))


def late():
    """The grant runs out while the signature is being placed."""
    import contextlib
    import io
    import threading
    grant, real, said = line(admitted(good, age=295)), client.call, io.StringIO()
    home = TRUST / "handover" / ("boot-" + client.digest(grant))

    def sign_it():
        while not (home / "grant.json").exists():
            time.sleep(.05)
        part = home / "grant.part"
        part.write_bytes(operator.sign(PURPOSE.encode() + b"\0" + grant))
        part.chmod(0o600)
        part.replace(home / "grant.sig")

    def answer(_cfg, _slot, word, kind, _about, data=None):
        if word == "boot-send":
            return dict(files=dict(file=b64(line(good) if kind == "request" else grant)))
        if kind == "signature":
            time.sleep(6)
            return dict(sha256=client.digest(operator.sign(PURPOSE.encode() + b"\0" + grant)))
        return dict(sha256=client.digest(line(good) if kind == "request" else grant))
    threading.Thread(target=sign_it, daemon=True).start()
    client.call = answer
    try:
        with contextlib.redirect_stdout(said):
            client.boot("node1")
        return "끝남 " + said.getvalue()
    except ValueError as error:
        return f"{error} | {said.getvalue()}"
    finally:
        client.call = real


text = late()
check("놓는 동안 기한이 지나면 끝났다고 하지 않음", "5분이 지났습니다" in text and "BOOT FILES DONE node1" not in text and "서명할 폴더" in text, text)
gate = lambda slot, words: run(*client.relay.ssh(hosts[slot])[:-3], words, stdin=subprocess.DEVNULL).returncode
for s, words in (("node1", "boot-keep request node1"), ("node1", "boot-store request node1"), ("node1", "boot-send grant node1"), ("node1", "boot-send request node2"), ("node1", "boot-store grant node2"), ("node3", "boot-send request node1"),
                 ("node3", "boot-store grant node1"), ("node3", "boot-store grant node3"), ("node3", "boot-store request node3"), ("node3", "boot-store request node5"), ("node1", "boot-store key node1"), ("node1", "boot-send request ../node1")):
    check("관문 거절: " + s + " " + words, gate(s, "sv-round " + words) == 64)
check("닫은 뒤 다른 창설 파일은 여전히 나르지 않음", pc5("carry")[0] and all("refused" in raw(*w, data=dict(files={"plan.json": "eA=="})) for w in (("node1", "handover-store", "plan-full", "plan.json"), ("node2", "handover-store", "plan-full", "plan.json"), ("node3", "handover-send", "plan-full", "plan.json"))))

# S14, first renewal
code, out = pc5("observe")
nonce = re.search(r"nonce\s+([0-9a-f]{64})", out)
check("다섯 대 관측을 제어 서버에 놓음", code == 0 and "OBSERVED 5" in out and nonce and len(at("node3", f"ls /etc/saintvision/renewal-proofs/{nonce[1]}").split()) == 5, out)
turn("first")
empty = lambda: all(not at(s, "ls -A /etc/saintvision/renewal-relay /etc/saintvision/s14 2>/dev/null | grep -v ':$'; ls /etc/saintvision/sv-renewal-window /etc/saintvision/.sv-round-* 2>/dev/null").strip() for s in LINUX)
code, out = pc5("round", "f" * 64)
check("준비된 묶음이 아니면 거절", code and "not the prepared batch" in out, out)
mine = TRUST / "issuance/exchange" / case["first"]["operation"] / "approval.json"
mine.rename("/root/keep")
shutil.copy(TRUST / "issuance/exchange" / case["second"]["operation"] / "approval.json", mine)
code, out = pc5("round", B)
check("이 PC에서 확인한 갱신이 아니면 시작하지 않음", code and "이 PC에서 확인한 갱신이 아닙니다" in out and "PLACE" not in out, out)
os.replace("/root/keep", mine)
code, out = pc5("round", B, answers=[(r"PLACE 를 적으세요: ", "no")])
check("PLACE를 적지 않으면 아무것도 놓지 않음", code and empty(), out)
got = client.call(cfg, "node3", "export", B)
own = lambda s: got["nodes"][ids["nodes"][s]]
place = lambda s, **k: raw(s, "place", B, data={**dict(first=True, approval=got["approval"], files=own(s)), **k})
other = client.canonical(json.loads((FX / "exchange" / case["second"]["operation"] / "approval.json").read_text()))
check("다른 확인서와 섞으면 거절하고 남기지 않음", "refused" in place("node1", approval={**got["approval"], "confirmation.json": b64encode(other).decode()}) and empty())
check("다른 노드의 묶음이면 거절하고 남기지 않음", "proposal differs" in place("node1", files=own("node2")) and empty())
check("첫 갱신인지 다르게 말하면 거절", "first or regular" in place("node1", first=False) and empty())
check("모르는 이름의 파일은 거절", "unexpected file names" in place("node1", files={**own("node1"), "../x": "eA=="}) and empty())
bad = b64encode(b"-----BEGIN PRIVATE KEY-----\n").decode()
check("개인키가 섞이면 거절", "public file required" in place("node1", files={**own("node1"), "ca.pem": bad}) and empty())
at("node2", "rm -rf /etc/saintvision/renewal-bundle; install -d -m 700 /etc/saintvision/renewal-relay /etc/saintvision/renewal-relay/" + "c" * 64)
code, out = pc5("round", B, answers=[(r"PLACE 를 적으세요: ", "PLACE")])
check("앞선 갱신이 남은 PC가 있으면 이름을 보여 주고 멈춤", code and "node2 place" in out and "earlier renewal" in out and "ROUND READY" not in out, out)
at("node2", "rmdir /etc/saintvision/renewal-relay/" + "c" * 64)
code, out = pc5("round", B, answers=[(r"PLACE 를 적으세요: ", "PLACE")])
check("같은 명령으로 이어서 모두 열고 검사까지 됨", code == 0 and "OPEN node1 node2 node3 node4" in out and "ROUND READY 5" in out, out)
check("설치가 관문을 지남", all("ENTRY s14-install" in ssh(s, f"sudo -n /opt/saintvision/s14-install {s} {B} {ids['nodes'][s]}") for s in LINUX))
check("제어 서버의 검사도 지남", "ENTRY s14-check" in ssh("node3", f"sudo -n /opt/saintvision/s14-check node5 {B} {ids['nodes']['node5']}"))
plan = json.loads(at("node3", f"cat /etc/saintvision/s14/{B}/node5/check/plan.json"))
check("계획이 승인된 도구의 모양", set(plan) == {"slot", "node", "batch", "bundle", "state", "checked"} and at("node3", f"test -s {plan['checked']} && echo yes").strip() == "yes", plan)
check("서명 장비 노드의 파일도 놓임", {p.name for p in (TRUST / "renewal-node5" / B / "inspect-install").iterdir()} >= {"batch.json", "rotation.json", "node-cert.pem"})
kept = TRUST / "issuance/exchange" / case["first"]["operation"] / "batch.json"
check("해시를 대조한 묶음을 이 PC에 보존함", client.digest(kept.read_bytes()) == B)
same = kept.read_bytes()
kept.write_bytes(same + b" ")
code, out = pc5("round", B, answers=[(r"PLACE 를 적으세요: ", "PLACE")])
check("보존한 묶음과 다르면 아무것도 놓지 않음", code and "다른 묶음이 이미 있습니다" in out and "OPEN" not in out, out)
kept.write_bytes(same)
was = at("node3", f"sha256sum /etc/saintvision/s14/{B}/checked.json")
code, out = pc5("round", B, answers=[(r"PLACE 를 적으세요: ", "PLACE")])
check("10분이 지나면 같은 명령으로 검사만 새로 함", code == 0 and "ROUND READY" in out and at("node3", f"sha256sum /etc/saintvision/s14/{B}/checked.json") != was, out)
# The owner checks again before every install while the other window asks the same hosts for files every few seconds.
PLACE_ = [(r"PLACE 를 적으세요: ", "PLACE")]
again_ = []
def while_first():
    for _ in range(6):
        again_.append(pc5("round", B, answers=PLACE_))
    return "\x03"
code, out = pc5("first", B, answers=[(r"닫지 마세요", while_first)], timeout=400)
check("나르는 창이 떠 있는 동안 여섯 번 다시 해도 모두 됨", len(again_) == 6 and all(c == 0 and "ROUND READY 5" in o for c, o in again_), again_)
check("그동안 나르는 창도 멈추지 않음", "다시 해 봅니다" not in out, out)
busy = subprocess.Popen(["docker", "exec", "node1", "flock", "/run/sv-round.lock", "sleep", "6"])
import time as clock_
clock_.sleep(1)
began_ = clock_.monotonic()
code, out = pc5("round", B, answers=PLACE_)
check("한 PC가 잠깐 바쁘면 기다렸다가 됨", code == 0 and "ROUND READY 5" in out and clock_.monotonic() - began_ > 3, out)
busy.wait()
busy = subprocess.Popen(["docker", "exec", "node1", "flock", "/run/sv-round.lock", "sleep", "45"])
clock_.sleep(1)
code, out = pc5("round", B, answers=PLACE_)
check("계속 바쁘면 까닭을 말하고 멈춤", code and "node1 place" in out and "still busy" in out and "ROUND READY" not in out, out)
busy.terminate(); at("node1", "pkill -f 'sleep 45'; true"); busy.wait()
S2 = case["second"]["batch"]
turn("second")
code, out = pc5("round", S2, answers=[(r"PLACE 를 적으세요: ", "PLACE")])
check("앞 갱신이 열려 있으면 다음 갱신을 놓지 않음", code and "earlier renewal" in out and "ENTRY" in ssh("node1", f"sudo -n /opt/saintvision/s14-install node1 {B} {ids['nodes']['node1']}"), out)
turn("first")
check("중단", "paused" in at("node1", f"bash access/sv-access.sh pause {B}", "owner") or "paused" in at("node1", f"cd; bash access/sv-access.sh pause {B}", "owner"))
code, out = pc5("round", B, answers=[(r"PLACE 를 적으세요: ", "PLACE")])
check("사용자가 중단한 것은 서명 장비에서 다시 열지 못함", code and "node1 place" in out and "paused by the owner" in out, out)
check("그 PC에서는 계속 거절", "ENTRY" not in ssh("node1", f"sudo -n /opt/saintvision/s14-install node1 {B} {ids['nodes']['node1']}"))
check("그 PC의 본체에서는 다시 엶", "OPEN node1" in at("node1", f"cd; bash access/sv-access.sh open {B}", "owner"))
# The owner's stop against a placement from the signing host, at many different moments.
import threading, time
seen = []
for turn_ in range(16):
    answer = {}
    def put_(): answer["place"] = place("node1")
    def stop_(): answer["pause"] = at("node1", f"cd; bash access/sv-access.sh pause {B}", "owner")
    both = [threading.Thread(target=put_), threading.Thread(target=stop_)]
    first_, later = both if turn_ % 2 else both[::-1]
    first_.start(); time.sleep(turn_ // 2 * 0.12); later.start()
    for one in both: one.join()
    left = at("node1", f"ls /etc/saintvision/sv-renewal-window /etc/saintvision/renewal-relay/{B} /etc/saintvision/s14/{B} 2>/dev/null; true").strip()
    seen.append(("paused" in answer["pause"], left == "", "paused by the owner" in place("node1"), "open" in answer["place"]))
    again = at("node1", f"cd; bash access/sv-access.sh open {B}", "owner")
    if "OPEN node1" not in again: seen.append(again)
check("동시에 놓아도 중단한 창은 닫힌 채로 남음", len(seen) == 16 and all(a and b and c for a, b, c, _ in seen), seen)
print("     놓기가 먼저 끝난 횟수", sum(row[3] for row in seen if len(row) == 4), "/ 16", flush=True)
# S14, the files of the first renewal. Everything is carried by one command that waits
S = "/opt/saintvision/venv/bin/python -B /opt/saintvision/stub/trial_first.py "
for s in LINUX:
    at(s, f"install -m 600 -o root -g root /tmp/binding/trial-node.key /srv/saintvision-node/{s}/worker/")
node, results, FILES = ids["nodes"], TRUST / "renewal-node5" / B / "results", "/etc/saintvision/s14-files/" + B
code, out = pc5("first", "x" * 64)
check("나르기: 해시가 아니면 거절", code and "소문자 64자" in out, out)
code, out = pc5("first", case["second"]["batch"])
check("나르기: 열리지 않은 묶음은 거절", code and "not open here" in out and "놓음" not in out, out)


def receipts():
    for s in LINUX:
        at(s, S + f"receipt {s} {B}")
    results.mkdir(mode=0o700, exist_ok=True)
    (results / "install.json").write_text(json.dumps(dict(nodeId=node["node5"])))


code, out = pc5("first", B, answers=[(r"닫지 마세요", lambda: receipts() and None), (r"\[node5\] 설치 영수증", "\x03")])
check("나르기: 설치 영수증 다섯 장을 제어 서버에 놓음", all(f"[{s}] 설치 영수증을 놓음" in out for s in client.SLOTS) and code, out)
check("나르기: 놓인 영수증이 노드의 것과 같음", at("node3", f"sha256sum < {FILES}/receipts/node1.json") == at("node1", f"sha256sum < /etc/saintvision/s14/{B}/node1/install/installed.json"))
permit = lambda s, seconds=290: at("node4", S + f"permit {node[s]} {B} {seconds}")
done = lambda s: at(s, S + f"done {s} {B} {node[s]}")
was = {}


def first_permit():
    permit("node1", -5), permit("node1"), permit("node1", 100)
    return None


def again():
    was["first"] = at("node1", f"sha256sum {FILES}/finalize/permit.json")
    permit("node1", 299)
    return None


def finish1():
    was["second"] = at("node1", f"sha256sum {FILES}/finalize/permit.json")
    was["done"] = done("node1")
    permit("node2"), permit("node3")
    return None


def finish3():
    was["3"] = done("node2") + done("node3")
    return None


def closed3():
    was["closed"] = ssh("node3", "sv-finish " + B)
    permit("node4"), permit("node5")
    return None


def finish5():
    was["4"] = done("node4")
    was["5"] = sorted(p.name for p in (TRUST / "renewal-node5" / B / "finalize").iterdir())
    (results / "attest-finalized.json").write_text(json.dumps(dict(nodeId=node["node5"])))
    (results / "finalize.json").write_text("{}")
    return None


code, out = pc5("first", B, answers=[(r"이미 놓인 설치 영수증 node1 node2 node3 node4 node5", lambda: at("node3", S + "commits " + B) and None), (r"\[node5\] 서버의 커밋", first_permit),
                                     (r"\[node1\] 첫 마감 허가", again), (r"\[node1\] 첫 마감 허가", finish1), (r"\[node3\] 첫 마감 허가", finish3), (r"\[node3\] 마감 증명", closed3),
                                     (r"\[node5\] 첫 마감 허가", finish5)], timeout=240)
check("나르기: 끊긴 데서 이어서 끝까지", code == 0 and "FIRST FILES DONE" in out and out.count("설치 영수증을 놓음") == 0, (out, was))
check("나르기: 만료 시각과 다음 블록을 보여 줌", re.search(r"\[node1\] 첫 마감 허가를 놓음\. \d\d:\d\d:\d\d까지 그 PC에서 마감하세요 \(NB-142c\)", out) and "(NB-173 finalize)" in out, out)
check("나르기: 새로 받은 허가로 바뀜", was.get("first") != was.get("second") and "DONE done" in was.get("done", ""), was)
check("나르기: 제어 서버가 먼저 닫혀도 남은 노드의 것을 나름", "archived" in was.get("closed", "") and "DONE done" in was.get("4", ""), was)
check("나르기: 서명 장비 노드의 폴더에는 정해진 세 파일만", was.get("5") == ["commit-receipt.json", "first-release.json", "first-release.sig"], was)
check("나르기: 마감 증명 다섯 장", at("node3", f"ls {FILES}/proofs").split() == [s + ".json" for s in client.SLOTS] and node["node2"] in at("node3", f"cat {FILES}/proofs/node2.json"))
check("나르기: root만 읽음", at("node3", f"stat -c '%a %u' {FILES} {FILES}/proofs {FILES}/proofs/node1.json") == "700 0\n700 0\n600 0\n")
code, out = pc5("first", B)
check("나르기: 다시 하면 바로 끝남", code == 0 and "이미 놓인 마감 증명" in out and "FIRST FILES DONE" in out, out)
packed = lambda doc: dict(files={k: b64encode(v if type(v) is bytes else json.dumps(v).encode()).decode() for k, v in doc.items()})
late = "2999-01-01T00:00:00+00:00"
mark = at("node1", f"sha256sum {FILES}/finalize/*")
check("나르기: 다른 노드의 허가는 거절", "another permit" in raw("node1", "first-store", "permit", "node1", B, data=packed({"permit.json": dict(node=node["node2"], batch=B, expires=late), "permit.sig": b"1" * 64})))
check("나르기: 다른 묶음의 허가는 거절", "another permit" in raw("node1", "first-store", "permit", "node1", B, data=packed({"permit.json": dict(node=node["node1"], batch="a" * 64, expires=late), "permit.sig": b"1" * 64})))
check("나르기: 다른 노드의 커밋은 거절", "another node" in raw("node1", "first-store", "commit", "node1", B, data=packed({"commit-receipt.json": dict(nodeId=node["node2"])})))
check("나르기: 커밋은 덮어쓰지 않음", "different file" in raw("node1", "first-store", "commit", "node1", B, data=packed({"commit-receipt.json": dict(nodeId=node["node1"])})))
check("나르기: 모르는 이름과 개인키는 거절", "unexpected file names" in raw("node1", "first-store", "commit", "node1", B, data=packed({"../x": dict(nodeId=node["node1"])})) and
      "public file required" in raw("node1", "first-store", "commit", "node1", B, data=packed({"commit-receipt.json": b"-----BEGIN PRIVATE KEY-----"})))
check("나르기: 거절한 뒤 그대로", mark == at("node1", f"sha256sum {FILES}/finalize/*"))
for s, *words in (("node1", "first-send", "receipt", "node2"), ("node1", "first-send", "permit", "node1"), ("node1", "first-send", "commit", "node1"), ("node1", "first-store", "proof", "node1"), ("node1", "first-store", "permit", "node2"),
                  ("node3", "first-send", "permit", "node3"), ("node3", "first-store", "commit", "node1"), ("node4", "first-send", "commit", "node4"), ("node4", "first-send", "proof", "node1"), ("node1", "first-have")):
    check(f"나르기 관문 거절: {s} {' '.join(words)}", run(*client.relay.ssh(hosts[s])[:-3], " ".join(["sv-round", *words, B]), stdin=subprocess.DEVNULL).returncode == 64)
check("나르기: 중단한 뒤에는 나르지 않음", "paused" in at("node1", f"cd; bash access/sv-access.sh pause {B}", "owner") and "not open here" in raw("node1", "first-send", "proof", "node1", B))
at("node1", f"cd; bash access/sv-access.sh open {B}", "owner")
for s in LINUX:
    at(s, f"rm /srv/saintvision-node/{s}/worker/trial-node.key")
for s in LINUX:
    at(s, f"echo x > /srv/saintvision-node/{s}/worker/first-fixed-finalized.json")
    check(f"{s} 마감 뒤 치움", "archived" in ssh(s, "sv-finish " + B))
check("묶음 파일은 마감 증명을 위해 남음", at("node1", f"test -s /etc/saintvision/renewal-bundle/{B}/batch.json && echo yes").strip() == "yes")
check("끝난 갱신은 다시 놓지 못함", "already finished" in place("node1", first=False))

# regular renewals, five and then four nodes
for name, count in (("five", 5), ("four", 4)):
    turn(name)
    b = case[name]["batch"]
    code, out = pc5("round", b, answers=[(r"PLACE 를 적으세요: ", "PLACE")])
    check(f"정기 갱신 {count}대", code == 0 and "OPEN node1 node2 node3 node4" in out and f"ROUND READY {count}" in out and ("빠진 자리 node5" in out) == (count == 4), out)
    check("제어 서버에 갱신 묶음의 위치가 놓임", at("node3", "cat /etc/saintvision/node-transition-approval/renewal-package") == "/opt/saintvision/normal\n")
    w = json.loads(at("node1", f"cat /etc/saintvision/renewal-relay/{b}/finalize/node1/worker/plan.json"))
    i = json.loads(at("node3", f"cat /etc/saintvision/renewal-relay/{b}/install/node1/issue/plan.json"))
    check("제품이 읽는 항목이 모두 있음", {"node", "worker-root", "worker", "bundle", "renewal-batch", "commit-receipt"} == set(w) and
          {"node", "tenant", "epoch", "dsn-file", "control-key", "control-cert", "node-cert", "proposal", "ca"} == set(i), (w, i))
    LOGIN, state = "/etc/saintvision/stop-permit/worker.dsn", f"/etc/saintvision/trial-state/{name}"
    want = {"node": ids["nodes"]["node1"], "tenant": ids["tenant"], "epoch": ids["epoch"], "dsn-file": LOGIN, "control-key": state + "/control-key.pem",
            "control-cert": state + "/control-cert.pem", "ca": state + "/ca.pem", "node-cert": f"{state}/bundle/nodes/{ids['nodes']['node1']}/previous-node-cert.pem",
            "proposal": f"{state}/bundle/nodes/{ids['nodes']['node1']}/rotation.json"}
    check("범위를 등록하는 블록이 만드는 계획과 글자까지 같음", at("node3", f"cat /etc/saintvision/renewal-relay/{b}/install/node1/issue/plan.json") ==
          json.dumps(want, sort_keys=True, separators=(",", ":")), i)
    who = [s for s in client.SLOTS if count == 5 or s != "node5"]
    for action in ("install", "finalize"):
        code, out = pc5("scope", action, b)
        check(f"{action}: 등록 전에는 놓지 않음", code and "not registered yet" in out, out)
        for s in who:       # what the registering block leaves on the controller
            text = json.dumps(dict(attempt=str(uuid4()), batch=b, publication=action), sort_keys=True)
            at("node3", f"umask 077; printf '%s' '{text}' > /etc/saintvision/renewal-relay/{b}/{action}/{s}/issue/scope.json")
        code, out = pc5("scope", action, b)
        sums = {s: at("node3", f"sha256sum /etc/saintvision/renewal-relay/{b}/{action}/{s}/issue/scope.json")[:64] for s in who}
        check(f"{action}: 허가 범위를 모두 놓음", code == 0 and f"SCOPES PLACED {action} {count}" in out and all(f"SCOPE {s} {v}" in out for s, v in sums.items())
              and all(at(s, f"sha256sum /etc/saintvision/renewal-relay/{b}/{action}/{s}/worker/scope.json")[:64] == sums[s] for s in LINUX)
              and (count == 4 or client.digest((TRUST / "renewal-node5" / b / action / "scope.json").read_bytes()) == sums["node5"]), out)
        check(f"{action}: 되풀이해도 같음", pc5("scope", action, b)[0] == 0)
        other = b64encode(json.dumps(dict(attempt=str(uuid4()), batch=b, publication=action), sort_keys=True).encode()).decode()
        check(f"{action}: 다른 범위로 덮어쓰지 않음", "different file" in raw("node1", "scope", action, b, data=dict(scope=other)))
        check(f"{action}: 다른 단계의 범위는 거절", "wrong renewal scope" in raw("node2", "scope", "install" if action == "finalize" else "finalize", b, data=dict(scope=other)))
        permit = "fleet-check" if action == "install" else "commit-receipt"
        for s in LINUX:
            at(s, f"umask 077; echo {{}} > /etc/saintvision/renewal-relay/{b}/{action}/{s}/worker/{permit}.json")
        done = run(PY, "-B", "/opt/pc5/tools/renewal_relay.py", action, b)
        check(f"{action}: 제품의 중계가 관문을 지나 모두 verified", done.returncode == 0 and done.stdout.count(" verified\n") == count, done.stdout + done.stderr)
        done = run(PY, "-B", "/opt/pc5/tools/renewal_relay.py", action, b)
        check(f"{action}: 다시 하면 이미 끝난 것을 확인만 함", done.returncode == 0 and done.stdout.count("already verified") == count, done.stdout + done.stderr)
    for s in LINUX:
        check(f"{s} 마감 뒤 치움", "archived" in ssh(s, "sv-finish " + b))

# One member leaves while the regular renewal of five is being installed
turn("left")
b, out_node, home = case["left"]["batch"], node["node2"], "/etc/saintvision/trial-state/left"
place_ = [(r"PLACE 를 적으세요: ", "PLACE")]
code, out = pc5("round", b, answers=place_)
check("이탈 전: 다섯 대", code == 0 and "ROUND READY 5" in out and "이탈" not in out, out)
at("node3", f"sed -i 's/{{\"nodeId\": \"{out_node}\"}}/{{\"nodeId\": \"{out_node}\", \"credentialRevoked\": true}}/' {home}/private-state.json")
code, out = pc5("round", b, answers=place_)
check("회수했는데 이탈 기록이 없으면 다섯 대로도 네 대로도 가지 않음", code and "NB-45b" in out and "READY" not in out, out)
check("그 노드의 정지 허가도 거절", "ENTRY" not in ssh("node3", f"sudo -n /opt/saintvision/renewal-endpoint issue node2 {b} install {out_node}"))
at("node3", f"umask 077; mkdir {home}/departure; printf '{{}}' > {home}/departure/approval.json; install -d -m 700 /etc/saintvision/renewal-departure; "
            f"{PY} -B /opt/saintvision/stub/trial_window.py note {b} {out_node} {home}/departure")
code, out = pc5("round", b, answers=place_)
check("본체의 창이 없으면 무엇을 할지 말하고 멈춤", code and "open the departure window on PC3 first (NB-46w)" in out and "READY" not in out, out)
must("window", "docker", "exec", "-d", "node3", PY, "-B", "/opt/saintvision/stub/trial_window.py", "serve", b)
code, out = pc5("round", b, answers=place_)
check("창이 있으면 남은 네 대로 검사까지 됨", code == 0 and "이탈한 자리 node2 / 이어 갈 자리 node1 node3 node4 node5" in out and "OPEN node1 node3 node4 마감" in out and "ROUND READY 4" in out, out)
at("node3", f"printf '%s' '{json.dumps(dict(action='install', active=sorted(set(node.values()) - {out_node}), batch=b, closed=[out_node]), sort_keys=True, separators=(',', ':'))}' > /etc/saintvision/trial-roster/install; "
            f"printf '%s' '{json.dumps(dict(action='finalize', active=sorted(set(node.values()) - {out_node}), batch=b, closed=[out_node]), sort_keys=True, separators=(',', ':'))}' > /etc/saintvision/trial-roster/finalize")
rest = [s for s in client.SLOTS if s != "node2"]
for action in ("install", "finalize"):
    for s in rest:
        text = json.dumps(dict(attempt=str(uuid4()), batch=b, publication=action), sort_keys=True)
        at("node3", f"umask 077; printf '%s' '{text}' > /etc/saintvision/renewal-relay/{b}/{action}/{s}/issue/scope.json")
    code, out = pc5("scope", action, b)
    check(f"이탈 뒤 {action}: 남은 네 대의 범위만 놓음", code == 0 and f"SCOPES PLACED {action} 4" in out and "node2" not in out, out)
    for s in rest[:-1]:
        at(s, f"umask 077; echo {{}} > /etc/saintvision/renewal-relay/{b}/{action}/{s}/worker/{'fleet-check' if action == 'install' else 'commit-receipt'}.json")
    done = run(PY, "-B", "/opt/pc5/tools/renewal_relay.py", action, b)
    check(f"이탈 뒤 {action}: 네 대가 관문을 지나 verified", done.returncode == 0 and done.stdout.count(" verified\n") == 4 and "node2" not in done.stdout, done.stdout + done.stderr)
    said = run(*client.relay.ssh(hosts["node3"])[:-3], f"sudo -n /opt/saintvision/renewal-endpoint begin node2 {b} {action} {out_node}", stdin=subprocess.DEVNULL)
    check(f"이탈 뒤 {action}: 빠진 노드의 시작은 거절", said.returncode == 64 and "node left during this renewal" in said.stderr, said.stdout + said.stderr)
at("node3", f"cp /etc/saintvision/trial-roster/finalize /root/keep; printf '%s' '{json.dumps(dict(action='finalize', active=sorted(node.values()), batch=b, closed=[]), sort_keys=True, separators=(',', ':'))}' > /etc/saintvision/trial-roster/finalize")
n1 = f"sudo -n /opt/saintvision/renewal-endpoint begin node1 {b} finalize {node['node1']}"
check("명단이 다섯 대로 돌아가 있어도 그 노드만 막고 나머지는 이어 감", ssh("node3", n1).strip() == "verified")
at("node3", f"printf '%s' '{json.dumps(dict(action='finalize', active=sorted(set(node.values()) - {out_node, node['node4']}), batch=b, closed=sorted([out_node, node['node4']])), sort_keys=True, separators=(',', ':'))}' > /etc/saintvision/trial-roster/finalize")
check("두 대가 빠진 명단은 거절", ssh("node3", n1).strip() != "verified")
at("node3", "cp /root/keep /etc/saintvision/trial-roster/finalize")
for s in rest[:-1]:
    check(f"이탈한 갱신: {s} 치움", "archived" in ssh(s, "sv-finish " + b))

for words in ("sv-round", "sv-round place", "sv-round place x", "sv-round facts x", f"sv-round place {B};id", "sv-round scope install", f"sv-round scope other {B}", f"sv-round scopes install {B}", "sv-round open " + B, "sudo -n /usr/local/sbin/sv-round facts", f"sv-round observe source {B} {B}", "sv-round bash"):
    check("관문 거절: " + words[:40], run(*client.relay.ssh(hosts["node1"])[:-3], words, stdin=subprocess.DEVNULL).returncode == 64)
check("node3 명령은 다른 PC에서 거절", run(*client.relay.ssh(hosts["node1"])[:-3], "sv-round export " + B, stdin=subprocess.DEVNULL).returncode == 64)
check("조회 계정은 쓸 수 없음", "ENTRY" not in at("node1", "sudo -u sv-read sudo -n /usr/local/sbin/sv-round facts") and "node" not in at("node1", "sudo -u sv-read sudo -n /usr/local/sbin/sv-round facts 2>/dev/null"))

# The owner's own key, with a passphrase, carries the database copy. The relay cannot.
home = Path.home() / "SvSsh"
home.mkdir(mode=0o700)
must("key", "ssh-keygen", "-q", "-t", "ed25519", "-N", "owner phrase", "-f", str(home / "owner"))
(home / "known_hosts").write_text("".join(hosts[s]["host"] + " " + (keys / (s + ".known")).read_text().split(" ", 1)[1].strip() + "\n" for s in ("node3", "node4")))
for s in ("node3", "node4"):
    must("copy", "docker", "cp", str(home / "owner.pub"), f"{s}:/tmp/owner.pub")
    at(s, "cat /tmp/owner.pub >> /home/owner/.ssh/authorized_keys")
listing = Path("/root/list.json")
listing.write_text(json.dumps([dict(slot=s, host=hosts[s]["host"], user="owner", owner=True) for s in ("node3", "node4")]))
at("node3", "umask 077; mkdir -p ~/backup/b1; cd ~/backup/b1; head -c 90000000 /dev/urandom > snapshot.dump; echo '{\"a\": 1}' > manifest.json", "owner")
pin = at("node3", "sha256sum /home/owner/backup/b1/manifest.json")[:64]
copy = lambda folder="/home/owner/backup/b1", answers=(): drive([PY, "-B", "/opt/pc5/fieldtrial/copy_backup.py", str(listing), folder],
                                                                [*answers, (r"passphrase for key [^\n]*: ?$", "owner phrase", True)], 120, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
code, out = copy()
check("기다리는 복원 창이 없으면 사본을 보내지 않음", code and "one waiting WORK" in out and "COPIED" not in out, out)
at("node4", "umask 077; mkdir -p ~/saintvision-share/pc4-check.AAAAAAAA; cd ~/saintvision-share/pc4-check.AAAAAAAA; date > start.utc; echo tar > verify.tar; echo py > pc4_restore.py; "
            "mkdir -p ~/saintvision-share/pc4-check.BBBBBBBB/copy", "owner")
W = "/home/owner/saintvision-share/pc4-check.BBBBBBBB"


def restore(manifest):
    return lambda: at("node4", f"umask 077; cd {W}; date > start.utc; echo '{{\"manifestSha256\": \"{manifest}\"}}' > restore.pending; ln restore.pending pc4-restore.json; unlink restore.pending", "owner")


code, out = copy(answers=[(r"결과를 기다립니다", lambda: restore(pin)() and None)])
both = [at(s, f"cd {d}; sha256sum manifest.json snapshot.dump; stat -c %a manifest.json snapshot.dump") for s, d in (("node3", "/home/owner/backup/b1"), ("node4", W + "/copy"))]
check("사본과 결과를 한 명령으로 옮김", code == 0 and "COPIED" in out and "RESULT RETURNED" in out and pin in out and both[0] == both[1] and "600\n600" in both[1], out)
check("결과 해시를 제어 서버에서 다시 계산", at("node3", "sha256sum /home/owner/backup/b1.pc4-restore.json")[:64] in out and at("node3", "stat -c %a /home/owner/backup/b1.pc4-restore.json").strip() == "600", out)
check("도구 두 파일은 앞선 작업 폴더에서 가져옴", at("node4", f"cat {W}/verify.tar {W}/pc4_restore.py") == "tar\npy\n")
at("node4", "umask 077; mkdir -p ~/saintvision-share/pc4-check.CCCCCCCC/copy", "owner")
code, out = copy()
check("이미 결과가 있는 백업은 다시 보내지 않음", code and "already has a result" in out, out)
at("node3", "umask 077; cp -r ~/backup/b1 ~/backup/b2; echo more > ~/backup/b2/extra", "owner")
code, out = copy("/home/owner/backup/b2")
check("다른 파일이 섞인 폴더는 거절", code and "not a backup folder" in out, out)
at("node3", "rm ~/backup/b2/extra", "owner")
W = W.replace("BBBBBBBB", "CCCCCCCC")
code, out = copy("/home/owner/backup/b2", answers=[(r"결과를 기다립니다", lambda: restore("0" * 64)() and None)])
check("다른 백업의 결과는 제어 서버에 놓지 않음", code and "이 백업의 결과가 아닙니다" in out and "No such" in at("node3", "ls /home/owner/backup/b2.pc4-restore.json"), out)
left = at("node4", "pgrep -u owner -af 'python3 -I' ; true") + at("node3", "pgrep -u owner -af 'python3 -I' ; true")
check("끝나면 남는 프로그램이 없음", not left.strip(), left)
starts = [(name, line) for name in ("access/sv-round",) for line in Path(name).read_text().splitlines()
          if re.search(r"\[sys\.executable, ?", line) and "pc5_manager.py" not in line]
check("갱신 묶음의 프로그램은 모두 -B로 시작", len(starts) == 4 and all(re.search(r'\[sys\.executable, ?"-B",', line) for _, line in starts), str(starts))
left = "".join(at(s, "find /opt/saintvision -path /opt/saintvision/venv -prune -o -name __pycache__ -print") for s in LINUX)
check("코드 폴더에 남은 __pycache__가 없음", not left.strip(), left)
check.done("round")
