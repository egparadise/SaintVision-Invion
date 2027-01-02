( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 다시 붙입니다' >&2; exit 2; }
PG='<지금 도는 운영 DB의 컨테이너 이름>' DB='<운영 DB 이름>' OUT='<아직 없는 새 JSON 파일의 절대 경로>' USE='<old 또는 new>'
EXPECTED='<승인된 NB-222 파일의 절대 경로. 처음 읽을 때는 none>' EXPECTED_SHA='<승인 기록에 적힌 그 파일의 SHA-256. 처음 읽을 때는 none>'
filled "$PG" "$DB" "$OUT" "$EXPECTED" "$EXPECTED_SHA"; [[ $USE = old || $USE = new ]] || { echo '중단: USE에는 old 또는 new만 적습니다' >&2; exit 2; }
if [ "$EXPECTED:$EXPECTED_SHA" != none:none ]; then files "$EXPECTED"; printf '%s  %s\n' "$EXPECTED_SHA" "$EXPECTED" | sha256sum -c --quiet - || { echo '중단: 승인된 파일이 아닙니다' >&2; exit 2; }; fi
umask 077; python3 -IB - "$PG" "$DB" "$OUT" "$EXPECTED" "$USE" <<'PY'
import hashlib, json, os, re, subprocess, sys
name, base, out, expected, use = sys.argv[1:]
def stop(why): raise SystemExit("중단: " + why)
def docker(*args, limit=60):
    r = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=limit)
    if r.returncode: stop("docker나 DB가 답하지 않거나 거절했습니다: " + " ".join(args[:2]) + ": " + (r.stderr.strip().splitlines() or ["까닭 없음"])[0][:200])
    return r.stdout.strip()
if not os.path.isabs(out) or os.path.lexists(out): stop("OUT은 아직 없는 새 파일의 절대 경로입니다")
box, = json.loads(docker("inspect", "--type", "container", name))
if not box["State"]["Running"]: stop("DB 컨테이너가 돌고 있지 않습니다")
image, = json.loads(docker("image", "inspect", box["Image"]))
env = lambda c: dict(x.split("=", 1) for x in c["Config"]["Env"])
user = env(box).get("POSTGRES_USER") or "postgres"
def way(user): # 옛 DB는 포트와 소켓이 기본값이 아닐 수 있음. 그 컨테이너의 첫 프로그램이 남긴 기록에서 읽고, 답하는 DB가 그 기록의 주인인지 봄
    s = docker("exec", "-u", "postgres", name, "cat", "/proc/1/cwd/postmaster.pid").strip(); p = s.split("\n")
    if len(p) != 8 or p[0] != "1" or not re.fullmatch("[1-9][0-9]{1,4}", p[3]) or not re.fullmatch("/[A-Za-z0-9._/-]+", p[4]) or p[7] != "ready": stop("옛 DB가 쓰는 포트와 소켓을 읽지 못했습니다")
    route = ["-h", p[4], "-p", p[3]]
    if docker("exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on", name, "psql", *route, "-XAtw", "-U", user, "-d", base, "-c", "SELECT pg_read_file('postmaster.pid')").strip() != s: stop("답하는 DB가 이 컨테이너의 DB가 아닙니다")
    return route
route = way(user) if use == "old" else []
def sql(text, db):
    return docker("exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c lock_timeout=2s -c statement_timeout=60s", name,
                  "psql", *route, "-XAtq", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", db, "-c", text, limit=90)
live = json.loads(sql("""SELECT json_build_object('server', current_setting('server_version'), 'system', (SELECT system_identifier::text FROM pg_control_system()),
 'folder', current_setting('data_directory'), 'databases', (SELECT json_object_agg(datname, json_build_array(oid::bigint, pg_encoding_to_char(encoding), datlocprovider,
 datcollate, datctype, datcollversion, pg_database_collation_actual_version(oid))) FROM pg_database WHERE datallowconn))""", "postgres"))
if base not in live["databases"]: stop("DB 이름이 다릅니다")
if any(row[5] != row[6] for row in live["databases"].values()): stop("DB에 기록된 정렬 판이 지금 이미지의 것과 다릅니다. 복원과 이전을 하지 말고 알립니다")
revisions = json.loads(sql("SELECT coalesce(json_agg(version_num), '[]') FROM public.alembic_version", base))
if len(revisions) != 1: stop("마이그레이션 판이 한 줄이 아닙니다")
shape = sql("""SELECT line FROM (
 SELECT 'c|' || n.nspname || '|' || c.relname || '|' || c.relkind::text || '|' || a.attname || '|' || format_type(a.atttypid, a.atttypmod) || '|' || a.attnotnull || '|' || coalesce(pg_get_expr(d.adbin, d.adrelid), '') AS line
   FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
   LEFT JOIN pg_attrdef d ON (d.adrelid, d.adnum)=(a.attrelid, a.attnum) WHERE c.relkind IN ('r','p','v','m','f') AND NOT n.nspname ~ '^pg_' AND n.nspname<>'information_schema'
 UNION ALL SELECT 'k|' || n.nspname || '|' || k.conrelid::regclass || '|' || k.conname || '|' || pg_get_constraintdef(k.oid) FROM pg_constraint k JOIN pg_namespace n ON n.oid=k.connamespace WHERE NOT n.nspname ~ '^pg_' AND n.nspname<>'information_schema'
 UNION ALL SELECT 'i|' || schemaname || '|' || indexdef FROM pg_indexes WHERE NOT schemaname ~ '^pg_'
 UNION ALL SELECT 't|' || tgrelid::regclass || '|' || pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal
 UNION ALL SELECT 'f|' || n.nspname || '|' || p.proname || '|' || pg_get_function_identity_arguments(p.oid) || '|' || md5(p.prosrc) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE NOT n.nspname ~ '^pg_' AND n.nspname<>'information_schema'
) s ORDER BY line COLLATE "C" """, base)
if not shape: stop("표 구조를 읽지 못했습니다")
digests = sorted({d.rsplit("@", 1)[1] for d in image.get("RepoDigests") or [] if re.search(r"(^|/)postgres@sha256:[0-9a-f]{64}$", d)})
if len(digests) != 1: stop("이미지의 저장소 다이제스트가 하나가 아닙니다: %d개. 같은 이미지를 받을 수 없으므로 알립니다" % len(digests))
folder = live.pop("folder")
mount = max((m for m in box["Mounts"] if (folder + "/").startswith(m["Destination"].rstrip("/") + "/")), key=lambda m: len(m["Destination"]), default=None)
if not mount: stop("자료가 컨테이너 안에만 있습니다. 컨테이너를 멈추거나 지우지 말고 알립니다")
owner = docker("exec", name, "stat", "-c", "%u:%g", folder)
if owner.split(":")[0] != docker("exec", name, "id", "-u", "postgres"): stop("자료 폴더의 소유자가 이 이미지의 postgres가 아닙니다")
labels = box["Config"].get("Labels") or {}
now = dict(format="saintvision/c19-db-image/v1", container=name, database=base, user=user, composeProject=labels.get("com.docker.compose.project", ""),
           composeService=labels.get("com.docker.compose.service", ""), tag=box["Config"]["Image"], imageId=box["Image"], digest=digests[0],
           platform=image["Os"] + "/" + image["Architecture"], package=env(image).get("PG_VERSION", ""), owner=owner, folder=folder,
           mount=[mount["Type"], mount.get("Name", ""), mount["Source"], mount["Destination"]], revision=revisions[0],
           schemaSha256=hashlib.sha256((shape + "\n").encode()).hexdigest(), **live)
if now["platform"] != "linux/amd64" or not now["package"]: stop("linux/amd64의 PostgreSQL 이미지가 아닙니다")
known = now["revision"] in (("0068_first_workspace_intent",) if use == "old" else ("0074_device_withdrawal", "0091_single_operator_approval"))
if expected != "none":
    if not known: stop("이 자리에서 받을 수 없는 DB 판입니다: " + now["revision"] + ". 더 가지 않고 알립니다")
    with open(expected) as f: old = json.load(f)
    differ = sorted(k for k in set(old) | set(now) if old.get(k) != now.get(k))
    if differ: stop("승인된 값과 다릅니다: " + ", ".join(differ) + ". 백업과 이전으로 가지 않고 알립니다")
raw = (json.dumps(now, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode()
with open(out, "xb") as f: f.write(raw); f.flush(); os.fsync(f.fileno())
print("DIGEST", now["digest"]); print("PACKAGE", now["package"]); print("OWNER", owner); print("COMPOSE", now["composeProject"] or "없음"); print("DATA", mount["Type"])
print("SYSTEM", now["system"]); print("REVISION", now["revision"]); print("SCHEMA", now["schemaSha256"])
print("정렬 판:", "없음. 판으로는 확인할 수 없습니다" if live["databases"][base][5] is None else live["databases"][base][5])
print("FILE_SHA256", hashlib.sha256(raw).hexdigest())
if not known: stop("이 자리에서 받을 수 없는 DB 판입니다: " + now["revision"] + ". 읽은 파일은 남겼습니다. 더 가지 않고 알립니다")
print("DB_BASE_APPROVED " + use if expected != "none" else "DB_BASE_READ " + use + " 아직 승인된 것이 아닙니다. 더 가지 않습니다")
PY
)
