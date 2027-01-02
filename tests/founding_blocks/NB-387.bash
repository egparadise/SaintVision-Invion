removal() { "${PYTHON_BIN:?NB-T1을 먼저 하세요}" -B - "${NORMAL:?NB-T2를 먼저 하세요}" "${STATE:?}" "$@" 3</dev/tty <<'PY'
import json, os, re, secrets, select, shutil, socket, stat, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID
class Stop(Exception): pass
def need(ok, why):
    if not ok: raise Stop(why)
NORMAL, STATE, action, *given = [Path(a) if n < 2 else a for n, a in enumerate(sys.argv[1:])]
sys.path[:0] = [str(NORMAL / "tools"), str(NORMAL / "deploy/lan")]
import psycopg, traceback
from psycopg.rows import tuple_row
import node_withdrawal_command as command
import node_renewal_survivors as survivors
from node_departure_receipt import read_withdrawals, stamp
from node_device_withdrawal import clock_anchor, observations
from node_transition_approval import NODE, TRUST, digest, secure, unique
from inv.errors import DomainError
from inv.node_channels import ChannelProof, endpoint_parts
need(digest(secure(NORMAL / "tools/lan_pilot.py").read_bytes()) == command.PILOT, "NORMAL이 대조한 정기갱신 패키지가 아닙니다")
need(Path(secure(TRUST / "renewal-package").read_text().strip()) == NORMAL and Path(secure(TRUST / "layout-state").read_text().strip()) == STATE, "NB-T2의 NORMAL이나 STATE가 이 PC3에 적힌 것과 다릅니다")
import lan_pilot as pilot
SITE, HOME = Path("/etc/saintvision"), Path("/etc/saintvision/permanent-removal")
tty = os.fdopen(3, encoding="utf8", errors="replace")
def parse(path): return json.loads(secure(path).read_bytes(), object_pairs_hook=unique)
def ask(text, seconds=600):
    while select.select([tty], [], [], 0)[0]: tty.readline()   # 미리 친 글자는 버림
    print(text, end="", flush=True)
    need(select.select([tty], [], [], seconds)[0], "기다리는 시간이 지났습니다. 이 블록을 다시 붙입니다")
    return tty.readline().strip()
def confirm(what, answer):
    code = f"{secrets.randbelow(9000) + 1000}"
    need(ask(f"{what}\n  {answer}와 번호를 한 칸 띄어 적으세요. 번호 {code}: ") == f"{answer} {code}", "적은 것이 다릅니다. 저장하지 않았습니다")
def keep(folder, name, value):
    """전에 만든 것은 지우지 않고 old로 옮긴다."""
    path = folder / name
    if os.path.lexists(path):
        old = folder / "old"; old.mkdir(mode=0o700, exist_ok=True); os.rename(path, old / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + name))
    raw = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f: f.write(raw); f.flush(); os.fsync(f.fileno())
    return path, digest(raw)
def facts(conn, state, node, commits=None):
    """제품이 서명을 다시 확인한 이탈, 격리 영수증, 지금의 등록만 쓴다."""
    left, chain = command.known_departures(conn, state), read_withdrawals(conn, tenant=state["tenantId"], epoch=state["epoch"])
    need(node not in {r["removedNodeId"] for r in chain}, "이미 영구 퇴역한 노드입니다")
    need(node in left, "마감된 이탈이 없는 노드입니다. NB-41~NB-48을 먼저 마칩니다")
    nodes = parse(SITE / "sv-approval/scope.json"); need((nodes["tenant"], nodes["epoch"]) == (state["tenantId"], state["epoch"]), "자리표의 조직이나 세대가 다릅니다")
    slots = nodes["nodes"]; slot, = [s for s, n in slots.items() if n == node] or [None]
    need(slot is not None, "자리표에 없는 노드입니다")
    version, pin, _, enabled, endpoint = pilot._channel_row(conn, state, pilot.node_by_id(state, node))
    need(not enabled and (version, pin) == (left[node]["revokedVersion"], left[node]["certificate"]), "회수한 뒤 이 노드의 등록이 바뀌었습니다")
    with pilot.runtime(state).transaction(state["tenantId"]) as api:   # 격리 승인 기록은 서버의 계정으로만 읽힌다
        api.row_factory = tuple_row; quarantine = survivors.isolation(api, state["tenantId"], state["epoch"], node, "-")
    need(quarantine["mode"] == "operator", "화면에서 승인받은 격리 영수증이 없어 격리 시각을 증명할 수 없습니다. 시각을 지어 적지 말고 알립니다")
    seen = next(r for r in pilot.node_status_rows(state) if r["nodeId"] == node)["node"]
    need(seen and seen["status"] == "quarantined", "지금 격리된 상태가 아닙니다")
    at = quarantine["receipt"]["recordedAt"]; need(seen["heartbeat_at"] <= stamp(at), "격리한 뒤에 이 노드의 신호가 있었습니다")
    found = dict(tenant=state["tenantId"], epoch=state["epoch"], node=node, slot=slot, certificate=pin, channelVersion=version, endpoint=endpoint,
                 isolatedAt=at, quarantineReceipt=quarantine["receipt"]["receiptId"], departure=left[node]["approvalSha256"])
    if commits is None: return found, None, None
    fleet = command.checkpoint(conn, pilot, STATE, state, commits)
    segment = [r for r in chain if r["originalCommitSha256"] == fleet.origin]
    want = set(fleet.versions) - set(left) | {r["removedNodeId"] for r in segment} | {node}
    roster = {s: n for s, n in sorted(slots.items()) if n in want}
    need(set(roster.values()) == want, "자리표가 지금 묶음의 노드와 다릅니다")
    command.check_roster(pilot, state, fleet, chain, left)
    command.check_target(conn, pilot, state, roster, node, version, pin, fleet, segment, left)
    return found, roster, [n for n in fleet.versions if n not in left and n != node]
def connected(work):
    with pilot.exclusive_file(STATE / "leaf-rotation.lock"):
        state = pilot.load(STATE)
        with psycopg.connect(state["adminDSN"], connect_timeout=5) as conn:
            try:
                conn.execute("SET LOCAL lock_timeout='5s'"); conn.execute("SET LOCAL TimeZone='UTC'"); conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (state["tenantId"],))
                return work(conn, state)
            finally: conn.rollback()   # 남기는 것이 없다
def chosen(node):
    need(NODE.fullmatch(node or ""), "노드 ID의 형식이 다릅니다"); folder = secure(HOME / node)
    return folder, parse(folder / "target.json")
def same(conn, state, folder, target):
    found, roster, others = facts(conn, state, target["node"], folder / "commits")
    need(found == {k: target[k] for k in found} and roster == parse(folder / "roster.json"), "NB-388 뒤에 이탈, 격리, 등록이나 묶음이 바뀌었습니다. NB-388부터 다시 합니다")
    return others
def record(target, conn, **more):
    return dict(tenant=target["tenant"], epoch=target["epoch"], node=target["node"], certificate=target["certificate"], channelVersion=target["channelVersion"], utc=clock_anchor(conn)["utc"], **more)
def proof(target, node, version, endpoint, pin): return ChannelProof(target["tenant"], node, target["epoch"], version, endpoint, pin)
def answers(client, where):
    nonce = secrets.token_hex(32)
    try: reply = client.probe(where, {"nonce": nonce})
    except DomainError as e: return e.code
    need((reply["tenantId"], reply["nodeId"], reply["recoveryEpoch"], reply["nonce"]) == (where.tenant_id, where.node_id, where.recovery_epoch, nonce), "답한 노드가 물은 노드가 아닙니다")
    return True

def target():
    pc, node, seen, commits = given
    need(re.fullmatch("PC[1-5]", pc) and NODE.fullmatch(node), "PC 번호나 노드 ID의 형식이 다릅니다"); need(pc != "PC3", "PC3의 자리에는 쓰지 않습니다")
    def work(conn, state):
        batch = pilot._load_batch_journal(STATE)["batchDigest"]; home = HOME / node
        places = [SITE / "s14-files" / batch / "commits", SITE / "renewal-relay" / batch / "commits"]
        source = Path(commits) if commits != "auto" else next((p for p in places if p.is_dir()), None)
        need(source is not None, "이 묶음의 전환 영수증 폴더가 없습니다")
        found, _, _ = facts(conn, state, node)
        need(found["slot"] == "node" + pc[2], f"적은 PC 번호와 노드 ID가 서로 다른 PC입니다. 이 노드는 {found['slot']} 자리입니다")
        HOME.mkdir(mode=0o700, exist_ok=True); secure(HOME); home.mkdir(mode=0o700, exist_ok=True); secure(home)
        need(not any(os.path.lexists(home / n) for n in ("first-probe.json", "second-probe.json", "onsite-evidence.json")) or os.path.lexists(home / "target.json"), "만들다 만 폴더입니다. 지우지 말고 알립니다")
        if os.path.lexists(home / "commits"): (home / "old").mkdir(mode=0o700, exist_ok=True); os.rename(home / "commits", home / "old" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + "commits"))
        (home / "commits").mkdir(mode=0o700)
        for name in pilot._batch_material(Path(pilot._load_batch_journal(STATE)["bundlePath"]))[2]:
            keep(home / "commits", name + ".json", secure(source / (name + ".json")).read_bytes())
        found, roster, _ = facts(conn, state, node, home / "commits")
        print(f"되돌릴 수 없는 퇴역의 대상\n  PC: {pc}   자리: {found['slot']}   노드 ID: {node}\n  현장에서 본 장비: {seen}\n  격리 시각: {found['isolatedAt']}   회수한 등록 번호: {found['channelVersion']}", flush=True)
        confirm("대상 PC를 직접 보고 왔을 때만 적습니다.", pc)
        keep(home, "roster.json", roster)
        for n in ("first-probe.json", "second-probe.json", "onsite-evidence.json"):
            if os.path.lexists(home / n): (home / "old").mkdir(mode=0o700, exist_ok=True); os.rename(home / n, home / "old" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + n))
        _, pin = keep(home, "target.json", dict(found, pc=pc, seen=seen))
        print("REMOVAL_TARGET", pc, found["slot"], node, pin)
    connected(work)

def probe():
    which, node = given; need(which in ("first", "second"), "first나 second를 적습니다"); folder, t = chosen(node)
    def work(conn, state):
        others = same(conn, state, folder, t)
        if which == "second":
            began = parse(folder / "first-probe.json"); need(all(began[k] == t[k] for k in ("node", "certificate", "channelVersion")), "첫 확인이 다른 대상의 것입니다")
            left = stamp(began["utc"]) + timedelta(hours=1) - stamp(clock_anchor(conn)["utc"])
            need(left <= timedelta(0), f"첫 확인에서 한 시간이 지나지 않았습니다. {int(left.total_seconds() // 60) + 1}분 뒤에 다시 붙입니다")
        else: need(not os.path.lexists(folder / "second-probe.json"), "둘째 확인까지 끝났습니다. 처음부터 다시 하려면 NB-388부터 합니다")
        client = pilot.NodeTLSClient(**pilot.tls(STATE)); host, port = endpoint_parts(t["endpoint"])
        def alive():
            rows = [(n, pilot._channel_row(conn, state, pilot.node_by_id(state, n))) for n in others]
            return sum(answers(client, proof(t, n, r[0], r[4], r[1])) is True for n, r in rows if r[3])
        before = alive(); need(before, "남은 노드가 하나도 답하지 않습니다. PC3의 네트워크나 인증서 문제일 수 있어 대상이 꺼졌다고 적지 않습니다")
        got = answers(client, proof(t, t["node"], t["channelVersion"], t["endpoint"], t["certificate"]))
        need(got is not True, "대상이 인증된 답을 했습니다. 살아 있는 PC입니다. 퇴역을 멈추고 알립니다")
        need(got == "NODE-0030", "대상의 주소에서 다른 인증서나 다른 서버가 답했습니다. 꺼졌다고 적지 않습니다")
        try:
            with socket.create_connection((host, port), timeout=5): open_port = True
        except OSError: open_port = False
        need(not open_port, "대상의 주소와 포트에서 무언가가 연결을 받습니다. 꺼졌다고 적지 않습니다")
        after = alive(); need(after, "확인하는 동안 남은 노드의 답이 끊겼습니다. 네트워크를 고친 뒤 다시 합니다")
        value = record(t, conn, result="no-authenticated-response"); _, pin = keep(folder, which + "-probe.json", value)
        print(f"PROBE_SAVED {which} {t['pc']} {t['node']} 남은 노드 응답 {before}/{len(others)}, {after}/{len(others)} 시각 {value['utc']} {pin}")
        if which == "first": print("둘째 확인은 이 시각부터 한 시간이 지난 뒤입니다:", (stamp(value["utc"]) + timedelta(hours=1)).isoformat())
    connected(work)

def onsite():
    node, requester, author = given; folder, t = chosen(node)
    need(all(str(UUID(v)) == v for v in (requester, author)), "UUID의 형식이 다릅니다"); need(author != requester, "현장을 본 사람은 요청자와 다른 사람이어야 합니다")
    connected(lambda conn, state: same(conn, state, folder, t))
    code = f"{secrets.randbelow(90000000) + 10000000}"
    print(f"현장 확인. 대상 {t['pc']} ({t['slot']})\n  본 사람이 {t['pc']} 앞으로 갑니다. 먼저 랜선을 뽑습니다. 무선도 끕니다.\n  켜지지 않는 PC: 전원을 뽑고 장비를 치운 뒤 돌아와 적습니다.\n      꺼짐 {t['pc']} {code}\n  아직 켜지는 PC: 그 PC에서 NB-398을 붙이고 이 번호를 넣습니다. 나온 줄을 옮겨 적습니다.\n      번호 {code}", flush=True)
    said = ask("60분 안에 돌아와 한 줄을 적으세요: ", 3600)
    answer = digest(f"onsite-stopped {t['node']} {code}".encode())[:16]
    kinds = {f"꺼짐 {t['pc']} {code}": "powered-off-physically-isolated", f"ONSITE_STOPPED {t['node']} {answer}": "inactive-disabled"}
    need(said in kinds, "적은 줄이 이 대상과 번호의 것이 아닙니다. 저장하지 않았습니다"); boot = kinds[said]
    words = {"powered-off-physically-isolated": "전원을 뽑고 장비를 치웠습니다", "inactive-disabled": "정지를 확인하고 랜선을 뽑아 두었습니다"}[boot]
    confirm(f"본 사람이 직접 적습니다. {t['pc']}는 고장 난 장비이고, {words}.", t["pc"])
    def work(conn, state):
        same(conn, state, folder, t)
        _, pin = keep(folder, "onsite-evidence.json", record(t, conn, result="hardware-failure", author=author, hostBoot=boot, physicalOrNetworkIsolationConfirmed=True, stopConfirmation=command.STOPPED[boot]))
        print("ONSITE_SAVED", t["pc"], t["node"], boot, pin)
    connected(work)

def ready():
    node, requester = given; folder, t = chosen(node); need(str(UUID(requester)) == requester, "요청자 UUID의 형식이 다릅니다")
    def work(conn, state):
        same(conn, state, folder, t)
        need(conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (t["tenant"],)).fetchone() == (True,), "배정이 닫혀 있지 않습니다")
        names = dict(firstProbe="first-probe.json", secondProbe="second-probe.json", onsiteEvidence="onsite-evidence.json")
        records = {k: command.read(folder / n) for k, n in names.items()}; now = stamp(clock_anchor(conn)["utc"])
        doc = dict(t, requester=requester, receipt=dict(removedNodeId=node), **{k: digest(v) for k, v in records.items()})
        command.check_stop(records); observations(doc, records, now)
        until = stamp(json.loads(records["secondProbe"])["utc"]) + command.VALID_FOR; left = int((until - now).total_seconds())
        need(left > 660, f"기록까지 {left}초만 남았습니다. 등록 뒤 10분을 기다릴 수 없습니다. NB-389의 second부터 다시 합니다")
        for name, value in (("노드 ID", node), ("--commits", folder / "commits"), ("--roster", folder / "roster.json"), ("--requester", requester), ("--isolated-at", t["isolatedAt"]),
                            ("--first-probe", folder / "first-probe.json"), ("--second-probe", folder / "second-probe.json"), ("--onsite-evidence", folder / "onsite-evidence.json"),
                            ("--output", folder / ("document-" + now.strftime("%Y%m%dT%H%M%SZ") + ".json"))): print(f"  {name}  {value}")
        print("REMOVAL_INPUTS_READY", t["pc"], node, "끝나야 하는 시각", until.isoformat(), "남은 초", left)
    connected(work)
if __name__ == "__main__":
    try: dict(target=target, probe=probe, onsite=onsite, ready=ready)[action]()
    except Stop as e: raise SystemExit("중단: " + str(e)) from None
    except DomainError as e: raise SystemExit("중단: 제품이 거절했습니다 " + e.code) from None
    except psycopg.Error as e: raise SystemExit("중단: DB를 읽지 못했습니다 (" + type(e).__name__ + ", " + [f.name for f in traceback.extract_tb(e.__traceback__) if "psycopg" not in f.filename][-1] + ")") from None
    except Exception as e: raise SystemExit("중단: 제품의 확인을 통과하지 못했습니다" + command.reason(e)) from None
PY
}
declare -F removal >/dev/null && [ "$(id -u)" = 0 ] && echo REMOVAL_TOOL_READY || echo '중단: PC3의 root 창에서 다시 붙입니다' >&2
