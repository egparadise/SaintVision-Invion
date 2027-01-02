"""NB-311, 312, 313 and then NB-252a, pasted unchanged into a real interactive bash. The one change is the pinned hash of the synthetic list."""
import os, pwd, re, shutil, subprocess as sp, sys
from pathlib import Path
import terminal
from terminal import Terminal, block, expect, note, BLOCKS
from standin import REAL, kit, sha
assert os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0
USER = os.environ["SUDO_USER"]; WHO = pwd.getpwnam(USER); HOME = Path(WHO.pw_dir); V = Path("/opt/saintvision"); SHA = os.environ["GITHUB_SHA"]
PC, STEP, FROM = "PC1, PC2, PC3, PC4 중 이 PC", "first, rest, cut 중 이번 차례", "옮겨 온 도구 묶음 폴더의 절대 경로. cut이면 -"
KIT = HOME / "kit"; PIN, ROWS, OUTSIDE = kit(KIT); sp.run(["chown", "-R", USER, KIT], check=True)
real = BLOCKS["NB-313"]["text"]; assert real.count(sha(REAL)) == 1; BLOCKS["NB-313"]["text"] = real.replace(sha(REAL), PIN); note("SWAPPED NB-313 only the pinned hash of the list")
TOP = sorted({r.split(" ")[5][6:] for r in REAL.decode().splitlines() if re.fullmatch("/root/[^/]+", r.split(" ")[5])}); assert len(TOP) >= 2   # the files right under /root, from the list
def shell(user=None):
    t = Terminal(user=user); t.helper("NB-T0"); return t
def tree(*tops): return {str(p): (p.lstat().st_mode, p.lstat().st_uid, sha(p.read_bytes()) if p.is_file() and not p.is_symlink() else "") for top in tops if Path(top).exists() for p in sorted(Path(top).rglob("*"))}
def state(): return tree("/root/sv-tools", "/root/sv-images", "/root/c19-inputs", V / "cold-backup-r7", V / "repo/fieldtrial") | {str(p): sha(p.read_bytes()) for p in (*V.glob("*"), *(Path("/root", n) for n in TOP)) if p.is_file()}

def folders(root):
    F, L = "평소 계정이 옮겨 온 휠 폴더의 절대 경로", "승인 기록에 적힌 이 PC의 SHA256SUMS 해시 64자"; src = HOME / "wheels"; src.mkdir(); W = Path("/root/sv-wheels")
    for n in ("a-1.whl", "B_c-2.0-py3-none-any.whl", "z-3.whl"): (src / n).write_bytes(n.encode() * 99)
    listing = sp.run("LC_ALL=C sha256sum -- *.whl", shell=True, cwd=src, check=True, capture_output=True).stdout; (src / "SHA256SUMS").write_bytes(listing); pin = sha(listing); sp.run(["chown", "-R", USER, src], check=True)
    go = lambda pin=pin, src=src: root.paste(block("NB-311", {F: src, L: pin})); none = lambda: not W.exists() and not V.exists() and not list(Path("/root").glob(".sv-wheels*"))
    with shell(USER) as t: expect("311 not root", t.paste(block("NB-311", {F: src, L: pin})), 2, "root 셸에서")
    expect("311 another list", go("0" * 64), 2, "승인한 목록이 아닙니다"); assert none()
    (src / "extra.whl").write_bytes(b"x"); expect("311 one wheel more", go(), 2, "휠이 목록과 다릅니다"); (src / "extra.whl").unlink(); assert none()
    (src / "z-3.whl").rename(src / "kept"); expect("311 one wheel less", go(), 2, "휠이 목록과 다릅니다"); assert none(); (src / "z-3.whl").symlink_to(src / "kept"); expect("311 a link for a wheel", go(), 2, "링크나 모르는 파일"); (src / "z-3.whl").unlink(); (src / "kept").rename(src / "z-3.whl"); assert none()
    V.mkdir(mode=0o700); V.chmod(0o700); expect("311 the top folder has another mode", go(), 2, "소유자나 권한이 다릅니다"); assert not W.exists(); V.rmdir()
    out = expect("311 both folders", go(), 0, "SITE_FOLDERS_READY /opt/saintvision 3 new", "WHEELS=/root/sv-wheels LIST_SHA=" + pin, "종료 코드 0", asked=0); assert V.stat().st_mode & 0o7777 == 0o755 and V.stat().st_uid == 0 and not list(V.iterdir())
    before = tree(W); expect("311 again", go(), 0, "SITE_FOLDERS_READY /opt/saintvision 3 already"); assert tree(W) == before and len(before) == 4
    # NB-194's own conditions on WHEELS
    sp.run(["bash", "-euc", f'''[[ $(realpath -e {W}) = {W} && $(stat -c %u {W}) == 0 ]]; bad=$(find {W} \\( ! -uid 0 -o -type l -o -perm /022 \\) -print -quit); [[ -z $bad ]]; cd {W}; export LC_ALL=C; printf '%s  SHA256SUMS\\n' {pin} | sha256sum -c -; sha256sum -- *.whl | cmp - SHA256SUMS'''], check=True, capture_output=True); note("ok   311 the copy meets the conditions NB-194 asks of WHEELS")
    (W / "a-1.whl").write_bytes(b"changed"); expect("311 a changed copy is not replaced", go(), 2, "휠이 목록과 다릅니다"); assert (W / "a-1.whl").read_bytes() == b"changed"

def shares():
    P = "PC3 또는 PC4. 이 PC"
    with shell() as t: expect("312 root", t.paste(block("NB-312", {P: "PC3"})), 2, "root가 아니라")
    with shell(USER) as t:
        expect("312 another PC", t.paste(block("NB-312", {P: "PC1"})), 2, "PC3이나 PC4만")
        sp.run(["chmod", "g+w", HOME], check=True); expect("312 a home others may change", t.paste(block("NB-312", {P: "PC3"})), 2, "다른 계정이 홈 폴더를"); sp.run(["chmod", "g-w", HOME], check=True)
        for pc, name, label in (("PC3", "sv-pc4-out", "OUT"), ("PC4", "saintvision-share", "DEST")):
            d = HOME / name; expect(f"312 {pc}", t.paste(block("NB-312", {P: pc})), 0, f"{label}='{d}'", f"SHARE_FOLDER_READY {pc}", "종료 코드 0"); assert (d.stat().st_mode & 0o7777, d.stat().st_uid) == (0o700, WHO.pw_uid)
            (d / "mine").write_text("x"); expect(f"312 {pc} again", t.paste(block("NB-312", {P: pc})), 0, f"SHARE_FOLDER_READY {pc}"); assert (d / "mine").read_text() == "x"; (d / "mine").unlink()
            d.chmod(0o755); expect(f"312 {pc} another mode", t.paste(block("NB-312", {P: pc})), 3, "소유자나 권한이 다릅니다"); d.rmdir(); (HOME / "elsewhere").mkdir(exist_ok=True); d.symlink_to(HOME / "elsewhere"); expect(f"312 {pc} a link", t.paste(block("NB-312", {P: pc})), 3, "소유자나 권한이 다릅니다"); d.unlink()

def go(t, pc, step, src=None): return t.paste(block("NB-313", {PC: pc, STEP: step, FROM: src or ("-" if step == "cut" else KIT)}))
def clean():
    for d in ("/root/sv-tools", "/root/sv-images", "/root/c19-inputs", V): shutil.rmtree(d, ignore_errors=True)
    for n in TOP: Path("/root", n).unlink(missing_ok=True)
def checkout():
    sp.run(["sh", "-c", f"umask 022; git -c safe.directory='*' clone -q --no-hardlinks '{os.environ['GITHUB_WORKSPACE']}' {V}/repo"], check=True)
COUNT = {"PC1": (17, 7, 22), "PC2": (20, 7, 32), "PC3": (66, 8, 79), "PC4": (22, 7, 27)}   # as the document says
def tools(t, pc):
    first, rest, cut = COUNT[pc]; n = pc[2]
    with shell(USER) as u: expect(f"313 {pc} not root", go(u, pc, "first"), 2, "root 창에서")
    expect(f"313 {pc} cut before anything", go(t, pc, "cut"), 1, "first를 먼저"); expect(f"313 {pc} rest before first", go(t, pc, "rest"), 1, "first를 먼저"); assert not state()
    if pc == "PC3": expect("313 PC3 before NB-311", go(t, pc, "first"), 1, "NB-311을 먼저"); assert not state()
    if pc != "PC1": V.mkdir(mode=0o755)
    one = next(r.split(" ") for r in ROWS if n in r.split(" ")[0] and r.split(" ")[1] == "F"); at = KIT / one[4]; keep = at.read_bytes()
    at.write_bytes(keep + b"#"); expect(f"313 {pc} one file of the kit differs", go(t, pc, "first"), 1, "묶음의 내용이 승인본과 다름: " + one[4]); assert not state()
    at.unlink(); expect(f"313 {pc} one file of the kit is missing", go(t, pc, "first"), 1, "묶음에 없거나 읽지 못함: " + one[4]); at.symlink_to("/etc/hostname"); expect(f"313 {pc} a link in the kit", go(t, pc, "first"), 1, "묶음에 없거나 읽지 못함: " + one[4]); at.unlink(); at.write_bytes(keep); assert not state()
    listed = (KIT / "sv-tools.list").read_bytes(); (KIT / "sv-tools.list").write_bytes(listed + b"\n"); expect(f"313 {pc} another list", go(t, pc, "first"), 1, "묶음의 내용이 승인본과 다름: sv-tools.list"); (KIT / "sv-tools.list").write_bytes(listed); assert not state()
    Path("/root/sv-tools").mkdir(mode=0o755); expect(f"313 {pc} a folder others may read", go(t, pc, "first"), 1, "root만 바꿀 수 있는 폴더가 아님: /root/sv-tools"); Path("/root/sv-tools").rmdir()
    expect(f"313 {pc} first", go(t, pc, "first"), 0, f"놓음 {first}, 이미 같음 0", f"TOOLS_PLACED {pc} first {first}", "종료 코드 0", asked=0); done = state()
    if pc == "PC1": assert not V.exists(); note("ok   313 PC1 first writes nothing under /opt")
    expect(f"313 {pc} first again", go(t, pc, "first"), 0, f"놓음 0, 이미 같음 {first}"); assert state() == done
    for i, path in enumerate([p for p, v in done.items() if Path(p).is_file()]):
        if i % 2: os.unlink(path)   # a stop halfway leaves whole files only
    out = expect(f"313 {pc} after a stop halfway", go(t, pc, "first"), 0, f"TOOLS_PLACED {pc} first {first}"); assert state() == done and "놓음 0" not in out
    expect(f"313 {pc} the name of another PC", go(t, "PC4" if pc != "PC4" else "PC2", "first"), 1, "이미 있는 내용이 승인본과 다름: /root/sv-tools/this-pc"); assert state() == done
    if pc == "PC1": V.mkdir(mode=0o755)
    expect(f"313 {pc} rest before the repository", go(t, pc, "rest"), 1, "NB-194 뒤에"); checkout()
    (V / "repo/fieldtrial").mkdir(mode=0o755); (V / "repo/fieldtrial/stray.py").write_text("x"); expect(f"313 {pc} a stranger among the field tools", go(t, pc, "rest"), 1, "승인되지 않은 것이 있음: /opt/saintvision/repo/fieldtrial/stray.py"); assert len(list((V / "repo/fieldtrial").iterdir())) == 1; shutil.rmtree(V / "repo/fieldtrial")
    expect(f"313 {pc} rest", go(t, pc, "rest"), 0, f"TOOLS_PLACED {pc} rest {rest}", "종료 코드 0")
    expect(f"252a {pc} takes the folder NB-313 made", t.paste(block("NB-252a", {PC: pc, "최종 승인 SHA 40자": SHA})), 0, f"FIELD_TOOLS_HIDDEN {pc}"); done = state()
    mine = {p: v for (pcs, p), v in OUTSIDE.items() if n in pcs}
    if mine:
        out = expect(f"313 {pc} cut without the custody files", go(t, pc, "cut"), 1, "접속을 나누지 않습니다", *("없음: " + p for p in mine))
        for p, (raw, mode) in mine.items(): Path(p).write_bytes(raw); os.chmod(p, mode)
    done = state(); expect(f"313 {pc} cut", go(t, pc, "cut"), 0, f"TOOLS_ALL_HERE {pc} cut {cut}", "종료 코드 0", asked=0); assert state() == done
    places = [p for p in done if Path(p).is_file()]; assert len(places) == cut, (len(places), cut)
    for p in places:   # every single one matters
        away = HOME / "away"; shutil.move(p, away); code, out, _ = go(t, pc, "cut"); assert code == 1 and ("first를 먼저" if p.endswith("sv-tools.list") else "없음: " + p) in out and "TOOLS_ALL_HERE" not in out, (p, code, out[-600:]); shutil.move(away, p)
    note(f"ok   313 {pc} cut refuses without any one of the {cut} files")
    p = Path(one[5]); raw = p.read_bytes(); p.write_bytes(raw + b"#"); expect(f"313 {pc} cut with a changed file", go(t, pc, "cut"), 1, "이미 있는 내용이 승인본과 다름: " + str(p)); expect(f"313 {pc} first does not repair it", go(t, pc, "first"), 1, "이미 있는 내용이 승인본과 다름: " + str(p)); assert p.read_bytes() == raw + b"#"; p.write_bytes(raw)
    p.chmod(0o666); expect(f"313 {pc} cut with a file others may change", go(t, pc, "cut"), 1, "소유자, 권한, 링크 수가 다름: " + str(p)); p.chmod(0o600); os.chown(p, WHO.pw_uid, 0); expect(f"313 {pc} cut with another owner", go(t, pc, "cut"), 1, "소유자, 권한, 링크 수가 다름: " + str(p)); os.chown(p, 0, 0)
    os.link(p, "/root/second-name"); expect(f"313 {pc} cut with a second name", go(t, pc, "cut"), 1, "소유자, 권한, 링크 수가 다름: " + str(p)); os.unlink("/root/second-name"); raw = p.read_bytes(); p.unlink(); p.symlink_to("/etc/hostname"); expect(f"313 {pc} cut with a link", go(t, pc, "cut"), 1, "보통 파일이 아님: " + str(p)); p.unlink(); p.write_bytes(raw); p.chmod(0o600)
    if pc == "PC3":
        for d in ("/root/sv-tools/s2-kit", V / "cold-backup-r7"): x = Path(d) / "more.py"; x.write_text("x"); expect("313 PC3 cut with a stranger in " + Path(d).name, go(t, pc, "cut"), 1, "승인되지 않은 것이 있음: " + str(x)); x.unlink()
    expect(f"313 {pc} cut at the end", go(t, pc, "cut"), 0, f"TOOLS_ALL_HERE {pc} cut {cut}"); assert state() == done

def main():
    part = sys.argv[1]; clean()
    with shell() as t:
        if part == "folders": folders(t); shares()
        else: tools(t, part)
    note("PASS", part)
main()
