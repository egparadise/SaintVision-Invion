"""NB-351a against copies the real owner_vault.pack sealed (make_boxes.py). No usable key, no password, no product database."""
import hashlib, json, os, shutil, subprocess, sys, uuid
from pathlib import Path
from term import Term, expect
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
os.umask(0o077); E = Path("/etc/saintvision"); T = E / "node-transition-approval"; I = T / "issuance"; tenant = str(uuid.uuid4())
subprocess.run(["useradd", "-m", "plain"], check=True); E.mkdir(mode=0o755); I.mkdir(parents=True); (E / "sv-approval").mkdir(); tools = Path("/opt/saintvision"); tools.mkdir(mode=0o755)
def box(name): raw = (Path(__file__).parent / (name + ".json")).read_bytes(); return hashlib.sha256(raw).hexdigest(), raw
pc2, raw2 = box("box-pc2-a"); pc5, raw5 = box("box-pc5-a"); other, rawx = box("box-pc2-b"); t = Term({})
def run(slot, want="none", owner="none", term=t): (E / "sv-approval/slot").write_text(slot + "\n"); return term.run("NB-351a.bash", WANT=want, OWNER=owner)
expect("PC3 nothing yet", run("node3"), 0, "^ORIGIN_NOT_YET. NB-271a", "^COMMAND_NOT_YET gate", "^S8_ONCE_READ node3")
home = I / "recovery" / tenant; home.mkdir(parents=True); expect("PC3 folders only", run("node3"), 0, "^ORIGIN_NOT_YET$")
origin = json.dumps(dict(tenant=tenant, epoch=str(uuid.uuid4()), pc2=pc2, pc5=pc5)).encode(); (home / "origin.json").write_bytes(origin)
for n in ("layout-endpoint", "layout-gate"): (tools / n).write_text("x"); (tools / n).chmod(0o755)
(T / "layout-state").write_text("/etc/saintvision/founding-server\n")
expect("PC3 done", run("node3"), 0, "^ORIGIN_DONE " + hashlib.sha256(origin).hexdigest(), "pc2 " + pc2, "pc5 " + pc5, "^COMMAND_THERE endpoint", "^COMMAND_NOT_YET close", "^STATE_FOLDER_FIXED")
expect("PC3 pasted line by line", run("node3", term=Term({}, False)), 0, "^ORIGIN_DONE")
(T / "layout-state").write_text("/etc/elsewhere\n"); expect("PC3 another state folder", run("node3"), 1, "^중단: 고정된 창설 상태 폴더"); (T / "layout-state").unlink()
(home / "key-change.stop").write_text("x"); expect("PC3 recovery stopped", run("node3"), 1, "^중단: origin.json 말고"); (home / "key-change.stop").unlink()
expect("PC3 takes no hash", run("node3", pc2), 1, "^중단: 이 PC의 자리")
expect("PC2 not yet", run("node2"), 0, "^SEALED_NOT_YET pc2"); expect("PC2 lost", run("node2", pc2), 1, "^중단: 적은 해시의 보관본이")
S = I / "sealed"; S.mkdir(); (S / (pc2 + ".box")).write_bytes(raw2)
expect("PC2 one copy, no record", run("node2"), 0, f"^SEALED_UNKNOWN pc2 {pc2}$", "어느 것이 맞는지"); expect("PC2 one copy, paper", run("node2", "paper:" + pc2), 0, f"^SEALED_DONE pc2 {pc2}$")
(S / (other + ".box")).write_bytes(rawx); r = run("node2", "paper:" + pc2); expect("PC2 two copies, paper does not choose", r, 0, f"^SEALED_UNKNOWN pc2 {pc2}$", f"^SEALED_UNKNOWN pc2 {other}$"); assert "_DONE" not in r[1]
expect("PC2 two copies, no record", run("node2"), 0, f"^SEALED_UNKNOWN pc2 {pc2}$", f"^SEALED_UNKNOWN pc2 {other}$")
expect("PC2 done", run("node2", pc2), 0, f"^SEALED_DONE pc2 {pc2}$", f"^SEALED_EXTRA pc2 {other}$")
bad = json.dumps(dict(format="sv-recovery-1", role="pc2", tenant=tenant, blob="AAAA")).encode(); odd = S / (hashlib.sha256(bad).hexdigest() + ".box"); odd.write_bytes(bad); expect("PC2 only looks like a copy", run("node2", pc2), 1, "^중단: 봉인 도구가 만든 모양이"); odd.unlink()
(S / (pc2 + ".box")).write_bytes(raw2 + b" "); expect("PC2 changed copy", run("node2", pc2), 1, "^중단: 이름과 내용의 해시가")
shutil.rmtree(S)
K = Path("/home/plain/sv-recovery"); K.mkdir()
def give(name, raw):
    (K / name).write_bytes(raw)
    for p in (K, K / name): shutil.chown(p, "plain", "plain"); p.chmod(0o700 if p == K else 0o600)  # this machine's home gives wider modes
give(f"pc2-{pc2}.box", raw2); K.chmod(0o775); expect("PC4 folder others can write", run("node4", pc2, "plain"), 1, "^중단: 소유자나 권한"); K.chmod(0o700); expect("PC4 done", run("node4", pc2, "plain"), 0, "^STORED_DONE pc2 " + pc2); expect("PC1 not yet", run("node1", "none", "plain"), 0, "^STORED_NOT_YET pc5")
give(f"pc5-{pc5}.box", raw5); expect("PC1 done", run("node1", pc5, "plain"), 0, "^STORED_DONE pc5 " + pc5)
(K / f"pc5-{pc5}.box").unlink(); give(f"pc5-{pc2}.box", raw2); expect("PC1 wrong kind", run("node1", "none", "plain"), 1, "^중단: 다른 키의 보관본")
shutil.chown(K / f"pc5-{pc2}.box", "root", "root"); expect("PC1 wrong owner", run("node1", "none", "plain"), 1, "^중단: 소유자나 권한")
expect("PC1 needs the account", run("node1"), 1, "^중단: 이 PC의 자리"); print("ONCE_TRIAL_DONE")
