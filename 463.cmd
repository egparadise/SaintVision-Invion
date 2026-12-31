import base64, hashlib, json, os
from pathlib import Path

WORKSPACE = "여기에-작업공간-번호"
BOX = Path("./box")
number = 0

def save(*names):
    """적은 파일들을 저장점 하나로 남깁니다."""
    global number
    number += 1
    files = []
    for name in sorted({*names, Path(__file__).name, "inv-checkpoint-v1.enabled"}):
        data = Path(name).read_bytes()
        files.append(dict(path=name, executable=False, sizeBytes=len(data),
                          sha256=hashlib.sha256(data).hexdigest(),
                          dataBase64=base64.b64encode(data).decode()))
    raw = json.dumps(dict(format="workspace-snapshot:1", workspaceId=WORKSPACE,
                          directories=[], files=files),
                     sort_keys=True, separators=(",", ":")).encode()
    BOX.mkdir(mode=0o700, exist_ok=True)
    (BOX / f"{number}.json").write_bytes(raw)
    (BOX / "writing").write_text(hashlib.sha256(raw).hexdigest())
    os.rename(BOX / "writing", BOX / f"{number}.ready")

# 내 작업 1: 저장해 둔 진행 상황이 있으면 거기서 시작합니다.
done, total = 0, 0
if Path("progress.txt").exists():
    done, total = map(int, Path("progress.txt").read_text().split())

# 내 작업 2: 할 일을 하고, 가끔 진행 상황을 적은 뒤 저장점을 남깁니다.
for i in range(done + 1, 1001):
    total += i
    if i % 100 == 0:
        Path("progress.txt").write_text(f"{i} {total}")
        save("progress.txt")

Path("result.txt").write_text(str(total))
