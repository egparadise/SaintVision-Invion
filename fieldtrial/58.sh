( start || exit
SERVICE='<원본 DB의 PGSERVICE>' SERVICE_FILE='<서비스 파일>' PASS_FILE='<암호 파일>'
OWNER='<승인된 운영자 역할>' IMAGE='<sha256:으로 시작하는 원본 PG16 이미지 ID>'
TENANT='<조직 UUID>' USER_ID='<수행한 사람의 사용자 번호 usr_>' KNOWN='none'
filled "$SERVICE" "$OWNER" "$IMAGE" "$TENANT" "$USER_ID" "$KNOWN"; files "$SERVICE_FILE" "$PASS_FILE"; tooldir '<승인 SHA 복원 도구 체크아웃 폴더>' "${REPO:?}"
[ -z "$(git status --porcelain --untracked-files=all || echo x)" ] || { echo '중단: 도구 폴더에 바뀐 파일이 있습니다' >&2; exit 2; }
echo '{{C19_RECOVERY_DRILL_SHA256}}  tools/recovery_drill.py' | sha256sum -c
unset "${!PG@}" "${!INV_@}"; export PGSERVICEFILE="$SERVICE_FILE" PGPASSFILE="$PASS_FILE"
ask() { PGSERVICE="$SERVICE" psql -X -qAt -v ON_ERROR_STOP=1 -v owner="$OWNER" -v tenant="$TENANT" -v person="$USER_ID"; }
[ "$(docker image inspect -f '{{.Id}}' "$IMAGE")" = "$IMAGE" ] || { echo '중단: 이미지 ID가 다릅니다' >&2; exit 2; }
DB="$(ask <<'SQL'
SELECT current_database() WHERE current_user='postgres' AND NOT pg_is_in_recovery()
 AND EXISTS (SELECT FROM public.alembic_version WHERE version_num='0091_single_operator_approval')
 AND EXISTS (SELECT FROM sv_transition.installation_authority WHERE ledger_operator=:'owner')
 AND EXISTS (SELECT FROM public.users WHERE tenant_id::text=:'tenant' AND user_id=:'person' AND status='active')
SQL
)"
[ -n "$DB" ] || { echo '중단: DB, 원장 운영자, 조직, 수행자 가운데 맞지 않는 것이 있습니다' >&2; exit 2; }
latest() { ask <<'SQL'
SELECT drill_id, outcome, CASE WHEN met_targets AND integrity_verified AND fencing_verified THEN 'ok' ELSE 'not_met' END
 FROM public.recovery_drills WHERE tenant_id::text=:'tenant' AND scope='database' AND performed_at>now()-interval '1 day' ORDER BY performed_at DESC LIMIT 1
SQL
}
last="$(latest)"; [[ $last != *'|passed|ok' ]] || { echo "DRILL_ALREADY_RECORDED $last"; exit 0; }
[[ -z $last || ${last%%|*} = "$KNOWN" ]] || { echo "DRILL_NOT_PASSED $last"; echo '중단: 하루 안에 통과하지 못한 기록이 있습니다. 다시 하지 말고 보고하세요' >&2; exit 2; }
need="$(ask <<<'SELECT pg_database_size(current_database())*3')"; free="$(df -PB1 "$(docker info -f '{{.DockerRootDir}}')" | awk 'NR==2{print $4}')"
[ "$free" -gt "$need" ] || { echo "중단: 디스크가 모자랍니다. 필요 $need, 남음 $free" >&2; exit 2; }
sure '예행이 통과하면 복구 훈련 결과를 이 DB에 한 줄 기록합니다. 업무 쓰기가 멈춰 있어야 합니다.' "$DB" '16단계 S12 수집 전 복구 훈련' true
BOX="recovery-rehearsal-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"; SECRET="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
trap 'rc=$?; trap "" INT TERM HUP; docker rm -f -v "$BOX" >/dev/null 2>&1 || { echo "확인: 일회용 서버 $BOX 를 지우지 못했습니다"; [ $rc != 0 ] || rc=3; }; echo "종료 코드 $rc"; exit $rc' EXIT; trap 'exit 130' INT TERM HUP
POSTGRES_PASSWORD="$SECRET" docker run -d --pull=never --name "$BOX" -e POSTGRES_PASSWORD -p 127.0.0.1::5432 "$IMAGE" >/dev/null
for i in $(seq 60); do docker exec "$BOX" pg_isready -q -h 127.0.0.1 -U postgres && break; sleep 1; done; PORT="$(docker port "$BOX" 5432/tcp)"; PORT="${PORT##*:}"
PGSERVICE="$SERVICE" pg_dumpall --roles-only --no-role-passwords -l "$DB" | grep -vx 'CREATE ROLE postgres;' | docker exec -i "$BOX" psql -X -q -v ON_ERROR_STOP=1 -U postgres -d postgres >/dev/null
OUT="$(mktemp -d "${PRIVATE:?}/drill.XXXXXX")"
drill() { local name="$1" rc=0; shift; (umask 077; INV_RECOVERY_SOURCE_DSN="service=$SERVICE" INV_RECOVERY_ADMIN_DSN="host=127.0.0.1 port=$PORT user=postgres password=$SECRET dbname=postgres" "$PYTHON_BIN" tools/recovery_drill.py --json --definer-profile transition --transition-operator "$OWNER" "$@" >"$OUT/$name") || rc=$?; echo "저장: $OUT/$name"
  "$PYTHON_BIN" -I -c 'import json, sys
r = json.load(open(sys.argv[1], encoding="utf-8")); a = r.get("acceptance") or {}
bad = [k for k in ("integrityVerified", "fencingVerified", "privilegesRestored", "authorisationRestored", "transitionRebound", "definerFunctionsSafe", "serviceResumed") if r.get(k) is not True]
rpo, rto = r.get("measuredRpoSeconds"), r.get("measuredRtoSeconds")
ok = sys.argv[2] == "0" and a.get("passed") is True and not bad and None not in (rpo, rto) and rpo <= 900 and rto <= 3600
print("DRILL_OK" if ok else "DRILL_FAIL", "rpo=%s rto=%s recorded=%s" % (rpo, rto, r.get("drillId")))
if not ok: print("이유:", sys.argv[2], r.get("error"), bad, *(r.get(k) for k in ("tablesWithDifferentCounts", "tablesWithDifferentContent", "authorisationChanged", "rehearsalCleanupProblems")))
raise SystemExit(0 if ok else 1)' "$OUT/$name" "$rc"; }
echo '예행(기록하지 않음)'; drill rehearsal.json
echo '기록'; rc=0; drill recorded.json --tenant "$TENANT" --user "$USER_ID" || rc=$?
row="$(latest)"; [ "$row" != "$last" ] || row=''; echo "운영 DB의 이번 기록: ${row:-없음}"; [ $rc = 0 ] || exit 1
id="$("$PYTHON_BIN" -I -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["drillId"])' "$OUT/recorded.json")"
[ "$row" = "$id|passed|ok" ] || { echo "중단: 결과 파일의 번호나 판정이 운영 DB의 기록과 다릅니다: $id" >&2; exit 1; }
echo "DRILL_RECORDED $id"; sha256sum "$OUT"/*.json
)
