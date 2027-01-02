"""PC1 after its preparation day: NB-134, 194, 250 and 252a place the real tools, NB-254 lists them, and the second reading compares them.
The runner is PC1. Blocks are pasted unchanged into a root terminal; then one thing at a time is made wrong and put back."""
import hashlib, os, re, shutil, subprocess as sp, sys, time, traceback
from pathlib import Path
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
import terminal
say = lambda *a: print(*a, flush=True); sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
HERE, R, KEEP = Path(__file__).resolve().parent, Path("/opt/saintvision"), Path("/root/saintvision-pc1-tools.list")
SHA, TREE, BRANCH = os.environ["PRODUCT"], os.environ["PRODUCT_TREE"], os.environ["GITHUB_REF_NAME"]; FAILED = []
def cmd(*a, **k): return sp.run(list(map(str, a)), check=True, capture_output=True, text=True, **k).stdout.strip()
def paste(name, good, mark, values=(), put=(), limit=600, before=None):
    b = dict(put); raw = terminal.BLOCKS[name]["text"]
    for k, v in b.items(): assert raw.count(k) == 1, (name, k); raw = raw.replace(k, v)
    old = terminal.BLOCKS[name]["text"]; terminal.BLOCKS[name]["text"] = raw
    try: text = terminal.block(name, values)
    finally: terminal.BLOCKS[name]["text"] = old
    assert "{{C19" not in text
    with terminal.Terminal(cwd="/root") as t:
        t.paste(terminal.BLOCKS["NB-T0"]["text"])
        if before: t.paste(before)
        code, out, _ = t.paste(text, limit=limit)
    assert code == good and mark in out, (name, "code", code, "wanted", good, mark, re.sub(r"[0-9a-f]{40,}", "#", out)[-900:]); return out
W = {"wheels": "/srv/wheels", "tar": "/root/renewal.tar"}
def place():
    Path("/opt/saintvision").mkdir(mode=0o755)
    paste("NB-134", 0, "승인 커밋 확인: " + SHA, {"아직 없는 새 폴더의 절대 경로": R / "repo"}, {"SHA='{{C19_COMMIT}}'; TREE='{{C19_TREE}}'": f"SHA='{SHA}'; TREE='{TREE}'", "+refs/heads/{{C19_RELEASE_BRANCH}}:refs/remotes/origin/{{C19_RELEASE_BRANCH}}": f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}"})
    say("OK NB-134")
    src, w = Path("/srv/wheel-source"), Path(W["wheels"]); src.mkdir(); w.mkdir()
    for f in ("requirements-backend.txt", "requirements-test.txt", "requirements-core.txt"): shutil.copy(R / "repo" / f, src / f)
    cmd("bash", "-euc", "/usr/bin/python3 -m venv /var/maker; cd /srv/wheel-source; /var/maker/bin/python -Im pip -q download --only-binary=:all: -d /srv/wheels -r requirements-backend.txt 'setuptools>=77' wheel; cd /srv/wheels; export LC_ALL=C; sha256sum -- *.whl >SHA256SUMS; chmod 644 *")
    W["list"] = sha(w / "SHA256SUMS")
    paste("NB-194", 0, "SITE_TOOLS_READY", {"PC1, PC2, PC3, PC4 중 설치 대장의 자리": "PC1"}, {"SHA=''; TREE=''; WHEELS=''; LIST_SHA=''": f"SHA='{SHA}'; TREE='{TREE}'; WHEELS='{w}'; LIST_SHA='{W['list']}'"}); say("OK NB-194")
    cmd("python3", R / "repo/tools/package_normal_renewal.py", "--repository", os.environ["BASELINE"], "--output", W["tar"], env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*")); W["pin"] = sha(W["tar"])
    paste("NB-250", 0, "RENEWAL_PACKAGE_READY " + W["pin"], {"옮겨 온 정기 갱신 묶음 tar의 절대 경로": W["tar"]}, {"{{C19_RENEWAL_BUNDLE_SHA256}}": W["pin"]}); say("OK NB-250")
    (R / "repo/fieldtrial").mkdir(mode=0o755)
    for p in (HERE / "fieldtrial").iterdir(): shutil.copyfile(p, R / "repo/fieldtrial" / p.name); os.chmod(R / "repo/fieldtrial" / p.name, 0o600)
    paste("NB-252a", 0, "FIELD_TOOLS_HIDDEN PC1", {"PC1, PC2, PC3, PC4 중 이 PC": "PC1", "최종 승인 SHA 40자": SHA}); say("OK NB-252a")
A = ("make 또는 준비일 기록에 적힌 TOOLS_SHA256 64자", "make: NB-194에 쓴 wheel 폴더의 절대 경로. 재점검: none", "make: NB-194에 쓴 LIST_SHA. 재점검: none", "make: NB-250에 쓴 묶음 tar의 절대 경로. 재점검: none")
def placed(step, good, mark, before=None, **other):
    v = dict(zip(A, (step, W["wheels"], W["list"], W["tar"]) if step == "make" else (step, "none", "none", "none"))); pins = {"SHA='{{C19_COMMIT}}'; PIN='{{C19_RENEWAL_BUNDLE_SHA256}}'": f"SHA='{other.get('sha', SHA)}'; PIN='{W['pin']}'"}
    return paste("NB-254", good, mark, v, pins, before=before)
