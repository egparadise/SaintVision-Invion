( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STAGE='<설치 전이면 install, 서버 인증서를 바꾼 뒤면 finalize>'
BATCH='<따로 적어 둔 batch.json의 SHA-256 64자>'
BUNDLE='<이번 묶음 폴더의 절대 경로>'
PREVIOUS='<바로 앞에서 마감한 묶음 폴더의 절대 경로>'
FOUNDING='<승인된 founding.json의 절대 경로>' FOUNDING_SHA='<따로 적어 둔 창설 원문의 SHA-256 64자>'
STATE='<창설 상태 폴더의 절대 경로>'
DRAIN='<install이면 sv-drain의 절대 경로, finalize면 none>'
SLOTS='<install이면 비울 자리. 다섯 대면 all, 아니면 남은 자리를 한 칸씩 띄어서. finalize면 none>'
DBA='<직접 접속할 DBA 계정 이름>'
REASON='<기록에 남길 사유>'
filled "$STAGE" "$DRAIN" "$SLOTS" "$DBA" "$REASON"; files "$BUNDLE/batch.json" "$PREVIOUS/batch.json" "$FOUNDING" "$STATE/private-state.json" /etc/saintvision/stop-permit/worker.dsn
[[ $STAGE = install || $STAGE = finalize ]] && [[ $BATCH =~ ^[0-9a-f]{64}$ && $FOUNDING_SHA =~ ^[0-9a-f]{64}$ ]] && [ "$BUNDLE" != "$PREVIOUS" ] || { echo '중단: STAGE, 해시, 두 묶음 폴더를 확인하세요' >&2; exit 2; }
cd "${REPO:?}"; [ "$(git rev-parse HEAD)" = "${APPROVED_SHA:?}" ] && git diff --quiet HEAD -- tools || { echo '중단: 후보 저장소의 커밋이나 tools가 다릅니다' >&2; exit 2; }
[ "$(sha256sum <"$BUNDLE/batch.json")" = "$BATCH  -" ] || { echo '중단: 묶음의 해시가 적은 값과 다릅니다' >&2; exit 2; }
if [ "$STAGE" = install ]; then
  files "$DRAIN"; [[ $SLOTS =~ ^(all|node[1-5]( node[1-5])*)$ ]] || { echo '중단: SLOTS에는 all이나 node1~node5를 한 칸씩 띄어 적습니다' >&2; exit 2; }
  [ "$(sha256sum <"$DRAIN")" = 'c6005c30984621d336139f20d60adab894ccb6a1416db679a0057d74230a563d  -' ] || { echo '중단: sv-drain이 승인된 판이 아닙니다' >&2; exit 2; }
else [ "$DRAIN $SLOTS" = 'none none' ] || { echo '중단: finalize에서는 DRAIN과 SLOTS에 none을 적습니다' >&2; exit 2; }; fi
set +x +a; unset INV_PROVISION_DSN; askdsn || exit 2; umask 077
# The typed connection stays in this subshell. Only the two commands below receive it.
if [ "$STAGE" = install ]; then read -r -a WHERE <<<"$SLOTS"
  INV_PROVISION_DSN="$INV_PROVISION_DSN" "$PYTHON_BIN" -IB "$DRAIN" out "${WHERE[@]}" </dev/tty || { echo '중단: 자리를 비우지 못해 범위를 만들지 않았습니다. 같은 블록을 다시 붙이거나 sv-drain back으로 되돌립니다' >&2; exit 2; }
fi
INV_PROVISION_DSN="$INV_PROVISION_DSN" "$PYTHON_BIN" -B - "$REPO/tools" "$STAGE" "$BATCH" "$BUNDLE" "$PREVIOUS" "$FOUNDING" "$FOUNDING_SHA" "$STATE" "$DBA" "$REASON" <<'PY'
import hashlib, json, os, subprocess, sys
from pathlib import Path
import psycopg
from psycopg.conninfo import conninfo_to_dict
sys.path.insert(0, sys.argv[1])
from node_transition_approval import secure, unique
from renewal_endpoint import put
tools, stage, batch, bundle, previous, founding, pin, state, dba, reason = sys.argv[1:]
LOGIN, NORMAL, RELAY = "/etc/saintvision/stop-permit/worker.dsn", "/opt/saintvision/normal", Path("/etc/saintvision/renewal-relay")
DSN = os.environ.pop("INV_PROVISION_DSN")
def stop(why): raise SystemExit("중단: " + why)
def digest(raw): return hashlib.sha256(raw).hexdigest()
def read(path): return secure(Path(path)).read_bytes()
def canonical(value): return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
def folder(path):
    if not path.exists(): path.mkdir(mode=0o700)
    if (path.stat().st_uid, path.stat().st_mode & 0o777) != (0, 0o700): stop("root 소유 0700 폴더가 아닙니다: " + str(path))
    return secure(path)
try:
    with psycopg.connect(DSN, connect_timeout=5) as c:
        now, login, db, top = c.execute("SELECT current_user::text, session_user::text, current_database()::text, rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()
except psycopg.Error as e: stop("접속하지 못했습니다 (" + type(e).__name__ + ")")
if not now == login == dba or not top: stop("적은 DBA의 직접 접속이 아닙니다: " + login + " / " + now)
raw, doc = read(Path(bundle) / "batch.json"), read(founding)
if digest(raw) != batch: stop("묶음의 해시가 적은 값과 다릅니다")
if digest(doc) != pin: stop("창설 원문의 해시가 적은 값과 다릅니다")
doc, made = (json.loads(x, object_pairs_hook=unique) for x in (doc, raw))
ids = {s: m["id"] for s, m in sorted(doc["members"].items())}
if len(ids) != 5 or len(set(ids.values())) != 5: stop("창설 원문의 노드가 다섯이 아닙니다")
rows = [r["nodeId"] for r in made["nodes"]]
gone = {s: n for s, n in ids.items() if n not in rows}
if len(rows) < 2 or len(rows) != len(set(rows)) or not set(rows) <= set(ids.values()): stop("묶음의 노드가 창설한 다섯 대의 일부가 아니거나 두 대보다 적습니다")
ids = {s: n for s, n in ids.items() if s not in gone}
if (made["tenantId"], made["recoveryEpoch"]) != (doc["tenant"], doc["epoch"]): stop("묶음의 조직이나 세대가 다릅니다")
worker = conninfo_to_dict(read(LOGIN).decode().strip())
if worker["dbname"] != db: stop("정지 허가 로그인의 DB가 다릅니다")
def scope(node, *more, ok=(0,)):
    got = subprocess.run([sys.executable, "-B", tools + "/provision_renewal_scope.py", "--package", NORMAL, "--state", state, "--previous", previous, "--node", node, "--worker", worker["user"], *more],
                         env=dict(os.environ, INV_PROVISION_DSN=DSN), stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    text = got.stdout.decode().strip()
    if got.returncode not in ok: stop("승인된 명령이 거절했습니다: " + node + " " + text[-300:])
    return json.loads(text)
if gone:
    asked = subprocess.run(["/opt/saintvision/renewal-endpoint", "roster", batch, stage], stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    try: seen = json.loads(asked.stdout, object_pairs_hook=unique) if asked.returncode == 0 else None
    except ValueError: seen = None
    if seen != dict(batch=batch, action=stage, active=sorted(ids.values()), closed=sorted(gone.values())): stop("빠진 노드의 이탈이 마감된 것을 제품이 확인해 주지 않았습니다: " + " ".join(gone))
    print("이탈이 마감된 자리", " ".join(gone))
plans = {}
print("DB", db, "로그인", worker["user"], "단계", stage)
for slot, node in ids.items():
    plan = plans[slot] = scope(node, "--check", ok=(0, 1))
    if plan["publication"] != stage: stop(slot + "의 지금 단계는 " + plan["publication"] + "입니다")
    print(slot, node, "등록 판", plan["channelVersion"], "정책 판", plan["policyVersion"], "이미 있음" if plan["existing"] else "새로 만듦", "진행 중인 작업 있음" if plan["blocked"] else "")
if any(p["blocked"] for p in plans.values()): stop("진행 중인 작업이 있는 노드가 있습니다. 아무것도 만들지 않았습니다")
code = digest(canonical([stage, batch, plans]))[:8]
print("확인 코드:", code, flush=True)
with open("/dev/tty", "r+b", buffering=0) as tty:
    tty.write("위의 줄을 모두 읽었으면 확인 코드를 적으세요: ".encode()); answer = tty.readline().decode().strip()
if answer != code: stop("확인 코드가 다릅니다. 아무것도 만들지 않았습니다")
here = folder(folder(folder(RELAY) / batch) / stage)
for slot, node in ids.items():
    place = folder(folder(here / slot) / "issue"); paper = place / "scope.json"
    scope(node, "--apply", "--receipt", str(paper), "--reason", reason, *(["--confirm", plans[slot]["confirm"]] if plans[slot]["confirm"] else []))
    mine = Path(bundle) / "nodes" / node
    plan = canonical({"node": node, "tenant": doc["tenant"], "epoch": doc["epoch"], "dsn-file": LOGIN, "control-key": state + "/control-key.pem", "control-cert": state + "/control-cert.pem",
                      "ca": state + "/ca.pem", "node-cert": str(mine / ("previous-node-cert.pem" if stage == "install" else "node-cert.pem")), "proposal": str(mine / "rotation.json")})
    for name in ("node-cert", "proposal", "control-key", "control-cert", "ca"): read(json.loads(plan)[name])
    if (place / "plan.json").exists():
        if read(place / "plan.json") != plan: stop("다른 계획이 이미 있습니다. 지우지 말고 확인하세요: " + slot)
    else: put(place / "plan.json", plan)
    print("SCOPE", slot, digest(read(paper)), flush=True)
print("RENEWAL_SCOPES_READY", stage, len(ids))
PY
)
