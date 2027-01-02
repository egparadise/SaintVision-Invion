"""The blocks which make the inputs of a permanent removal, pasted as their own text, up to the product's own record. Hosted only."""
import json, os, re, select, subprocess as sp, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg

from loss_window import Window, approval_api, approve, gateway, stopped
from node_offline_renewal import canonical
from node_transition_approval import digest
from second_live import WRITERS, info, run

HOME = Path("/etc/saintvision/permanent-removal")


def talk(shell, body, script, limit=240):
    """Like Shell.paste, with what to do at each question."""
    shell.n += 1
    mark = f"TALK{shell.n}"
    data = ("\x1b[200~" + body.rstrip("\n") + "\x1b[201~\r").encode()
    got, pos, end, left, asked = b"", 0, time.time() + limit, list(script), False
    while time.time() < end:
        r, w, _ = select.select([shell.fd], [shell.fd] if data else [], [], .2)
        if w:
            data = data[os.write(shell.fd, data[:512]):]
        if r:
            got += os.read(shell.fd, 65536)
        if not data and not r and not asked:
            q = re.search(left[0][0].encode(), got[pos:]) if left else None
            if q:
                answer = left.pop(0)[1](*[g.decode() for g in q.groups()])
                data, pos = (answer + "\r").encode(), len(got)
            elif re.search("종료 코드 \\d+[\r\n]".encode(), got[pos:]):
                data, asked = f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode(), True
        m = re.search(rf"\n{mark}=(\d+)=".encode(), got)
        if m:
            seen = got[:m.start()].split(b"\x1b[?2004l", 1)[-1].decode("utf-8", "replace")
            out = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", seen).replace("\r", "")
            return int(re.findall(r"^종료 코드 (\d+)", out, re.M)[-1]), out
    raise RuntimeError("no end", got[-900:].decode("utf-8", "replace"))


def tree(root):
    return {str(p.relative_to(root)): digest(p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def ledger(r):
    with psycopg.connect(r.owner) as db:
        return db.execute("SELECT count(*) FROM sv_transition.membership_withdrawals WHERE tenant=%s AND epoch=%s", (r.tenant, r.epoch)).fetchone()[0]


def removal(linux, cycle, removed, victim):
    assert os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    r, svc = linux.r, linux.svc
    scope = Path("/etc/saintvision/sv-approval/scope.json")
    if not scope.exists():   # NB-119's list of the five seats, as it stands on PC3
        r.put(scope, canonical(dict(tenant=r.tenant, epoch=r.epoch, nodes=linux.ids)))
    run("docker", "stop", *WRITERS)
    stopped(r, False, 4)
    window = Window(linux, cycle)
    shell, text = window.shell, window.text
    window.put("387", "REMOVAL_TOOL_READY")
    number = r"번호 (\d{4}): $"

    def block(name, mark, script=(), limit=240, **values):
        code, out = talk(shell, text(name, **values), script, limit)
        assert code == 0 and mark in out and "중단" not in out, (name, code, out[-1500:])
        print("BLOCK_OK NB-" + name, mark, "pasted", flush=True)
        return out

    def refuse(name, why, script=(), **values):
        before = tree(HOME) if HOME.exists() else {}
        code, out = talk(shell, text(name, **values), script)
        assert code != 0 and why in out, (name, why, code, out[-1500:])
        assert (tree(HOME) if HOME.exists() else {}) == before, (name, why, "left something")
        print("REFUSED_OK NB-" + name, why, flush=True)

    here = dict(NODE=removed, SEEN="trial box 5", PC="PC5")
    alive = linux.ids["node4"]
    refuse("388", "서로 다른 PC입니다", **{**here, "PC": "PC4"})
    refuse("388", "마감된 이탈이 없는 노드입니다", **{**here, "PC": "PC4", "NODE": alive})
    refuse("388", "PC3의 자리에는 쓰지 않습니다", **{**here, "PC": "PC3", "NODE": linux.ids["node3"]})
    out = block("388", "REMOVAL_TARGET PC5 node5 " + removed, [(number, lambda n: "PC5 " + n)], **here)
    folder = HOME / removed
    assert sorted(p.stem for p in (folder / "commits").iterdir()) == sorted(linux.ids.values())
    assert json.loads((folder / "roster.json").read_bytes()) == dict(linux.ids)

    # A device that still answers is never written down as gone.
    run("docker", "start", victim)
    time.sleep(8)
    refuse("389", "중단", WHICH="first", NODE=removed)
    run("docker", "stop", victim)
    # Without any survivor the silence proves nothing.
    others = ["saintvision-" + linux.ids[s].lower() for s in ("node1", "node2", "node3", "node4")]
    run("docker", "pause", *others)
    try:
        refuse("389", "남은 노드가 하나도 답하지 않습니다", WHICH="first", NODE=removed)
    finally:
        run("docker", "unpause", *others)
    time.sleep(5)
    # Another program behind the same address.
    host, port = re.search(r"https://([0-9.]+):(\d+)", json.loads((folder / "target.json").read_bytes())["endpoint"]).groups()
    other = sp.Popen(["python3", "-c", f"import socket,time; s=socket.create_server(('{host}',{port})); time.sleep(600)"])
    try:
        time.sleep(1)
        refuse("389", "무언가가 연결을 받습니다", WHICH="first", NODE=removed)
    finally:
        other.kill()
        other.wait()
    block("389", "PROBE_SAVED first PC5 " + removed, WHICH="first", NODE=removed)
    first = datetime.fromisoformat(json.loads((folder / "first-probe.json").read_bytes())["utc"])
    refuse("389", "한 시간이 지나지 않았습니다", WHICH="second", NODE=removed)

    author = str(uuid4())
    line = r"번호 (\d{8})\r?\n[^\n]*한 줄을 적으세요: $"
    refuse("390", "요청자와 다른 사람이어야 합니다", NODE=removed, REQUESTER=r.person, AUTHOR=r.person)
    refuse("390", "이 대상과 번호의 것이 아닙니다", [(line, lambda n: "꺼짐 PC4 " + n)], NODE=removed, REQUESTER=r.person, AUTHOR=author)
    shown = []
    def alive_pc(n):
        shown.append(n)
        return f"ONSITE_STOPPED {removed} " + digest(f"onsite-stopped {removed} {n}".encode())[:16]
    block("390", f"ONSITE_SAVED PC5 {removed} inactive-disabled", [(line, alive_pc), (number, lambda n: "PC5 " + n)],
          NODE=removed, REQUESTER=r.person, AUTHOR=author)
    block("390", f"ONSITE_SAVED PC5 {removed} powered-off-physically-isolated", [(line, lambda n: "꺼짐 PC5 " + n), (number, lambda n: "PC5 " + n)],
          NODE=removed, REQUESTER=r.person, AUTHOR=author)
    refuse("392", "중단", NODE=removed, REQUESTER=r.person)
    assert ledger(r) == 0
    wait = (first + timedelta(hours=1, seconds=5) - datetime.now(timezone.utc)).total_seconds()
    assert 0 < wait < 3605
    print("REMOVAL_HOUR_REAL", round(wait), flush=True)
    while wait > 0:
        time.sleep(min(wait, 300))
        wait = (first + timedelta(hours=1, seconds=5) - datetime.now(timezone.utc)).total_seconds()
        print("REMOVAL_WAITING", max(0, round(wait)), flush=True)
    with approval_api(svc), gateway(linux) as api:
        stopped(r, True, 4)
        block("389", "PROBE_SAVED second PC5 " + removed, WHICH="second", NODE=removed)
        out = block("392", "REMOVAL_INPUTS_READY PC5 " + removed, NODE=removed, REQUESTER=r.person)
        given = dict(re.findall(r"^  (\S+|노드 ID)  (\S+)$", out, re.M))
        assert given.pop("노드 ID") == removed and len(given) == 8, given
        document = Path(given["--output"])
        block("49", '"sha256"', WITHDRAW_NODE=removed, **given)
        raw = document.read_bytes()
        doc = json.loads(raw)
        assert doc["purpose"] == "saintvision/device-permanent-failure/v2" and doc["approvalMode"] == "single-operator"
        assert doc["receipt"]["removedNodeId"] == removed and doc["receipt"]["removedSlot"] == "node5" and doc["requester"] == r.person
        out = block("49reg", "documentId", DOCUMENT=document, DBFILE=linux.dsn, **{"--confirm": digest(raw)})
        reg = json.loads(out[out.index("{"):out.rindex("}") + 1])
        assert reg["sha256"] == digest(raw) and ledger(r) == 0
        approve(api, r, reg, raw)
    values = {k: given[k] for k in ("--commits", "--first-probe", "--second-probe", "--onsite-evidence")}
    block("50", "receiptSha256", [(number, lambda n: removed + " " + n)], DOCUMENT=document, **values)
    assert ledger(r) == 1
    with psycopg.connect(r.owner) as db:
        row = db.execute("SELECT removed_node,removed_slot FROM sv_transition.membership_withdrawals WHERE tenant=%s", (r.tenant,)).fetchone()
        live = db.execute("SELECT count(*) FROM inv.node_channels WHERE tenant_id=%s AND enabled", (r.tenant,)).fetchone()[0]
    assert row == (removed, "node5") and live == 4
    refuse("388", "이미 영구 퇴역한 노드입니다", **here)
    assert not info(victim)["State"]["Running"]
    shell.close()
    print("PERMANENT_REMOVAL_FROM_BLOCKS_OK", flush=True)
