( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<look 또는 keep>'
OUT='<앞에서 쓴 NB-231의 OUT>'
PIN='<look이 낸 KEEP_PIN의 64자. look이면 none>'
[[ $STEP =~ ^(look|keep)$ && $OUT = /* && $PIN =~ ^(none|[0-9a-f]{64})$ ]] || { echo '중단: STEP, OUT, PIN을 고치세요' >&2; exit 2; }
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
W=/var/lib/sv-old-stack
old() { local id want on n=0 # 옛 서버가 적어 둔 그대로 켜져 있고, 보관할 것이 그 안에 없음
  [ ! -e "$W/record" ] || { echo '중단: 옛 서버로 아직 돌아가지 않았습니다. NB-230의 back에서 OLD_STACK_RESTORED를 먼저 봅니다' >&2; return 3; }
  R="$(find "$W" -maxdepth 1 -name 'record.back-*' | sort -V | tail -1)"; [ -n "$R" ] || { echo '중단: 옛 서버로 돌아간 기록이 없습니다' >&2; return 3; }; files "$R"
  while IFS='|' read -r id _ want _; do [[ $id =~ ^[0-9a-f]{64}$ && $want = true ]] || { echo '중단: 옛 서버의 기록을 읽지 못했습니다' >&2; return 2; }; n=$((n+1))
    [ "$id" != "$(part postgres 1)" ] && [ "$id" != "$(part minio 1)" ] || { echo '중단: 지금 쓰는 서버의 컨테이너입니다. 바꾸지 않습니다' >&2; return 3; }
    on="$(docker inspect --type container --format '{{.State.Running}}' "$id")" || { echo '중단: 옛 서버의 컨테이너를 읽지 못했습니다. 이름을 바꾸지 않습니다' >&2; return 3; }
    [ "$on" = true ] || { echo '중단: 옛 서버 가운데 꺼진 것이 있습니다. 이름을 바꾸지 않습니다' >&2; return 3; }; done < <(head -7 "$R")
  [ "$n" = 7 ] || { echo '중단: 옛 서버의 기록이 일곱 줄이 아닙니다' >&2; return 2; }; }
free() { local n v u; for n in postgres minio; do
    still "$n" || { echo "중단: 아직 켜져 있습니다: saintvision-$n. NB-352부터 봅니다" >&2; return 3; }
    v="$(part "$n" 5)"; u="$(docker ps -q --filter "volume=$v")" || { echo "중단: 볼륨을 누가 쓰는지 읽지 못했습니다: $n" >&2; return 3; }
    [ -z "$u" ] || { echo "중단: 켜진 다른 컨테이너가 이 볼륨을 쓰고 있습니다: $n" >&2; return 3; }; done; }
pin() { { cut -d'|' -f1,2,6 <<<"$F"; echo "$OUT"; cat -- "$R"; } | sha256sum | cut -d' ' -f1; }
aside() { [ "$(part "$1" 1)" = none ] || echo "saintvision-$1-kept-$(part "$1" 1 | cut -c1-12)"; }
F="$(facts)"; free; old; SUM="$(pin)"
for n in postgres minio; do echo "  $(part "$n" 4) -> $(aside "$n")"; done
[ "$STEP" = keep ] || { echo "KEEP_PIN $SUM"; exit 0; }
[ "$SUM" = "$PIN" ] || { echo '중단: look 뒤에 달라졌습니다. look부터 다시 합니다' >&2; exit 3; }
sure '멈춘 새 DB와 새 저장소를 다른 이름으로 보관합니다. 지우지 않고 볼륨도 그대로 둡니다' "$(hostname)" 'S1-나를 다시 시작하려고 이름을 비움' true
for n in postgres minio; do # 이름을 하나 바꾸기 직전마다 모두 다시 봄
  F="$(facts)"; free; old; [ "$(pin)" = "$PIN" ] || { echo "중단: 그사이 달라졌습니다. 이름을 바꾸지 않았습니다: $n" >&2; exit 3; }
  TO="$(aside "$n")"; [ -z "$TO" ] || [ "$(part "$n" 4)" = "$TO" ] || docker rename "$(part "$n" 1)" "$TO"; done
F="$(facts)"; free; old; [ "$(pin)" = "$PIN" ] || { echo '중단: 이름을 바꾸는 동안 컨테이너나 옛 서버의 기록이 달라졌습니다. 보관했다고 보지 않습니다. 지우지 말고 알립니다' >&2; exit 3; }
for n in postgres minio; do [ "$(part "$n" 1)" = none ] || [ "$(part "$n" 4)" = "$(aside "$n")" ] || { echo '중단: 이름이 바뀌지 않았습니다. 지우지 말고 알립니다' >&2; exit 3; }; done
echo "NEW_DATA_KEPT $(date -u +%FT%TZ)"
)
