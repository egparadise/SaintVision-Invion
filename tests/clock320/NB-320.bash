( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: PC3 root에서 시작하세요' >&2; exit 2; }
"${PYTHON_BIN:?}" -I -B - "${REPO:?}" 3</dev/tty <<'PY' || { echo '중단: 네 대 시각을 확인하지 못했습니다. 갱신을 시작하지 않습니다' >&2; exit 3; }
import fcntl, json, os, secrets, select, stat, sys, time
from pathlib import Path
repo = Path(sys.argv[1])
sys.path[:0] = [str(repo / p) for p in ("tools", "deploy/lan", "services/control-plane/src")]
from build_normal_renewal_pilot import RESULT
from node_renewal_survivors import history, validate_inventory
from node_transition_approval import NODE, TRUST, digest, require, secure, unique

slots = ["node" + str(i) for i in range(1, 6)]
def roster(conn, pilot, path, state, scope):
    tenant, epoch = state["tenantId"], state["epoch"]
    nodes = scope["nodes"]
    require((tenant, epoch) == (scope["tenant"], scope["epoch"]) and sorted(nodes) == slots
            and len(set(nodes.values())) == 5 and all(NODE.fullmatch(v) for v in nodes.values()), "scope")
    records = history(conn, state)
    require(len(records) == 1, "one departure required")
    node, (doc, approval, archive) = next(iter(records.items()))
    require(archive is not None and doc["removedNodeId"] == node, "closure required")
    active = set(validate_inventory(conn, pilot, path, state, records))
    rows = list(pilot.configured_nodes(state))
    live = conn.execute("SELECT node_id FROM inv.node_channels WHERE tenant_id=%s AND recovery_epoch=%s AND enabled",
                        (tenant, epoch)).fetchall()
    require(len(rows) == 5 and {r["nodeId"] for r in rows} == set(nodes.values()) and {r["nodeId"] for r in rows if r.get("credentialRevoked")} == {node}
            and len(active) == len(live) == 4 and active == {r[0] for r in live}
            and active == set(nodes.values()) - {node} and node in nodes.values(), "live membership")
    gone = next(s for s in slots if nodes[s] == node)
    return gone, node, [nodes[s] for s in slots], (tenant, epoch, approval, digest(pilot._canonical_json(archive)))

def current():
    root = secure(Path(secure(TRUST / "renewal-package").read_text("utf8").strip()))
    script = secure(root / "tools/lan_pilot.py")
    require(digest(script.read_bytes()) == RESULT, "pilot")
    sys.path.insert(0, str(script.parent))
    import lan_pilot as pilot
    require(Path(pilot.__file__) == script, "pilot path")
    path = secure(Path(secure(TRUST / "layout-state").read_text("utf8").strip()))
    mutex = secure(path / "leaf-rotation.lock.mutex")
    with mutex.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        info = os.fstat(lock.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and os.path.samestat(info, mutex.lstat()), "mutex")
        require(not os.path.lexists(path / "leaf-rotation.lock"), "pending rotation")
        scope = json.loads(secure(Path("/etc/saintvision/sv-approval/scope.json")).read_bytes(), object_pairs_hook=unique)
        state = pilot.load(path)
        with pilot.psycopg.connect(state["adminDSN"], connect_timeout=5) as conn:
            try:
                return roster(conn, pilot, path, state, scope)
            finally:
                conn.rollback()

def run(tty):
    before = current()
    gone, node, nodes, _ = before
    print("이탈 마감 1건", gone, node, "남은 네 자리", *(s for s in slots if s != gone), flush=True)
    print("이탈 사고 기록의 노드 ID를 입력하세요. 다르면 중단합니다.", flush=True)
    require(tty.readline().rstrip("\n") == node, "incident")
    nonce = secrets.token_hex(16)
    text = " ".join([gone, node, nonce, *nodes])
    token = digest(text.encode("ascii"))[:32]
    start = time.monotonic()
    print("CLOCK_ROSTER", gone, node, nonce, token, flush=True)
    print("PC5의 CLOCK_RETURN 한 줄을 5분 안에 입력하세요.", flush=True)
    require(select.select([tty], [], [], 300)[0], "timeout")
    answer = tty.readline().rstrip("\n")
    expected = digest(("checked " + text).encode("ascii"))[:32]
    require(answer == "CLOCK_RETURN " + expected, "reply")
    require(before == current() and time.monotonic() - start <= 300, "changed")
    print("CLOCK_OK 4", gone, node)
try:
    with os.fdopen(3, encoding="utf8") as tty:
        run(tty)
except Exception as exc:
    raise SystemExit("중단: 이탈 마감 한 건, 현재 명단, 사고 기록과 두 화면의 응답을 확인하세요. " + type(exc).__name__)
PY
echo '종료 코드 0'
)
