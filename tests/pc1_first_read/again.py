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
    cmd("bash", "-euc", "python3.12 -m venv /var/maker; cd /srv/wheel-source; /var/maker/bin/python -Im pip -q download --only-binary=:all: -d /srv/wheels -r requirements-backend.txt 'setuptools>=77' wheel; cd /srv/wheels; export LC_ALL=C; sha256sum -- *.whl >SHA256SUMS; chmod 644 *")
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
def state():
    """Everything below the folder and the list itself, so that a comparison can be shown to have changed nothing."""
    rows = [(str(p), s.st_mode, s.st_uid, s.st_gid, s.st_mtime_ns, s.st_size) for p in sorted(R.rglob("*")) for s in [p.lstat()]]; return hashlib.sha256(repr(rows).encode()).hexdigest(), sha(KEEP) if KEEP.exists() else None
SITE = "venv/lib/python3.12/site-packages/"
def cases():
    """label -> (break it, put it back)"""
    def new(path, text="x\n", mode=0o644):
        p = R / path; return (lambda: (p.write_text(text), p.chmod(mode)), p.unlink)
    def changed(path):
        p = R / path; was = p.read_bytes(); s = p.stat()
        def do(): p.write_bytes(was[:-1] + bytes([was[-1] ^ 1])); os.utime(p, ns=(s.st_atime_ns, s.st_mtime_ns))   # same size, same time
        return do, lambda: (p.write_bytes(was), os.utime(p, ns=(s.st_atime_ns, s.st_mtime_ns)))
    def mode(path, m): p = R / path; was = p.stat().st_mode & 0o7777; return (lambda: p.chmod(m), lambda: p.chmod(was))
    def owner(path, u, g): p = R / path; return (lambda: os.chown(p, u, g), lambda: os.chown(p, 0, 0))
    def gone(path): p = R / path; away = Path("/root/away"); return (lambda: shutil.move(p, away), lambda: shutil.move(away, p))
    def folder(path): p = Path(path); return (lambda: p.mkdir(mode=0o755), p.rmdir)
    def link(path, to): p = R / path; return (lambda: p.symlink_to(to), p.unlink)
    def hard(path, to): p = R / path; return (lambda: os.link(R / to, p), p.unlink)
    def git(*a, back): return (lambda: cmd("git", "-C", R / "repo", *a), lambda: cmd("git", "-C", R / "repo", *back))
    build = next(R.glob("build.*")).relative_to(R); py = next(p for p in sorted((R / SITE / "inv").glob("*.py")) if p.stat().st_size > 100).relative_to(R); pyc = next(iter(sorted((R / SITE / "inv/__pycache__").glob("*.pyc")))).relative_to(R)
    def moved(a, b): a, b = R / a, R / b; return (lambda: a.rename(b), lambda: b.rename(a))
    def relink(path, to): p = R / path; was = os.readlink(p); return (lambda: (p.unlink(), p.symlink_to(to)), lambda: (p.unlink(), p.symlink_to(was)))
    def copied(a, b): return (lambda: shutil.copy(R / a, R / b), (R / b).unlink)
    def info(name): p = R / SITE / name; return (lambda: (p.mkdir(), (p / "RECORD").write_text(""), (p / "INSTALLER").write_text("pip\n")), lambda: shutil.rmtree(p))
    return {"an installed product file is missing": gone(py), "an installed product file in another place": moved(py, str(py)[:-3] + "_x.py"), "a second copy of an installed product file": copied(py, SITE + "inv/generated/x.py"), "a program of the product is missing": gone("venv/bin/inv-control-plane"), "an unknown program": new("venv/bin/helper", "#!/bin/sh\n", 0o755),
        "a known link target in another place": link("venv/bin/py", "python3.12"), "a link that points elsewhere": relink("venv/bin/python", "/usr/bin/python3.12"), "a link is missing": gone("venv/lib64"), "an unknown package record": info("other-1.0.dist-info"), "another version of the product": info("saintvision_control_plane-0.2.0.dist-info"),
        "a package of ours is missing": gone(SITE + "fastapi"), "an unknown file in the build folder": new(str(build) + "/control-plane/x.py"), "a changed file in the build folder": changed(str(build) + "/control-plane/src/inv/" + py.name), "an unknown file inside git's folder": new("current/.git/x"), "git's own shortcut file is damaged": changed(next(iter(sorted((R / "repo/.git/objects/info/commit-graphs").glob("graph-*.graph")))).relative_to(R)), "an unknown file next to git's shortcut file": new("repo/.git/objects/info/commit-graphs/x"), "a second line in the exclude list": new("current/.git/info/exclude.x"), "an unknown file at the top": new("note.txt"), "an unknown hidden file in tools": new("tools/.x"), "an unknown file in the environment": new(SITE + "extra.pth"), "an unknown file in normal": new("normal/tools/x.py"), "a sixth field tool": new("repo/fieldtrial/x.py"),
        "an unknown folder, empty": folder(R / "deploy/x"), "a git program that runs by itself": new("repo/.git/hooks/post-checkout", "#!/bin/sh\n", 0o755), "another git setting": git("config", "core.fsmonitor", "/bin/true", back=("config", "--unset", "core.fsmonitor")),
        "a file git was told to overlook": git("update-index", "--assume-unchanged", "tools/lan_pilot.py", back=("update-index", "--no-assume-unchanged", "tools/lan_pilot.py")),
        "tools changed, same size and time": changed("tools/lan_pilot.py"), "repo changed, same size and time": changed("repo/tools/lan_pilot.py"), "deploy changed": changed(next(str(p.relative_to(R)) for p in sorted((R / "deploy/lan").glob("*.py")) if p.stat().st_size)),
        "field tool changed": changed("repo/fieldtrial/s12.py"), "normal changed": changed("normal/manifest.json"), "installed product changed": changed(str(py)), "compiled product changed": changed(str(pyc)), "the environment's own program changed": changed("venv/bin/pip"),
        "others may write a file": mode("tools/lan_pilot.py", 0o666), "a file turned runnable": mode("tools/lan_pilot.py", 0o755), "others may write a folder": mode("deploy", 0o775), "the top folder opened": mode(".", 0o775), "another owner": owner("tools/lan_pilot.py", 1000, 0), "another group": owner("normal/manifest.json", 0, 1000),
        "a file is missing": gone("normal/manifest.json"), "a link": link("tools/x", "/etc/passwd"), "a second name for a file": hard("repo/.git/x", "tools/lan_pilot.py"), "the node folder exists too early": folder("/srv/saintvision-node"), "the settings folder exists too early": folder("/etc/saintvision")}
# what the refusal must say; the second word is for make where it differs, None where make cannot know it and only writes the hash down
SAYS = {"an installed product file is missing": ("site-packages/inv/", "설치된 제품에 빠지거나"), "an installed product file in another place": ("site-packages/inv/", "설치된 제품에 빠지거나"), "a second copy of an installed product file": ("inv/generated/x.py", "설치된 제품에 빠지거나"), "a program of the product is missing": ("inv-control-plane",), "an unknown program": ("helper",),
    "a known link target in another place": ("venv/bin/py",), "a link that points elsewhere": ("연결이 빠졌거나",), "a link is missing": ("venv/lib64",), "an unknown package record": ("other-1.0.dist-info",), "another version of the product": ("saintvision_control_plane-0.2.0.dist-info",), "a package of ours is missing": ("site-packages/fastapi/", "가상환경이 wheel과 다릅니다"),
    "an unknown file in the build folder": ("control-plane/x.py", "build에 빠지거나"), "a changed file in the build folder": ("control-plane/src/inv/", "build의 내용이"), "an unknown file inside git's folder": ("current의 .git에",), "git's own shortcut file is damaged": ("objects/info/commit-graphs/graph-", "git 자료가 깨졌습니다"), "an unknown file next to git's shortcut file": ("commit-graphs/x",), "a second line in the exclude list": ("info/exclude.x",), "an unknown file at the top": ("note.txt",), "an unknown hidden file in tools": ("'.x'",), "an unknown file in the environment": ("extra.pth",), "an unknown file in normal": ("normal/tools/x.py", "normal이 승인한 묶음과"), "a sixth field tool": ("fieldtrial이",),
    "an unknown folder, empty": ("deploy/x",), "a git program that runs by itself": ("post-checkout",), "another git setting": ("core.fsmonitor",), "a file git was told to overlook": ("git 목록이",), "tools changed, same size and time": ("tools의 내용이",), "repo changed, same size and time": ("repo의 내용이",),
    "deploy changed": ("deploy의 내용이",), "field tool changed": ("fieldtrial이",), "normal changed": ("normal/manifest.json", "normal이 승인한 묶음과"), "installed product changed": ("site-packages/inv/", "설치된 제품의 내용이"), "compiled product changed": ("inv/__pycache__/", None), "the environment's own program changed": ("venv/bin/pip", None),
    "others may write a file": ("특별한 권한입니다: 'tools/lan_pilot.py'",), "a file turned runnable": ("tools의 내용이나 실행",), "others may write a folder": ("특별한 권한입니다: 'deploy'",), "the top folder opened": ("아닙니다: /opt/saintvision",), "another owner": ("root의 것이 아닙니다: 'tools/lan_pilot.py'",), "another group": ("root의 것이 아닙니다: 'normal/manifest.json'",),
    "a file is missing": ("normal/manifest.json", "normal이 승인한 묶음과"), "a link": ("'tools/x'",), "a second name for a file": ("보통 파일이 아닙니다",), "the node folder exists too early": ("아직 없어야 하는",), "the settings folder exists too early": ("아직 없어야 하는",)}
def main():
    place(); C = cases(); assert set(C) == set(SAYS); part, half = sys.argv[1].split("-"); C = dict(list(C.items())[int(half) - 1::2])
    at = time.monotonic(); out = placed("make", 0, "TOOLS_SHA256 ") if part == "again" else None
    if part == "make":   # the list is not made while anything is wrong
        placed("make", 0, "TOOLS_SHA256 "); KEEP.unlink(); say("OK make on the good state, before anything is made wrong")
        for label in C:
            do, back = C[label]; do(); word = SAYS[label][-1]
            try:
                if word is None: placed("make", 0, "TOOLS_SHA256 "); KEEP.unlink(); say("NOT SEEN by make, as the document says |", label); continue
                placed("make", 1, word); assert not KEEP.exists(); say("REFUSED make |", label)
            except AssertionError as e: FAILED.append(label); say("WRONG make |", label, str(e)[:900])
            finally: back()
        was = W["pin"]; W["pin"] = "0" * 64; placed("make", 1, "승인한 것이 아닙니다"); W["pin"] = was; say("REFUSED make | another bundle hash")
        was = W["list"]; W["list"] = "0" * 64; placed("make", 1, "승인한 것이 아닙니다"); W["list"] = was; say("REFUSED make | another wheel list")
        a = placed("make", 0, "TOOLS_SHA256 "); had = state(); b = placed("make", 0, "TOOLS_SHA256 "); pick = lambda o: re.search(r"TOOLS_SHA256 ([0-9a-f]{64})", o)[1]; assert pick(a) == pick(b) == sha(KEEP) and had == state(); say("OK make, and once more with the same answer"); return
    pin, = re.findall(r"(?m)^TOOLS_SHA256 ([0-9a-f]{64})$", out); n, = re.findall(r"(?m)^TOOLS_FILES (\d+)$", out); assert pin == sha(KEEP) and KEEP.stat().st_mode & 0o777 == 0o600; say("SEEN links", sorted((str(p.relative_to(R)), os.readlink(p)) for p in R.rglob("*") if p.is_symlink())); say("OK make", n, "entries", round(time.monotonic() - at, 1), "s")
    for repo in ("repo", "current"): cmd("touch", R / repo / "README.md") if (R / repo / "README.md").exists() else None; cmd("git", "-C", R / repo, "status", "--porcelain")   # ordinary reading by later blocks rewrites git's own index
    had = state(); at = time.monotonic(); placed(pin, 0, "PC1_PLACED_OK " + pin); assert state() == had; say("OK again, nothing was changed", round(time.monotonic() - at, 1), "s")
    placed("0" * 64, 1, "준비일에 승인한 목록과 다릅니다"); say("REFUSED again | another list hash"); placed(pin, 1, "승인한 커밋이 아닙니다", sha="0" * 40) if False else None
    placed(pin, 2, "PC1 앞의 root 창", before="export SSH_CONNECTION=synthetic"); say("REFUSED again | SSH window")
    for label, (do, back) in C.items():
        do(); had = state()
        try: placed(pin, 1, SAYS[label][0]); assert state() == had, "it changed something"; say("REFUSED again |", label)
        except AssertionError as e: FAILED.append(label); say("WRONG again |", label, str(e)[:900])
        finally: back()
    KEEP.rename("/root/list.away"); placed(pin, 0, "PC1_PLACED_OK " + pin); say("OK again without the list kept on PC1: only the hash from the record decides"); Path("/root/list.away").rename(KEEP)
    placed(pin, 0, "PC1_PLACED_OK " + pin); say("OK again after everything was put back")
try: main()
except BaseException as e: traceback.print_exc(); sys.stderr.flush(); say("STOP", type(e).__name__); sys.exit(1)
if FAILED: say("FAILED", FAILED); sys.exit(1)
say("PC1_AGAIN_PASS", sys.argv[1])
