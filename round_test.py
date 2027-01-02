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
    code, out = pc5("boot", slot, answers=[(r"요청을 놓음 [0-9a-f]{64}", admit), (r"서명할 폴더", "\x03")], timeout=timeout)
    assert code == 1 and "KeyboardInterrupt" in out and "서명할 폴더" in out, out
    print("BOOT TRANSPORT EXITED", slot, flush=True)
    signed()
    code, out = pc5("boot", slot, timeout=timeout)
    made["carried"] = time.monotonic() - made.get("at", began)
    return code, out, made


old, new = line(wanted("node1", container="9" * 64)), line(wanted("node1"))
check("이 노드의 요청만 간직함", "BOOT_KEPT request node1 " + client.digest(old) in keep("node1", "request", "node1", old) and "refused" in keep("node1", "request", "node1", line(wanted("node2")))
      and "refused" in keep("node2", "request", "node1", new) and "refused" in keep("node1", "request", "node1", new.rstrip(b"\n")))
time.sleep(1.1)
check("다시 만든 요청은 나란히 놓임", "BOOT_KEPT" in keep("node1", "request", "node1", new) and len(at("node1", "ls /etc/saintvision/boot-relay/node1").split()) == 2)
for s in LINUX:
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
# S14, first renewal
code, out = pc5("observe")
nonce = re.search(r"nonce\s+([0-9a-f]{64})", out)
check("다섯 대 관측을 제어 서버에 놓음", code == 0 and "OBSERVED 5" in out and nonce and len(at("node3", f"ls /etc/saintvision/renewal-proofs/{nonce[1]}").split()) == 5, out)
turn("first")
code, out = pc5("round", B, answers=[(r"PLACE 를 적으세요: ", "PLACE")])
assert code == 0 and "ROUND READY 5" in out, out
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


def commits():
    at("node3", S + "commits " + B)


def stopped(code, out, marker):
    assert code == 1 and "KeyboardInterrupt" in out and marker in out, out
    print("FIRST TRANSPORT EXITED", marker, flush=True)


code, out = pc5("first", B, answers=[(r"닫지 마세요", receipts), (r"\[node5\] 설치 영수증을 놓음", commits),
                                     (r"\[node5\] 서버의 커밋을 놓음", "\x03")])
stopped(code, out, "[node5] 서버의 커밋을 놓음")
assert out.count("설치 영수증을 놓음") == out.count("서버의 커밋을 놓음") == 5, out
saved = {}


def finish():
    if slot == "node5":
        (results / "attest-finalized.json").write_text(json.dumps(dict(nodeId=node["node5"])))
        (results / "finalize.json").write_text("{}")
    else:
        assert "DONE done" in at(slot, S + f"done {slot} {B} {node[slot]}")


for slot in client.SLOTS:
    # No transporter during the simulated owner action. This is not a K1 verdict.
    start = time.monotonic()
    at("node4", S + f"permit {node[slot]} {B} 290")
    answers = [(rf"\[{slot}\] 첫 마감 허가를 놓음", finish)]
    if slot != "node5":
        answers.append((rf"\[{slot}\] 마감 증명을 놓음", "\x03"))
    code, out = pc5("first", B, answers=answers)
    elapsed = time.monotonic() - start
    print("PERMIT TO PROOF", slot, round(elapsed, 2), flush=True)
    assert elapsed < 290 and "이미 놓인 설치 영수증 node1 node2 node3 node4 node5" in out, out
    assert out.count("첫 마감 허가를 놓음") == out.count("마감 증명을 놓음") == 1, out
    if saved:
        assert "이미 놓인 마감 증명 " + " ".join(saved) in out, out
    if slot != "node5":
        stopped(code, out, f"[{slot}] 마감 증명을 놓음")
        assert "archived" in ssh(slot, "sv-finish " + B)
    else:
        assert code == 0 and "FIRST FILES DONE." in out, out
    saved[slot] = at("node3", f"sha256sum {FILES}/proofs/{slot}.json")
    check("proof retained " + slot, all(at("node3", f"sha256sum {FILES}/proofs/{k}.json") == v for k, v in saved.items()))
check.done("K1 SPLIT")
