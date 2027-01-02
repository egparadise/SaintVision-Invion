( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<check 또는 up>'
PROJECT='<새 Compose 프로젝트 이름>'
OUT='<새로 만들 자료 폴더의 절대 경로. 부모는 root 소유 0700>'
PG_IMAGE_ID='<승인된 postgres:16-alpine 이미지의 sha256: ID>'
MINIO_IMAGE='<승인된 저장소 이미지. 저장소@sha256:64자>'
NGINX_IMAGE_ID='<승인된 nginx 이미지의 sha256: ID. 적재됐는지만 봄>'
PG_VOLUME='<새 DB 볼륨 이름>'
MINIO_VOLUME='<새 저장소 볼륨 이름>'
API_VOLUME='<S4에서 만들 API 설정 볼륨 이름>'
WORKER_VOLUME='<S4에서 만들 worker 설정 볼륨 이름>'
[[ $STEP =~ ^(check|up)$ && $PROJECT =~ ^[a-z0-9][a-z0-9_-]{2,60}$ && $PG_IMAGE_ID =~ ^sha256:[0-9a-f]{64}$ && $NGINX_IMAGE_ID =~ ^sha256:[0-9a-f]{64}$ && $MINIO_IMAGE =~ ^[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}$ && $OUT = /* ]] || { echo '중단: 값의 형식을 고치세요' >&2; exit 2; }
for v in "$PG_VOLUME" "$MINIO_VOLUME" "$API_VOLUME" "$WORKER_VOLUME" "$WORKER_VOLUME-observer"; do [[ $v =~ ^[a-z][a-z0-9_-]{2,90}$ ]] || { echo '중단: 볼륨 이름을 고치세요' >&2; exit 2; }; done
[ "$(printf '%s\n' "$PG_VOLUME" "$MINIO_VOLUME" "$API_VOLUME" "$WORKER_VOLUME" "$WORKER_VOLUME-observer" | sort -u | wc -l)" = 5 ] || { echo '중단: 볼륨 이름이 겹칩니다' >&2; exit 2; }
cd "${REPO:?}"; [ "$(git rev-parse HEAD)" = "${APPROVED_SHA:?}" ] && git diff --quiet HEAD -- docker-compose.prod.yml || { echo '중단: 승인된 배포 파일이 아닙니다' >&2; exit 2; }
OLD=/var/lib/sv-old-stack/record; files "$OLD"; EPOCH="$(sed -n 's/^MARK|[^ ]* //p' "$OLD")"; [[ $EPOCH =~ ^[0-9a-f-]{36}$ ]] || { echo '중단: NB-230의 기록에서 복구 세대를 읽지 못했습니다' >&2; exit 2; }
for id in $(head -7 "$OLD" | cut -d'|' -f1); do [ "$(docker inspect --type container --format '{{.State.Running}}' "$id")" = false ] || [ "$id" = "$(sed -n 7p "$OLD" | cut -d'|' -f1)" ] || { echo '중단: 옛 서버가 아직 켜져 있습니다. NB-230부터 봅니다' >&2; exit 3; }; done
id_of() { docker image inspect --format '{{.Id}}' "$1" 2>/dev/null || echo none; }
[ "$(id_of postgres:16-alpine)" = "$PG_IMAGE_ID" ] || { echo '중단: postgres:16-alpine이 승인된 이미지가 아니거나 없습니다' >&2; exit 2; }
MINIO_ID="$(id_of "$MINIO_IMAGE")"; [ "$MINIO_ID" != none ] && [ "$(id_of "$NGINX_IMAGE_ID")" = "$NGINX_IMAGE_ID" ] || { echo '중단: 저장소나 nginx의 승인된 이미지가 이 PC에 없습니다' >&2; exit 2; }
ENV="$OUT/server.env"; MINE="saintvision.new-data=$(printf '%s %s %s' "$PROJECT" "$EPOCH" "$OUT" | sha256sum | cut -c1-40)"
some() { local l; l="$(docker "$@")" || { echo '중단: Docker를 읽지 못했습니다' >&2; exit 2; }; [ -n "$l" ]; }
ours() { some volume ls -q --filter "name=^$1\$" --filter "label=$MINE"; }
there() { some volume ls -q --filter "name=^$1\$"; }
box() { some ps -aq --filter "name=^/saintvision-$1\$"; }
same() { readenv "$ENV" PROJECT OUT ENV MINE PG_IMAGE_ID MINIO_ID MINIO_IMAGE PG_VOLUME MINIO_VOLUME API_VOLUME WORKER_VOLUME EPOCH
  [ "$INV_RELEASE_COMPOSE_PROJECT $INV_RECOVERY_EPOCH $INV_MINIO_IMAGE $INV_POSTGRES_VOLUME $INV_MINIO_VOLUME $INV_CONFIG_VOLUME $INV_WORKER_CONFIG_VOLUME" = "$PROJECT $EPOCH $MINIO_IMAGE $PG_VOLUME $MINIO_VOLUME $API_VOLUME $WORKER_VOLUME" ] || { echo '중단: 앞에서 만든 환경 파일과 지금 값이 다릅니다' >&2; exit 3; }; }
at() { local m; m="$(docker volume inspect --format '{{.Mountpoint}}' "$1")" && m="$(stat -c %d:%i -- "$m")" && echo "$1|$m" || { echo "중단: 볼륨을 읽지 못했습니다: $1" >&2; return 2; }; }
kept() { local v c; [ ! -e "$OUT/volumes-made" ] || for v in "$PG_VOLUME" "$MINIO_VOLUME"; do ours "$v" && grep -qxF -- "$(at "$v")" "$OUT/volumes-made" || { echo "중단: 앞에서 만든 볼륨이 없어졌거나 바뀌었습니다: $v. 새로 만들지 않습니다. 그대로 두고 알립니다" >&2; exit 3; }; done # 만든 것이 사라졌으면 빈 것으로 다시 만들지 않음
  [ ! -e "$OUT/data-services.json" ] || { c="$("$PYTHON_BIN" -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print("\n".join(n+" "+d[n]["container"]+" "+d[n]["volume"] for n in ("postgres","minio")))' "$OUT/data-services.json")"
    while read -r n id v; do [ "$(docker inspect --type container --format '{{.Id}} {{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{end}}{{end}}' "saintvision-$n" 2>/dev/null)" = "$id $v" ] || { echo "중단: 앞에서 켠 컨테이너가 없어졌거나 바뀌었습니다: saintvision-$n. 새로 만들지 않습니다. 그대로 두고 알립니다" >&2; exit 3; }; done <<<"$c"; }; }
if [ ! -e "$ENV" ]; then
  [ ! -e "$OUT" ] && [ ! -L "$OUT" ] && [ "$(stat -c '%u:%a' -- "$(dirname -- "$OUT")")" = 0:700 ] || { echo '중단: OUT은 아직 없어야 하고 부모는 root 소유 0700이어야 합니다' >&2; exit 2; }
  for v in "$PG_VOLUME" "$MINIO_VOLUME" "$API_VOLUME" "$WORKER_VOLUME" "$WORKER_VOLUME-observer"; do ! there "$v" || { echo "중단: 이미 있는 볼륨입니다: $v" >&2; exit 2; }; done
  for n in postgres minio control-plane worker observer web; do ! box "$n" || { echo "중단: 이미 있는 컨테이너입니다: saintvision-$n" >&2; exit 2; }; done
  P="$(ss -Hltn | awk '{print $4}')"; [ -n "$P" ] || { echo '중단: 쓰는 포트를 읽지 못했습니다' >&2; exit 2; }
  for p in 5432 9000 9001; do ! grep -q ":$p\$" <<<"$P" || { echo "중단: 포트 $p를 다른 프로그램이 쓰고 있습니다" >&2; exit 3; }; done
fi
if [ "$STEP" = check ]; then [ ! -e "$ENV" ] || { same; kept; echo '앞에서 만들던 자료가 있습니다. 같은 값으로 up을 다시 붙입니다'; exit 0; }; echo 'NEW_DATA_CAN_START'; exit 0; fi
if [ ! -e "$ENV" ]; then
  T="$(mktemp -d "$(dirname -- "$OUT")/.new-data.XXXXXX")"
  "$PYTHON_BIN" -I -B - "$T" "$PROJECT" "$EPOCH" "$MINIO_IMAGE" "$PG_VOLUME" "$MINIO_VOLUME" "$API_VOLUME" "$WORKER_VOLUME" <<'PY'
import os, secrets, sys
from pathlib import Path
home, project, epoch, minio, pg_volume, minio_volume, api, worker = sys.argv[1:]
owner, runtime, business, root = (secrets.token_hex(32) for _ in range(4))
at = "@postgres:5432/saintvision"
runtime_dsn = "postgresql://sv_runtime:" + runtime + at
rows = dict(INV_RELEASE_COMPOSE_PROJECT=project, INV_RECOVERY_EPOCH=epoch, POSTGRES_PASSWORD=owner, INV_RUNTIME_DSN=runtime_dsn,
            INV_BUSINESS_DSN="postgresql+psycopg://sv_business:" + business + at, INV_MINIO_IMAGE=minio, MINIO_ROOT_USER="sv-root-" + secrets.token_hex(6),
            MINIO_ROOT_PASSWORD=root, INV_POSTGRES_VOLUME=pg_volume, INV_MINIO_VOLUME=minio_volume, INV_CONFIG_VOLUME=api, INV_WORKER_CONFIG_VOLUME=worker,
            SAINTVISION_DEV_CERT_DIR="/nonexistent/web-not-used", INV_WEB_AUTH_CONFIG="/nonexistent/web-not-used")
for name, text in (("server.env", "".join(k + "=" + v + "\n" for k, v in rows.items())), ("runtime.dsn", runtime_dsn + "\n")):
    with os.fdopen(os.open(Path(home) / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
        out.write(text); out.flush(); os.fsync(out.fileno())
PY
  sync -- "$T"; mv -nT -- "$T" "$OUT"; [ ! -e "$T" ] && [ -f "$ENV" ] || { echo '중단: 자료 폴더를 놓지 못했습니다' >&2; exit 2; }; sync -- "$(dirname -- "$OUT")"
else echo '앞에서 만든 자료로 이어 갑니다'; fi
same; kept
for v in "$PG_VOLUME" "$MINIO_VOLUME"; do ours "$v" || { ! there "$v" || { echo "중단: 이 작업이 만들지 않은 볼륨입니다: $v" >&2; exit 3; }; docker volume create --label "$MINE" "$v" >/dev/null; }; done
if [ ! -e "$OUT/volumes-made" ]; then T="$(mktemp "$OUT/.volumes.XXXXXX")"; { at "$PG_VOLUME"; at "$MINIO_VOLUME"; } >"$T"; sync -- "$T"; mv -nT -- "$T" "$OUT/volumes-made"; [ ! -e "$T" ] || exit 2; sync -- "$OUT"; fi
C=(docker compose --project-name "$PROJECT" -f docker-compose.prod.yml); "${C[@]}" config --quiet
"${C[@]}" up -d --no-build --pull=never --no-deps --wait --wait-timeout 90 postgres minio || { echo '중단: 켜지 못했습니다. 지우지 말고 까닭을 본 뒤 같은 값으로 다시 붙입니다' >&2; exit 3; }
for i in $(seq 30); do ! curl -fsS -o /dev/null --max-time 3 http://127.0.0.1:9000/minio/health/live 2>/dev/null || { UP=1; break; }; sleep 1; done; [ "${UP-}" = 1 ] || { echo '중단: 저장소가 응답하지 않습니다' >&2; exit 3; }
fact() { docker inspect --type container --format "{{.Id}} {{.Image}} {{range .Mounts}}{{if eq .Destination \"$2\"}}{{.Name}}{{end}}{{end}} {{.State.StartedAt}}" "saintvision-$1"; }
PGF="$(fact postgres /var/lib/postgresql/data)"; MOF="$(fact minio /data)"
[[ $PGF = *" $PG_IMAGE_ID $PG_VOLUME "* && $MOF = *" $MINIO_ID $MINIO_VOLUME "* ]] || { echo '중단: 켜진 이미지나 볼륨이 승인된 것과 다릅니다' >&2; exit 3; }
for n in control-plane worker observer web; do ! box "$n" || { echo "중단: 만들면 안 되는 컨테이너가 있습니다: saintvision-$n" >&2; exit 3; }; done
STATE="$(docker exec saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "SELECT concat_ws(' ', (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT IN ('pg_catalog','information_schema','pg_toast')), (SELECT count(*) FROM pg_roles WHERE NOT rolname ~ '^pg_'), (SELECT count(*) FROM pg_database WHERE NOT datistemplate))")"
[ "$STATE" = '0 1 2' ] || { echo "중단: 새 DB가 비어 있지 않습니다(표, 역할, DB 수: $STATE)" >&2; exit 3; }
"$PYTHON_BIN" -I -B - "$OUT" "$PROJECT" $PGF $MOF <<'PY'
import json, os, sys
from pathlib import Path
home, project, *v = sys.argv[1:]
row = lambda f: dict(zip(("container", "image", "volume", "startedAt"), f))
raw = json.dumps(dict(schemaVersion=1, project=project, postgres=row(v[:4]), minio=row(v[4:])), indent=1) + "\n"
draft = Path(home) / ".data-services.json.new"
with open(os.open(draft, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "w") as out:
    out.write(raw); out.flush(); os.fsync(out.fileno())
os.replace(draft, Path(home) / "data-services.json")
PY
sync -- "$OUT"; echo "NEW_DATA_READY $PROJECT"; sha256sum "$OUT/data-services.json"
)
