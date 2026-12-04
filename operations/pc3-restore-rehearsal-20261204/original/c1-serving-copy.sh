#!/usr/bin/env bash
# C1: fresh uniquely named serving copy on PC3 from the baseline clone. No listener, no app attach.
# Never writes the baseline or dry-run volumes (read-only mounts only). Refuses an existing volume name.
set -u
IMG='postgres@sha256:44c4ee9810eff91f7eab4d822642e01115b1a9eccce4bcbdde7604752d68eac6'
IMG_ID='sha256:44c4ee9810eff91f7eab4d822642e01115b1a9eccce4bcbdde7604752d68eac6'
BASE='sv-restore-check-1fe48b84293e46'
DRY='sv-recovery-dryrun-20886a244d45'
EXP_MAN='3296b1354b5e3de08eb6ee599d3771994ad671f07cacbdf968261a85c2872365 2176'
EXP_SYSID='7704596562240868394'
SERVE_NAME='saintvision-cp-db-bcd581be-r1'
VOL="sv-cp-db-bcd581be-serving-$(date -u +%Y%m%dT%H%M%SZ)-$(head -c 4 /dev/urandom | od -An -tx1 | tr -d ' \n')"
say() { printf '### %s\n' "$*"; }
fail() { printf 'C1_ABORT %s\n' "$*"; exit 9; }
manifest() { docker run --rm --pull never --network none -v "$1":/v:ro --entrypoint sh "$IMG" -c \
  'cd /v && n=$(find . -type f | wc -l) && h=$(find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-64) && echo "$h $n"'; }
ctl() { docker run --rm --pull never --network none --user 70:70 -v "$1":/v:ro --entrypoint pg_controldata "$IMG" /v/pgdata; }
say "start $(date -Is) host=$(hostname) vol=$VOL"
say "capacity"; free -m | sed -n 2p; df -BM --output=avail,size,target "$(docker info --format '{{.DockerRootDir}}')" | tail -1
say "baseline-size"; docker run --rm --pull never --network none -v "$BASE":/v:ro --entrypoint du "$IMG" -sm /v
say "image"; ID=$(docker image inspect --format '{{.Id}}' "$IMG") || fail IMAGE_MISSING; echo "id=$ID"
docker image inspect --format 'repoDigests={{json .RepoDigests}} created={{.Created}} os={{.Os}}/{{.Architecture}}' "$IMG"
[ "$ID" = "$IMG_ID" ] || fail IMAGE_ID_MISMATCH
say "pg-version-in-image"; docker run --rm --pull never --network none --entrypoint postgres "$IMG" --version
say "source-identity"
docker volume inspect --format '{{.Name}} labels={{json .Labels}} created={{.CreatedAt}}' "$BASE" "$DRY" || fail SOURCE_VOLUME_MISSING
docker inspect --format '{{.Name}} {{.State.Status}} exit={{.State.ExitCode}} finished={{.State.FinishedAt}} net={{.HostConfig.NetworkMode}} restart={{.HostConfig.RestartPolicy.Name}} mounts={{range .Mounts}}{{.Name}}:{{.Destination}}:rw={{.RW}} {{end}}' "$BASE" "$DRY"
[ "$(docker inspect --format '{{.State.Status}}' "$BASE")" = exited ] || fail BASELINE_CONTAINER_NOT_EXITED
[ "$(docker inspect --format '{{.State.Status}}' "$DRY")" = exited ] || fail DRYRUN_CONTAINER_NOT_EXITED
say "occupancy"
docker ps -a --format '{{.Names}}' | grep -Fx "$SERVE_NAME" && fail SERVING_CONTAINER_EXISTS
docker volume ls -q | grep -F 'sv-cp-db-bcd581be-serving' && echo "NOTE prior serving-named volumes listed above (not reused)"
docker volume inspect "$VOL" >/dev/null 2>&1 && fail VOLUME_NAME_EXISTS
L=$(ss -Hltn '( sport = :15461 )'); [ -z "$L" ] || fail "LISTENER_15461_PRESENT $L"; echo "15461 absent"
say "baseline-manifest-before"; MB=$(manifest "$BASE"); echo "$MB"; [ "$MB" = "$EXP_MAN" ] || fail BASELINE_MANIFEST_MISMATCH
say "dryrun-manifest-before"; MD=$(manifest "$DRY"); echo "$MD"
say "baseline-controldata"; ctl "$BASE" | grep -E 'cluster state|system identifier|Latest checkpoint location|TimeLineID|pg_control version|Catalog version'
say "create $VOL"
docker volume create --label saintvision.purpose=cp-db-serving --label saintvision.source="$BASE" \
  --label saintvision.epoch=bcd581be-31b4-4aca-86e6-3ca31b69ed09 --label saintvision.c1=task_5127facc92b6 "$VOL" >/dev/null || fail VOLUME_CREATE_FAILED
docker volume inspect --format '{{.Name}} labels={{json .Labels}} created={{.CreatedAt}} mountpoint={{.Mountpoint}}' "$VOL"
say "empty-check"; N=$(docker run --rm --pull never --network none -v "$VOL":/d:ro --entrypoint sh "$IMG" -c 'find /d -mindepth 1 | wc -l'); echo "entries=$N"; [ "$N" = 0 ] || fail NEW_VOLUME_NOT_EMPTY
say "copy"; docker run --rm --pull never --network none -v "$BASE":/b:ro -v "$VOL":/d --entrypoint sh "$IMG" -c 'cp -a /b/. /d/' || fail COPY_FAILED
say "copy-manifest"; MC=$(manifest "$VOL"); echo "$MC"; [ "$MC" = "$EXP_MAN" ] && echo COPY_EQUALS_EXPECTED || fail COPY_MANIFEST_MISMATCH
say "copy-controldata"; CD=$(ctl "$VOL"); echo "$CD" | grep -E 'cluster state|system identifier|Latest checkpoint location|TimeLineID|pg_control version|Catalog version'
echo "$CD" | grep -qE 'Database cluster state: +shut down$' || fail NOT_CLEAN_SHUTDOWN
echo "$CD" | grep -qE "Database system identifier: +$EXP_SYSID\$" || fail SYSID_MISMATCH
say "copy-layout"; docker run --rm --pull never --network none -v "$VOL":/d:ro --entrypoint sh "$IMG" -c \
  'cat /d/pgdata/PG_VERSION; stat -c "%u:%g %a %n" /d /d/pgdata; ls /d; test ! -e /d/pgdata/postmaster.pid && echo no-postmaster-pid; grep -E "^[[:space:]]*(listen_addresses|port|default_transaction_read_only|archive_mode)" /d/pgdata/postgresql.conf /d/pgdata/postgresql.auto.conf 2>/dev/null; echo hba-rules=$(grep -cvE "^[[:space:]]*(#|$)" /d/pgdata/pg_hba.conf)'
say "baseline-manifest-after"; MA=$(manifest "$BASE"); echo "$MA"; [ "$MA" = "$MB" ] && echo BASELINE_UNCHANGED || fail BASELINE_CHANGED
say "dryrun-manifest-after"; MD2=$(manifest "$DRY"); echo "$MD2"; [ "$MD2" = "$MD" ] && echo DRYRUN_UNCHANGED || fail DRYRUN_CHANGED
say "no-attach"; docker ps -a --filter volume="$VOL" --format '{{.Names}} {{.Status}}' | sed 's/^/ATTACHED /'; echo "attached-check-done"
L=$(ss -Hltn '( sport = :15461 )'); [ -z "$L" ] && echo "15461 still absent" || fail "LISTENER_15461_APPEARED"
say "prod"; docker inspect --format '{{.Name}} {{.State.Status}} started={{.State.StartedAt}} restarts={{.RestartCount}}' saintvision-api96-bcd581be-r1 saintvision-observer-97968b42-bcd581be-r1 saintvision-nod_01M6TAWG25JTA3F7J7S1EE4N2W
say "C1_VERIFIED vol=$VOL end $(date -Is)"
