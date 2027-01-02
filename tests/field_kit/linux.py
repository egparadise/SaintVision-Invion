"""One PC of the site on a disposable machine: the real files of its folder, the blocks as written, in the order of the preparation day, up to the check before CUT."""
import json, os, pwd, re, shutil, subprocess as sp, sys
from pathlib import Path
import terminal
from terminal import Terminal, block, BLOCKS
from assemble import HERE, assemble, pool, digest, sha
assert os.environ["TRIAL"] == "disposable" and os.geteuid() == 0; os.chdir("/")
N = sys.argv[1]; PC = "PC" + N; SHA, TREE, BRANCH = os.environ["PRODUCT"], os.environ["PRODUCT_TREE"], "trial/next-final-19"; WHO = pwd.getpwnam("owner1"); HOME = Path(WHO.pw_dir); V = Path("/opt/saintvision")
say = lambda *a: print(*a, flush=True); run = lambda *a, **k: sp.run(list(map(str, a)), check=True, **k)
LIST = {l.split("  ")[1]: l.split("  ")[0] for l in (HERE / f"lists/{PC}.sha256").read_text("utf-8").splitlines()}
def fill(name, values=(), put=()):
    old = BLOCKS[name]["text"]; raw = old
    for k, v in dict(put).items(): assert raw.count(k) == 1, (name, k); raw = raw.replace(k, v)
    BLOCKS[name]["text"] = raw
    try: text = block(name, values)
    finally: BLOCKS[name]["text"] = old
    assert "{{C19" not in text, name; return text
def go(name, good, *marks, values=(), put=(), user=None, cwd="/root", helper=True, limit=900, answers=()):
    with Terminal(cwd=cwd, user=user) as t:
        if helper: t.helper("NB-T0")
        code, out, _ = t.paste(fill(name, values, put), limit=limit, say=answers)
    hide = re.sub(r"[0-9a-f]{40,}", lambda m: m[0][:8] + "#", out)
    if code != good or not all(m in out for m in marks): say("FAIL", name, "code", code, "wanted", good, marks, "\n" + hide[-2500:]); raise SystemExit(1)
    say("OK", name, BLOCKS[name]["sha256"][:8], "code", code, *marks); return out
def own(top): run("chown", "-R", "owner1:owner1", top); run("chmod", "-R", "go-rwx", top)
def place(step): go("NB-313", 0, f"TOOLS_PLACED {PC} {step}", values={"PC1, PC2, PC3, PC4 중 이 PC": PC, "first, rest, cut 중 이번 차례": step, "옮겨 온 도구 묶음 폴더의 절대 경로. cut이면 -": FROM / "kit"})
def cut(good, *marks): return go("NB-313", good, *marks, values={"PC1, PC2, PC3, PC4 중 이 PC": PC, "first, rest, cut 중 이번 차례": "cut", "옮겨 온 도구 묶음 폴더의 절대 경로. cut이면 -": "-"})
have = pool("/srv/in", HERE / "kit", HERE / "small"); made = Path("/srv/made") / PC; pin = assemble(N, have, made)
if N == "3":
    real = BLOCKS["NB-313"]["text"]; old = LIST["kit/sv-tools.list"]; assert real.count(old) == 1; BLOCKS["NB-313"]["text"] = real.replace(old, pin); say("SWAPPED NB-313 only the pinned hash of the list, for the old backup that stays at the site")
if N == "1":   # the way of NB-374 and 375: the real sender and its receiver over SSH inside this machine
    import shlex, pc1_delivery as d
    assert digest(HERE / "pc1_delivery.py") == os.environ["DELIVERY"]; (made / "images").chmod(0o700); run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "/root/trial"); dot = HOME / ".ssh"; dot.mkdir(mode=0o700); (dot / "authorized_keys").write_bytes(b'from="127.0.0.1",no-agent-forwarding,no-port-forwarding,no-X11-forwarding ' + Path("/root/trial.pub").read_bytes()); own(dot)
    Path("/root/host").write_bytes(b"127.0.0.1 " + Path("/etc/ssh/ssh_host_ed25519_key.pub").read_bytes()); work = Path("/srv/work"); work.mkdir()
    rows = d.prepare([made / "kit", made / "wheels", made / "renewal/normal.tar", made / "images", made / "sv-access", made / "guide"], dict(d.PINS, kit=pin, guide=digest(made / "guide/SHA256SUMS"), wheels=LIST["wheels/SHA256SUMS"], approval=LIST["images/approval.json"], renewal=LIST["renewal/normal.tar"]), work)
    assert {r[0] for r in rows} == set(LIST), sorted({r[0] for r in rows} ^ set(LIST))[:9]; say("OK the sender takes exactly the", len(rows), "files of this PC's list")
    cmd = ["ssh", "-T", "-F", "none", "-i", "/root/trial", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oUserKnownHostsFile=/root/host", "-oIdentitiesOnly=yes", "owner1@127.0.0.1", "/usr/bin/python3 -ISB -c " + shlex.quote(d.RECEIVER)]
    d.send(cmd, work, rows, 100, lambda q: "SEND"); (dot / "authorized_keys").unlink(); listing = sha((json.dumps(rows, separators=(",", ":")) + "\n").encode()); FROM = HOME / ("sv-in-" + listing)
    go("NB-375-1", 0, "PC1_INPUTS_OK", str(len(rows)), user="owner1", cwd=HOME, helper=False, answers=(("PC5 LIST_SHA: ", listing + "\r"),))
    run("sh", "-c", f"cd {FROM}/guide && sha256sum -c --quiet --strict SHA256SUMS && echo GUIDE_OK", user="owner1")
else:
    FROM = HOME / "field"; shutil.copytree(made, FROM); own(FROM)
run("sh", "-c", f"cd {FROM}/sv-access && sha256sum -c --quiet --strict SHA256SUMS", user="owner1"); assert digest(FROM / "sv-access/SHA256SUMS") == LIST["sv-access/SHA256SUMS"]; say("OK sv-access", LIST["sv-access/SHA256SUMS"][:8])
wheels = lambda: go("NB-311", 0, "SITE_FOLDERS_READY", values={"평소 계정이 옮겨 온 휠 폴더의 절대 경로": FROM / "wheels", "승인 기록에 적힌 이 PC의 SHA256SUMS 해시 64자": LIST["wheels/SHA256SUMS"]})
if N == "3":
    wheels(); place("first"); Path("/root/db-client").mkdir(mode=0o700); deb = next((FROM / "database-client").iterdir()); run("install", "-m", "600", deb, "/root/db-client/"); T = next(l.split(" ")[5] for l in (FROM / "kit/sv-tools.list").read_text().splitlines() if l.split(" ")[4] == "check_field_additions.py")
    v = {"검토한 check_field_additions.py 절대 경로": T, "검토한 패키지의 절대 경로": "/root/db-client/" + deb.name, "서명 목록과 대조한 64자리 값": LIST["database-client/" + deb.name]}
    out = go("NB-238b-1", 0, "CHECK_ADDITIONS pc3pg", values=dict(v, **{"preview 또는 외부 승인값": "preview"})); go("NB-238b-1", 0, "ADDITIONS_INSTALLED pc3pg", values=dict(v, **{"preview 또는 외부 승인값": re.search(r"CHECK_ADDITIONS pc3pg ([0-9a-f]{64})", out)[1]}))
else: place("first"); wheels()
go("NB-134", 0, "승인 커밋 확인: " + SHA, values={"아직 없는 새 폴더의 절대 경로": V / "repo"}, put={"SHA='{{C19_COMMIT}}'; TREE='{{C19_TREE}}'": f"SHA='{SHA}'; TREE='{TREE}'", "+refs/heads/{{C19_RELEASE_BRANCH}}:refs/remotes/origin/{{C19_RELEASE_BRANCH}}": f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}"})
go("NB-194", 0, "SITE_TOOLS_READY", values={"PC1, PC2, PC3, PC4 중 설치 대장의 자리": PC}, put={"SHA=''; TREE=''; WHEELS=''; LIST_SHA=''": f"SHA='{SHA}'; TREE='{TREE}'; WHEELS='/root/sv-wheels'; LIST_SHA='{LIST['wheels/SHA256SUMS']}'"})
place("rest"); tar = LIST["renewal/normal.tar"]
go("NB-250", 0, "RENEWAL_PACKAGE_READY " + tar, values={"옮겨 온 정기 갱신 묶음 tar의 절대 경로": FROM / "renewal/normal.tar"}, put={"{{C19_RENEWAL_BUNDLE_SHA256}}": tar})
I = Path("/root/sv-images")
if N == "1": go("NB-375-2", 0, "PC1_IMAGES_READY", values={"별도 승인된 PC1 approval.json SHA-256": LIST["images/approval.json"]}, put={"'<PC1_INPUTS_OK 절대 경로>/images'": f"'{FROM}/images'"})
else:   # no block puts these here; it is done by hand
    if N == "3":
        rec = json.loads((FROM / "verdict/images.json").read_text("utf-8")); six = lambda r: {x: r[x] for x in ("revision", "tag", "platform", "archive", "imageId", "manifest")}; server = json.loads((FROM / "verdict/approved-backend/evidence.json").read_text("utf-8"))
        (FROM / "images/approval.json").write_text(json.dumps(dict(revision=SHA, tree=TREE, node=six(rec["reviewed-node-linux-amd64"]), backend=six(server), project="sv-field-trial"))); say("MADE approval.json with a synthetic project name")
    for p in (FROM / "images").iterdir(): run("install", "-m", "600", p, I / p.name)
approval = digest(I / "approval.json"); assert N == "3" or approval == LIST["images/approval.json"]
out = go("NB-255", 0, f"IMAGES_READY {PC} {SHA} {approval}", values={"PC1, PC2, PC3, PC4 중 하나": PC, "제품 승인 커밋 40자": SHA, "제품 승인 트리 40자": TREE, "별도 승인한 이 PC의 approval.json SHA-256": approval}, limit=1500)
say("  images", len(re.findall("^APPROVED_IMAGE", out, re.M)), "official", len(re.findall("^OFFICIAL_IMAGE", out, re.M)))
if N in "23": go("NB-INSTALL-1", 0, "issuance_transfer.py: OK", cwd=FROM / "custody", helper=False); go("NB-INSTALL-2", 0, "TRANSFER_ENTRY_READY node" + N, values={"PC2는 node2, PC3은 node3": "node" + N}, helper=False)
go("NB-252a", 0, f"FIELD_TOOLS_HIDDEN {PC}", values={"PC1, PC2, PC3, PC4 중 이 PC": PC, "최종 승인 SHA 40자": SHA})
if N == "1":
    a = ("make 또는 준비일 기록에 적힌 TOOLS_SHA256 64자", "make: NB-194에 쓴 wheel 폴더의 절대 경로. 재점검: none", "make: NB-194에 쓴 LIST_SHA. 재점검: none", "make: NB-250에 쓴 묶음 tar의 절대 경로. 재점검: none")
    go("NB-254", 0, "TOOLS_SHA256", values=dict(zip(a, ("make", "/root/sv-wheels", LIST["wheels/SHA256SUMS"], FROM / "renewal/normal.tar"))), put={"SHA='{{C19_COMMIT}}'; PIN='{{C19_RENEWAL_BUNDLE_SHA256}}'": f"SHA='{SHA}'; PIN='{tar}'"})
count = {"1": 22, "2": 32, "3": 79, "4": 27}[N]; cut(0, f"TOOLS_ALL_HERE {PC} cut {count}")
gone = Path("/root/sv-tools/ac12/SHA256SUMS"); keep = gone.rename("/root/kept"); cut(1, "없음: " + str(gone)); keep.rename(gone); cut(0, f"TOOLS_ALL_HERE {PC} cut {count}")
say("FIELD_FOLDER_PASSED", PC, "list", pin)
