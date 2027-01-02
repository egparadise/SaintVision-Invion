export DIR='<이탈 작업 폴더. 아래 표에서 고른 절대 경로>'
export REG='/etc/saintvision/revocations.json'
ready DIR
files "$REG" && echo "REG=$REG" || unset REG
[ -z "${DIR-}" ] || "${PYTHON_BIN:?}" -I -B - "$DIR" "${STATE-}" "${BUNDLE-}" <<'PY' || unset DIR
import hashlib, json, os, re, stat, sys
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
    phase, batch = journal["phase"], journal["batchDigest"]
    need(phase in ("prepared", "staging", "staged", "switched", "finalized"), "갱신 단계를 알 수 없습니다")
    nodes, names, missing, kind = {row["nodeId"]: row for row in json.loads(raw)["nodes"]}, {p.name for p in home.iterdir()}, 0, ""
    def read(name):
        s = (home / name).lstat(); need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, "보통 파일이 아니거나 다른 계정이 바꿀 수 있습니다: " + str(home / name))
        return json.loads((home / name).read_bytes())
    for node, row in nodes.items():
        if node + ".json" not in names: missing += 1; continue
        got = read(node + ".json")
        need((got["nodeId"], got["proposalDigest"]) == (node, row["proposalDigest"]) and got["committed"] is True, "다른 갱신의 전환 영수증이 든 폴더입니다: " + str(home))
    if "approval.json" in names:  # what NB-44 left: the evidence that this is the folder of the same departure
        doc = read("approval.json"); kind = doc["purpose"].removeprefix("saintvision/renewal-revoked-").removesuffix("/v1")
        need(doc["batchSHA256"] == batch and doc["removedNodeId"] in nodes and doc["purpose"] == f"saintvision/renewal-revoked-{kind}/v1" and kind in ("install", "switched", "abort"), "다른 갱신의 이탈 원문이 든 폴더입니다: " + str(home))
    if phase == "finalized":
        need(not missing or kind in ("install", "switched"), f"이미 마감한 갱신인데 이 폴더에 전환 영수증 {missing}개가 없습니다. 그 갱신의 commits 폴더를 적습니다: " + str(home))
        print("DEPARTURE_FOLDER_OK", "이탈과 함께 마감한 갱신" if missing else "마감한 갱신", batch)
    else:
        need(stat.S_IMODE(home.lstat().st_mode) == 0o700, "마감 전에는 root만 여는 0700 폴더를 적습니다: " + str(home))
        mine = {"approval.json", "signatures.json"} if kind else set()
        if kind == "switched": mine |= {n + ".json" for n in nodes} | {n for n in names if re.fullmatch(r"tmp[a-z0-9_]{8}", n)}  # NB-45b writes these after the switch
        need(names <= mine, "마감 전에는 빈 새 폴더나 이 이탈을 하던 폴더만 적습니다. 다른 것이 있습니다: " + " ".join(sorted(names - mine)[:5]))
        print("DEPARTURE_FOLDER_OK", "마감 전 갱신,", "하던 이탈의 폴더" if kind else "빈 새 폴더", batch)
except FileNotFoundError as e: raise SystemExit("중단: 파일이 없습니다: " + str(e.filename)) from None
except (OSError, ValueError, KeyError, TypeError, AttributeError) as e: raise SystemExit("중단: 갱신 기록이나 폴더를 읽지 못했습니다 (" + type(e).__name__ + ")") from None
PY
