"""NB-377 in a real terminal: every answer of the product's fleet check, each with the operator's right next move. The tool is a stand-in that
fails with the product's own words, taken from the product's files, so a changed word is found here. The real tool is run in the rehearsal."""
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).parent))
from terminal import BLOCKS, Terminal, block, note  # noqa: E402

ROOT = Path("/root/why")
PROOFS, LAYOUT = Path("/etc/saintvision/renewal-proofs"), Path("/etc/saintvision/node-transition-approval/layout-state")
NODES = ["nod_" + str(n) * 26 for n in range(1, 6)]
LABEL = "round에 적은 묶음 해시 64자"
WAIT = {"NODE-0050: Node observation capacity reached": "다른 확인을 받고", "NODE-0030: Node delivery deadline exceeded": "정해진 시간이 지났습니다"}
STOP = {"node has an unsettled execution session; stop renewal": "끝나지 않은 실행", "node has an active resource lease; stop renewal": "빌려 간 자원",
        "CPU work lacks a terminal receipt; stop renewal": "끝났다는 확인", "node has a pending execution delivery; stop renewal": "전달 중인 작업",
        "node has unsettled CPU work; stop renewal": "끝나지 않은 작업", "fleet clock or heartbeat differs": "시각이 이 PC와 다르거나",
        "Actual Node floor observation is stale or clock-uncertain": "관측이 오래됐습니다", "insufficient fleet installation window": "남은 시간이",
        "insufficient publication space": "빈 공간", "current channel unavailable": "지금 연결 기록", "fleet journal differs": "설치 기록이",
        "Another leaf rotation writer owns the state lock": "다른 갱신 명령", "NODE-0030: Node delivery unconfirmed; observe the same command": "통신하지 못했습니다",
        "NODE-0032: Pinned Node certificate rejected": "인증서가 기록과", "Another leaf rotation batch owns the pilot state": "목록에 없는"}
# never read as a passing trouble, and never shown
ODD = ("Node observation capacity reached", "NODE-0030: Node observation capacity reached", "NODE-0050: Node observation capacity reached at postgresql://op:hunter22@10.9.8.7/x",
       "connection to fe80::1 failed PGPASSWORD = hunter22 token=hunter22", "nod_" + "7" * 26 + " 0f8fad5b-d9cb-469f-a165-70867728950e hunter22", "NODE-0050: Node observation capacity reached hunter22")

def put(path, raw, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(raw)
    path.chmod(mode)


def main():
    assert os.geteuid() == 0 and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
    source = "".join(subprocess.check_output(["git", "show", "HEAD:" + name], text=True) for name in
                     ("tools/node_fleet_preflight.py", "tools/node_work_preflight.py", "deploy/lan/peer_policy_phase.py", "deploy/lan/lan_pilot.py", "tools/lan_pilot.py",
                      "services/control-plane/src/inv/node_transport.py") if subprocess.run(["git", "cat-file", "-e", "HEAD:" + name], capture_output=True).returncode == 0)
    for text in (*WAIT, *STOP):
        assert re.sub("^NODE-[0-9]{4}: ", "", text) in source, text
    state, home, normal = ROOT / "state", ROOT / "bundle", ROOT / "normal"
    manifest = json.dumps(dict(nodes=[dict(nodeId=n) for n in NODES])).encode()
    batch = hashlib.sha256(manifest).hexdigest()
    put(home / "batch.json", manifest)
    journal = dict(batchDigest=batch, phase="prepared", bundlePath=str(home))
    put(state / "leaf-rotation-batch.json", json.dumps(journal).encode())
    put(LAYOUT, str(state).encode())
    for name in ("deploy/lan", "tools"):
        (normal / name).mkdir(parents=True, mode=0o755)
    put(normal / "tools/node_fleet_preflight.py", b'import json, os, sys\nfrom pathlib import Path\nhere = Path("/root/why")\nopen(here / "calls", "a").write(json.dumps([sys.argv[1:], sorted(os.environ)]) + "\\n")\n'
        b'said = (here / "say").read_text()\nif said:\n    raise ValueError(said)\nprint(json.dumps(dict(body=1, signature="SIGNED-ANSWER")))\n')
    said = lambda text: put(ROOT / "say", text.encode())

    def proofs(nonce, age=3, nodes=NODES):
        folder = PROOFS / nonce
        for node in nodes:
            put(folder / (node + ".json"), json.dumps(dict(observedAt=int(time.time()) - age)).encode())
        os.utime(folder)
        return folder
    everything = lambda: {str(p): (p.stat().st_mode, p.read_bytes() if p.is_file() else None) for top in (PROOFS, state, home, normal, LAYOUT.parent) for p in sorted(top.rglob("*"))}
    with Terminal() as t:
        t.helper("NB-T0")
        t.helper("NB-T1", {"후보 저장소 폴더": Path.cwd(), "최종 승인 SHA 40자": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(), "비공개 작업 폴더": ROOT})
        t.helper("NB-T2", {"대조한 정기갱신 패키지 폴더": normal, "state 폴더": state, "이번 묶음 폴더": home})

        def paste(label, code, *wanted, hash=batch, calls=None):
            before, had = everything(), (ROOT / "calls").read_text().count("\n") if (ROOT / "calls").exists() else 0
            got, out, _ = t.paste(block("NB-377", {LABEL: hash}), limit=60)
            made = ((ROOT / "calls").read_text().count("\n") if (ROOT / "calls").exists() else 0) - had
            if got != code or any(w not in out for w in wanted) or "SIGNED-ANSWER" in out or before != everything() or made != (0 if code in (1, 2) else 1 if calls is None else calls):
                note("FAIL", label, got, made, before == everything(), out[-700:])
                raise AssertionError(label)
            assert ("FLEET_REASON 다시" in out) == (code == 0) and ("FLEET_REASON 멈춤" in out) == (code == 3), label
            note("OK" if code in (0, 3) else "REFUSED", "NB-377", label, got)
            return out
        said("")
        PROOFS.mkdir(mode=0o700, parents=True)
        paste("no observation yet", 1, "노드의 관측이 없습니다")
        os.utime(proofs("a" * 64, age=4000), (time.time() - 61,) * 2)
        last = proofs("b" * 64)
        out = paste("the check passes now", 0, "지금 한 재검사는 통과했습니다. 앞에서 거절된 이유는 알 수 없습니다")
        args, env = json.loads((ROOT / "calls").read_text().splitlines()[-1])
        assert args == ["--state", str(state), "--bundle", str(home), "--proofs", str(last), "--nonce", "b" * 64] and "PYTHONPATH" not in env and not [e for e in env if e.startswith(("PG", "INV_"))], (args, env)

        def fresh():
            for node in NODES:
                put(last / (node + ".json"), json.dumps(dict(observedAt=int(time.time()) - 3)).encode())
            os.utime(last)
        for text, why in WAIT.items():
            fresh()
            said(text)
            paste("again: " + text[:40], 0, why, "1분 기다린 뒤")
        for text, why in STOP.items():
            fresh()
            said(text)
            paste("stop: " + text[:40], 3, why, "round를 다시 하지 않습니다")
        for text in ODD:
            fresh()
            said(text)
            out = paste("an unknown reason is not shown", 3, "목록에 없는 이유입니다")
            assert not any(w in out for w in ("hunter22", "10.9.8.7", "fe80", "nod_7", "0f8fad5b", "capacity", "ValueError", "Traceback")), out[-500:]
        fresh()
        near = proofs("e" * 64)
        os.utime(near, (time.time() - 30,) * 2)
        paste("two observations within a minute", 3, "둘 이상이라", calls=0)
        shutil.rmtree(near)
        said("")
        paste("another batch", 1, "준비한 묶음의 해시가 아닙니다", hash="c" * 64)
        paste("not a hash", 2, "소문자 64자", hash="C" * 64)
        put(state / "leaf-rotation-batch.json", json.dumps(dict(journal, phase="switched")).encode())
        paste("a switched batch", 1, "쓰는 때가 아닙니다")
        put(state / "leaf-rotation-batch.json", json.dumps(journal).encode())
        put(home / "batch.json", manifest + b" ")
        paste("a changed batch file", 1, "기록과 다릅니다")
        put(home / "batch.json", manifest)
        (home / "batch.json").chmod(0o666)
        paste("a batch file others can write", 1, "root만 바꿀 수 있는")
        (home / "batch.json").chmod(0o600)
        put(LAYOUT, b"/root/elsewhere")
        paste("another founding folder", 2, "창설 상태 폴더와 다릅니다")
        put(LAYOUT, str(state).encode())
        (last / (NODES[0] + ".json")).write_bytes(b"{")
        paste("an observation cut short", 1, "읽지 못했습니다")
        (last / (NODES[0] + ".json")).unlink()
        paste("four observations of five", 1, "이 묶음과 다릅니다")
        shutil.rmtree(last)
        proofs("d" * 64, age=115)
        paste("an observation too old", 3, "검사하지 않았습니다", calls=0)
    print("NB-377", BLOCKS["NB-377"]["sha256"])
    print("WHY_REFUSED PASS")


main()
