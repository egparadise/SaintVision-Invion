export DIR='<이탈 작업 폴더. 아래 표에서 고른 절대 경로>'
export REG='/etc/saintvision/revocations.json'
ready DIR
files "$REG" && echo "REG=$REG" || unset REG
[ -z "${DIR-}" ] || "${PYTHON_BIN:?}" -I -B - "$DIR" "${STATE-}" "${BUNDLE-}" <<'PY' || unset DIR
import hashlib, json, os, stat, sys
from pathlib import Path
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
need(all(a.startswith("/") for a in sys.argv[1:4]), "NB-T2의 STATE와 BUNDLE을 먼저 붙입니다")
home, state, bundle = map(Path, sys.argv[1:4])
try:
    for p in (home, *home.parents):
        s = p.lstat(); need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, "DIR까지의 폴더는 링크가 아니고 root만 바꿀 수 있어야 합니다: " + str(p))
    journal, raw = json.loads((state / "leaf-rotation-batch.json").read_bytes()), (bundle / "batch.json").read_bytes()
    need(hashlib.sha256(raw).hexdigest() == journal["batchDigest"], "BUNDLE이 지금 갱신의 묶음이 아닙니다. NB-T2의 BUNDLE을 고칩니다")
    closed, missing = journal["phase"] == "finalized", 0
    for row in json.loads(raw)["nodes"]:
        path = home / (row["nodeId"] + ".json")
        if not os.path.lexists(path): missing += 1; continue
        need(stat.S_ISREG(path.lstat().st_mode), "전환 영수증이 보통 파일이 아닙니다: " + str(path))
        got = json.loads(path.read_bytes())
        need((got.get("nodeId"), got.get("proposalDigest"), got.get("committed")) == (row["nodeId"], row["proposalDigest"], True), "다른 갱신의 전환 영수증이 든 폴더입니다: " + str(home))
    need(not (closed and missing), f"이미 마감한 갱신인데 이 폴더에 전환 영수증 {missing}개가 없습니다. 그 갱신의 commits 폴더를 적습니다: " + str(home))
    print("DEPARTURE_FOLDER_OK", "마감한 갱신" if closed else "마감 전 갱신", journal["batchDigest"])
except FileNotFoundError as e: raise SystemExit("중단: 파일이 없습니다: " + str(e.filename)) from None
except (OSError, ValueError, KeyError, TypeError, AttributeError) as e: raise SystemExit("중단: 갱신 기록이나 폴더를 읽지 못했습니다 (" + type(e).__name__ + ")") from None
PY
