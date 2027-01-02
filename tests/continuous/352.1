( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<look 또는 stop>'
OUT='<NB-231의 OUT>'
[[ $STEP =~ ^(look|stop)$ && $OUT = /* ]] || { echo '중단: STEP이나 OUT을 고치세요' >&2; exit 2; }
facts() { "${PYTHON_BIN:?}" -I -B - "$OUT" <<'PY'
import hashlib, json, os, re, stat, subprocess, sys
from pathlib import Path
out = Path(sys.argv[1])
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def docker(*args):
    done = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    need(not done.returncode, "Docker를 읽지 못했습니다"); return done.stdout
def safe(path, mode):
    s = path.lstat(); need((s.st_uid, s.st_mode) == (0, mode) and path.resolve(strict=True) == path, "NB-231이 만든 모양이 아닙니다: " + str(path)); return path
def inspect(kind, names): return json.loads(docker(kind, "inspect", *names)) if names else []
try:
    safe(out, 0o40700); rows = safe(out / "server.env", 0o100600).read_text().splitlines()
    def field(key):
        got = [r[len(key) + 1:] for r in rows if r.startswith(key + "=")]; need(len(got) == 1 and got[0], "server.env에서 값을 읽지 못했습니다: " + key); return got[0]
    project, epoch = field("INV_RELEASE_COMPOSE_PROJECT"), field("INV_RECOVERY_EPOCH")
    volume = {"postgres": field("INV_POSTGRES_VOLUME"), "minio": field("INV_MINIO_VOLUME")}
    mark = hashlib.sha256(f"{project} {epoch} {out}".encode()).hexdigest()[:40]
    held = json.loads(safe(out / "data-services.json", 0o100600).read_bytes()) if os.path.lexists(out / "data-services.json") else None
    need(held is None or held["project"] == project, "data-services.json이 같은 자료의 것이 아닙니다")
    names = docker("ps", "-a", "--format", "{{.Names}}").split()
    need(not {"saintvision-control-plane", "saintvision-worker", "saintvision-observer"} & set(names), "새 서버를 만든 적이 있습니다. 옛 서버로 돌아가는 길이 아닙니다. 그대로 두고 알립니다")
    boxes = inspect("container", docker("ps", "-aq", "--no-trunc", "--filter", "label=com.docker.compose.project=" + project).split())
    need(all(b["Config"]["Labels"].get("com.docker.compose.service") in volume for b in boxes), "이 설치에 DB와 저장소 말고 다른 컨테이너가 있습니다. 그대로 두고 알립니다")
    for name, disk in volume.items():
        mine = [b for b in boxes if b["Config"]["Labels"]["com.docker.compose.service"] == name]
        need(len(mine) < 2, "같은 일을 하는 컨테이너가 둘입니다: " + name)
        if not mine:
            need(held is None and "saintvision-" + name not in names, "NB-231이 켠 컨테이너가 없어졌거나 다른 것으로 바뀌었습니다: saintvision-" + name); print(f"{name}|none|none|0|none|{disk}"); continue
        b, = mine; now = b["Name"][1:]; aside = f"saintvision-{name}-kept-{b['Id'][:12]}"
        need(now in ("saintvision-" + name, aside) and ("saintvision-" + name not in names or now == "saintvision-" + name), "이름이 다릅니다: " + now)
        need([m.get("Name") for m in b["Mounts"] if m["Type"] == "volume"] == [disk], "컨테이너가 다른 볼륨을 씁니다: " + now)
        need((inspect("volume", [disk])[0]["Labels"] or {}).get("saintvision.new-data") == mark, "이번 설치가 만든 볼륨이 아닙니다: " + now)
        need(held is None or [b["Id"], b["Image"], disk] == [held[name][k] for k in ("container", "image", "volume")], "NB-231이 적은 컨테이너가 아닙니다: " + now)
        print("|".join((name, b["Id"], b["State"]["Status"], str(b["State"]["ExitCode"]), now, disk)))
except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error: raise SystemExit("중단: 설치 자료나 Docker를 읽지 못했습니다 (" + type(error).__name__ + ")") from None
PY
}
part() { sed -n "s/^$1|//p" <<<"$F" | cut -d'|' -f"$2"; } # 1 번호, 2 상태, 3 끝난 값, 4 지금 이름, 5 볼륨
still() { [[ $(part "$1" 2) =~ ^(none|created|exited)$ ]]; }
show() { local n; for n in postgres minio; do echo "  saintvision-$n $(part "$n" 2)"; done; }
ids() { cut -d'|' -f1,2,6 <<<"$F"; } # 번호와 볼륨
quiet() { local a n s
  s="$(systemctl show -p ActiveState --value sv-pitr-collect.timer)" && [[ $s =~ ^[a-z]+$ ]] || { echo '중단: 기록 보관의 타이머를 읽지 못했습니다. 멈추지 않았습니다' >&2; return 3; }
  [[ $s =~ ^(inactive|failed)$ ]] || { echo '중단: 기록 보관의 타이머가 켜져 있습니다. NB-96을 RESTART=yes로 먼저 붙입니다' >&2; return 3; }
  [ "$(part postgres 2)" = running ] || return 0
  a="$(docker exec "$(part postgres 1)" psql -XAtw -U postgres -d saintvision -v ON_ERROR_STOP=1 -c 'SHOW archive_mode')" && n="$(docker exec "$(part postgres 1)" psql -XAtw -U postgres -d saintvision -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid()")" || { echo '중단: 새 DB가 답하지 않습니다. 멈추지 않았습니다' >&2; return 3; }
  [ "$a" = off ] || { echo '중단: 기록 보관이 켜져 있습니다. NB-96을 RESTART=yes로 먼저 붙입니다' >&2; return 3; }
  [ "$n" = 0 ] || { echo "중단: 새 DB를 쓰는 접속이 $n개 있습니다. 열어 둔 창의 일을 끝내고 다시 붙입니다. 강제로 끊지 않습니다" >&2; return 3; }; }
F="$(facts)"; show; quiet
if ! { still postgres && still minio; }; then
  [ "$STEP" = stop ] || { echo NEW_DATA_CAN_STOP; exit 0; }
  WAS="$(ids)"
  sure '새 DB와 새 저장소를 멈춥니다. 컨테이너와 볼륨은 지우지 않습니다' "$(hostname)" '옛 서버로 돌아감' true
  F="$(facts)"; [ "$(ids)" = "$WAS" ] || { echo '중단: 답하는 동안 컨테이너나 볼륨이 바뀌었습니다. 멈추지 않았습니다' >&2; exit 3; }; quiet
  if ! still postgres; then docker stop -t 120 "$(part postgres 1)" >/dev/null; CLEAN=1; fi
  still minio || docker stop -t 60 "$(part minio 1)" >/dev/null
  F="$(facts)"; show; [ "$(ids)" = "$WAS" ] && still postgres && still minio || { echo '중단: 아직 멈추지 않았습니다. 지우지 말고 알립니다' >&2; exit 3; }
  [ "${CLEAN-}" != 1 ] || [ "$(part postgres 3)" = 0 ] || { echo '중단: 둘 다 멈췄지만 새 DB가 깨끗이 꺼지지 않았습니다. 볼륨을 그대로 두고 알립니다' >&2; exit 3; }
fi
echo "NEW_DATA_STOPPED $(date -u +%FT%TZ)"
)
