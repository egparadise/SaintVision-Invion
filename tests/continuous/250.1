( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
TAR='<옮겨 온 정기 갱신 묶음 tar의 절대 경로>'
PIN='{{C19_RENEWAL_BUNDLE_SHA256}}'
files "$TAR"; [[ $PIN =~ ^[0-9a-f]{64}$ ]] || { echo '중단: 승인된 묶음의 해시가 없습니다' >&2; exit 2; }
R=/opt/saintvision; N=$R/normal
for p in / /opt "$R"; do
  [ -d "$p" ] && [ ! -L "$p" ] && [ "$(stat -c %u -- "$p")" = 0 ] && [ $(( 8#$(stat -c %a -- "$p") & 8#022 )) = 0 ] || { echo "중단: root만 바꿀 수 있는 폴더가 아닙니다: $p" >&2; exit 2; }
done
[ -d "$R/tools" ] && [ -d "$R/deploy/lan" ] || { echo '중단: NB-194를 먼저 마칩니다' >&2; exit 2; }
W="$(umask 077; mktemp -d "$R/.normal.XXXXXX")"; trap 'RC=$?; rm -rf -- "$W"; echo "종료 코드 $RC"' EXIT
(umask 077; cat -- "$TAR" >"$W/copy.tar")
[ "$(sha256sum <"$W/copy.tar")" = "$PIN  -" ] || { echo '중단: 승인된 묶음과 다릅니다. 아무것도 놓지 않았습니다' >&2; exit 2; }
/usr/bin/python3 -ISB - "$W/copy.tar" "$W/normal" "$N" <<'PY'
import hashlib, json, os, sys, tarfile
from pathlib import Path
source, made, target = map(Path, sys.argv[1:])
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
files = {}
with tarfile.open(source, "r:") as tar:
    for m in tar:
        parts = m.name.split("/")
        need(m.isreg() and m.name not in files and all(p not in ("", ".", "..") for p in parts) and "\\" not in m.name, "묶음에 놓을 수 없는 항목이 있습니다")
        files[m.name] = tar.extractfile(m).read()
need("manifest.json" in files, "목록 파일이 없습니다")
listed = json.loads(files["manifest.json"])["files"]
need(listed == {n: hashlib.sha256(b).hexdigest() for n, b in files.items() if n != "manifest.json"}, "묶음 안의 목록과 파일이 다릅니다")
need({"tools/lan_pilot.py", "tools/node_fleet_preflight.py", "deploy/lan/worker_leaf_rotation.py"} <= set(files), "정기 갱신 묶음이 아닙니다")
folders = {str(p) for n in files for p in Path(n).parents}
def same(root):
    seen = {}
    for p in [root, *root.rglob("*")]:
        s, name = p.lstat(), str(p.relative_to(root))
        want = 0o755 if name in folders else 0o644
        if p.is_symlink() or (s.st_uid, s.st_gid, s.st_mode & 0o7777) != (0, 0, want) or (name in folders) != p.is_dir(): return False
        if name not in folders: seen[name] = p.read_bytes() if p.is_file() and s.st_nlink == 1 else None
    return seen == files
if os.path.lexists(target):
    need(same(target), "normal에 다른 내용이나 권한이 이미 있습니다. 지우거나 바꾸지 말고 알립니다")
    print("RENEWAL_PACKAGE_SAME", len(files)); raise SystemExit
for name in sorted(folders, key=lambda n: len(Path(n).parts)):
    p = made / name; p.mkdir(); os.chown(p, 0, 0); p.chmod(0o755)
for name, raw in files.items():
    with (made / name).open("xb") as f:
        f.write(raw); f.flush(); os.fchown(f.fileno(), 0, 0); os.fchmod(f.fileno(), 0o644); os.fsync(f.fileno())
need(same(made), "쓴 파일이 묶음과 다릅니다")
for name in folders:
    fd = os.open(made / name, os.O_RDONLY | os.O_DIRECTORY); os.fsync(fd); os.close(fd)
need(not os.path.lexists(target), "그사이에 같은 이름이 생겼습니다")
os.rename(made, target)
fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY); os.fsync(fd); os.close(fd)
need(same(target), "놓은 뒤의 내용이 다릅니다. 지우지 말고 알립니다")
print("RENEWAL_PACKAGE_PLACED", len(files))
PY
echo "RENEWAL_PACKAGE_READY $PIN"
)
