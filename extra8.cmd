# 새 파일에만 생성. PC4는 fixturewatch, PC5는 감시 계정으로 해당 경로에 각각 실행
import json, sys
from pathlib import Path
zero = {"seq": 0, "sha256": "0"*64}
with Path(sys.argv[1]).open("x", encoding="utf8") as out:
    json.dump({"checks": zero, "crls": zero}, out)
