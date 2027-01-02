( start || exit
REQUEST='<이번 갱신의 request.json 절대 경로>' BUNDLE='<none 또는 묶음 폴더의 절대 경로>'
SERVICE='<원본 DB의 PGSERVICE>' SERVICE_FILE='<서비스 파일>' PASS_FILE='<암호 파일>'
UNTIL='<NB-152가 낸 NODE_GRANT_UNTIL의 시각>'
filled "$SERVICE"; files "$REQUEST" "$SERVICE_FILE" "$PASS_FILE"; [ "$BUNDLE" = none ] || files "$BUNDLE/batch.json"
KEYS=/etc/saintvision/login-keys/login_keys.py; printf '%s  %s\n' '14f7b602bc20c74ab819ccd55eca6650c9e98503df616f1f4fcea7dfb04724a2' "$KEYS" | sha256sum -c --status || { echo '중단: 로그인 공개키 도구가 없거나 승인된 파일이 아닙니다. NB-198a부터 봅니다. 여기서 멈췄습니다' >&2; exit 2; } # 로그인 공개키
"$PYTHON_BIN" -I -B "$KEYS" "${REPO:?}" need 144 # 로그인 공개키
unset "${!PG@}"; export PGSERVICE="$SERVICE" PGSERVICEFILE="$SERVICE_FILE" PGPASSFILE="$PASS_FILE"
run "$PYTHON_BIN" -I - "$REQUEST" "$BUNDLE" "$UNTIL" <<'PY'
import json, re, sys
import psycopg
from datetime import datetime, timedelta, timezone
def stop(why): raise SystemExit("중단: " + why)
def utc(text): return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)
def show(at): return at.astimezone(timezone(timedelta(hours=9))).strftime("%m-%d %H:%M:%S KST") + at.strftime(" (%m-%d %H:%M:%S UTC)")
try: grant = utc(sys.argv[3]) if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", sys.argv[3]) else None
except ValueError: grant = None
if grant is None: stop("노드 허가의 만료 시각을 적어야 합니다. 실제로 있는 UTC 시각이어야 합니다")
with open(sys.argv[1], "rb") as file: body = json.load(file)["request"]
channels = {node: row["channel"] for node, row in body["nodes"].items()}
if not channels or any(type(c) is not int or c < 1 for c in channels.values()): stop("노드 채널 번호를 읽지 못했습니다")
try:
    with psycopg.connect("", connect_timeout=5, options="-c default_transaction_read_only=on -c search_path=pg_catalog -c statement_timeout=4000") as c:
        found = c.execute("""SELECT c.archive, ARRAY(SELECT m.node_id::text FROM sv_transition.founding_members m WHERE m.operation=o.operation)
            FROM sv_transition.operations o JOIN sv_transition.fleet_foundings f USING (operation, scope)
            JOIN sv_transition.transition_closures c USING (operation)
            WHERE o.scope=%s AND o.phase='complete' AND f.kind IN ('begin','succeed')""", (body["tenant"] + "/" + body["epoch"],)).fetchall()
except psycopg.Error as e: stop(f"창설 기록을 읽지 못했습니다 ({type(e).__name__} {e.sqlstate or ''})")
if len(found) != 1 or not found[0][0] or len(found[0][1]) != 5: stop("끝난 창설 기록이 하나가 아닙니다. 반입하지 말고 총괄에게 알립니다")
founded, members = json.loads(bytes(found[0][0]))["channelVersion"], found[0][1]
if type(founded) is not int or founded < 1: stop("창설 마감의 채널 번호를 읽지 못했습니다")
ours = [channels[n] for n in members if n in channels]
first = len(ours) == 5 and set(ours) == {founded}
if not first and (not ours or min(ours) <= founded): stop(f"요청의 채널 번호 {sorted(ours)}가 창설 마감 번호 {founded}와 맞지 않습니다. 반입하지 말고 총괄에게 알립니다")
print(f"창설 마감의 채널 번호 {founded}, 요청의 채널 번호 {sorted(ours)}")
want, name = (14400, "첫 갱신") if first else (21600, "둘째 이후 갱신")
if body["overlapSeconds"] != want: stop(f"{name}의 겹침은 {want}초여야 하는데 요청은 {body['overlapSeconds']}초입니다. 반입하지 말고 새 요청을 만듭니다")
now, install = datetime.now(timezone.utc), utc(body["expires"])
if now >= install: stop("요청이 끝났습니다. 설치를 시작하지 않습니다")
if now >= grant: stop("노드 허가가 이미 끝났습니다. 갱신을 시작하거나 이어 가지 않고 바로 총괄에게 알립니다")
if sys.argv[2] == "none" and now + timedelta(seconds=want) >= grant: stop("지금 반입하면 마감하기 전에 노드 허가가 끝날 수 있습니다. 반입하지 않고 바로 총괄에게 알립니다")
if sys.argv[2] == "none":
    print("지금 반입하면 마감의 마지막 시각:", show(now + timedelta(seconds=want)))
else:
    with open(sys.argv[2] + "/batch.json", "rb") as file: batch = json.load(file)
    end = utc(batch["overlapExpiresAt"])
    if {row["nodeId"] for row in batch["nodes"]} != set(body["nodes"]): stop("묶음의 노드가 요청과 다릅니다")
    if end - utc(batch["createdAt"]) != timedelta(seconds=want): stop("묶음의 겹침이 요청과 다릅니다. 설치를 시작하지 않습니다")
    if now >= end: stop("겹침이 끝났습니다. 설치를 시작하지 않습니다")
    if end >= grant: stop("마감하기 전에 노드 허가가 끝날 수 있습니다. 설치를 시작하지 않고 바로 총괄에게 알립니다")
    print("마감의 마지막 시각:", show(end), "남은 분", int((end - now).total_seconds() // 60))
    print("마감 목표(30분 앞):", show(end - timedelta(minutes=30)))
print(f"OVERLAP_OK {name} {want}초. 반입에도 --overlap-seconds {want}")
print("설치의 마지막 시각:", show(install), "남은 분", int((install - now).total_seconds() // 60))
print("준비를 만든 뒤에는 끝날 때까지 자리를 비우지 않습니다")
left = grant - now
if left <= timedelta(days=30): print("NODE_GRANT_ENDS_SOON 노드 허가가", show(grant), "에 끝납니다. 남은 날", left.days, "- 이번 갱신을 마친 뒤 바로 총괄에게 알립니다")
else: print("NODE_GRANT_OK 남은 날", left.days)
PY
)
