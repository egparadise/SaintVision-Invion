( start || exit
PROFILE='<0074 또는 extended>' OWNER='<백업 때 적은 역할. S1에서 비웠으면 비움>'
TOOLS='<승인 기록의 도구 이미지 sha256: ID>' POSTGRES='<NB-223의 POSTGRES>' DIGEST='<NB-222의 DIGEST>'
TAR_SHA='<승인 기록의 verify.tar 해시>' LAUNCHER_SHA='<승인 기록의 pc4_restore.py 해시>' PIN='<PC3 백업이 낸 transferSha256>'
filled "$TOOLS" "$POSTGRES" "$TAR_SHA" "$LAUNCHER_SHA" "$PIN"; umask 077; set -o noclobber
[ "$(id -u)" != 0 ] || { echo '중단: root가 아닌 PC4의 평소 계정으로 붙입니다' >&2; exit 2; }
case "$PROFILE" in 0074|extended) ;; *) echo '중단: PROFILE에는 0074 또는 extended만 적습니다' >&2; exit 2;; esac
owner_args=(); if [[ $PROFILE == extended || -n $OWNER ]]; then filled "$OWNER"; owner_args=(--ledger-owner "$OWNER"); fi
for v in "$TAR_SHA" "$LAUNCHER_SHA" "$PIN"; do [[ $v =~ ^[0-9a-f]{64}$ ]] || { echo '중단: 해시는 소문자 64자로 적습니다' >&2; exit 2; }; done
[[ $DIGEST =~ ^sha256:[0-9a-f]{64}$ ]] && test "$(docker image inspect -f '{{.Id}}' "$POSTGRES")" = "$POSTGRES" && docker image inspect -f '{{json .RepoDigests}}' "$POSTGRES" | grep -qF "@$DIGEST\"" || { echo '중단: PC3의 DB와 같은 이미지가 아닙니다. NB-223부터 다시 합니다' >&2; exit 2; }
WORK="$(mktemp -d "$HOME/saintvision-share/pc4-check.XXXXXXXX")"; COPY="$WORK/copy"; mkdir -m 700 "$COPY"; cd "$WORK"; test "$WORK" = "$(pwd -P)"
df -PB1 "$WORK" /tmp /; echo "WORK $WORK"
echo "이제 WORK에 verify.tar와 pc4_restore.py를, WORK/copy에 manifest.json과 snapshot.dump를 0600으로 옮깁니다"
sure '네 파일을 모두 옮겼습니다' COPIED "$WORK" true
date -u +%Y-%m-%dT%H:%M:%SZ > start.utc
printf '%s  verify.tar\n%s  pc4_restore.py\n' "$TAR_SHA" "$LAUNCHER_SHA" | sha256sum -c -
docker load -i verify.tar; test "$(docker image inspect -f '{{.Id}}' "$TOOLS")" = "$TOOLS"
for f in "$COPY/manifest.json" "$COPY/snapshot.dump"; do test -f "$f" && test ! -L "$f" && test "$(stat -c %a "$f")" = 600 || { echo "중단: 사본이 다릅니다: $f" >&2; exit 2; }; done
printf '%s  copy/manifest.json\n' "$PIN" | sha256sum -c -
python3 -I ./pc4_restore.py --tools "$TOOLS" --postgres "$POSTGRES" --copy "$COPY" --profile "$PROFILE" "${owner_args[@]}" --pin "$PIN" > restore.pending 2> restore.err || { rc=$?; cat restore.err >&2; echo "중단: 복원이 실패했습니다. 사본은 $WORK 에 그대로 있습니다" >&2; exit "$rc"; }
cat restore.err >&2
python3 -I - "$PIN" "$PROFILE" <<'PY'
import json, sys
with open('restore.pending') as stream:
    r = json.load(stream)
if (r['manifestSha256'] != sys.argv[1] or r['revision'] != ('0074_device_withdrawal' if sys.argv[2]=='0074' else '0091_single_operator_approval')
        or r['rebind'] is not (sys.argv[2]=='extended')
        or r['network'] != 'none' or any(r[k] is not True for k in (
            'pinConfirmed', 'contentMatched', 'databasePropertiesMatched', 'rowCountsMatched',
            'ownerAclMatched', 'sequencesMatched', 'removed'))):
    raise SystemExit('복원 결과 불일치')
PY
ln restore.pending pc4-restore.json; unlink restore.pending; RESULT="$(sha256sum pc4-restore.json)"; echo "$RESULT"; echo PC4_RESTORE_OK
names="$(sed -nE 's/^temporary objects (pc4-verify-[0-9a-f]{32}) (pc3-restore-[0-9a-f]{32})$/\1 \2/p' restore.err)"
[[ $names =~ ^pc4-verify-[0-9a-f]{32}\ pc3-restore-[0-9a-f]{32}$ ]] || { echo '중단: 임시 이름을 읽지 못해 정리하지 않았습니다. NB-165로 이어 갑니다' >&2; exit 3; }
echo "pc4-restore.json을 PC3의 비공개 기록으로 옮기고, PC3에서 sha256sum으로 그 파일의 해시를 봅니다"
while read -r -s -t 0.2 -N 4096 _ </dev/tty; do :; done
read -r -p 'PC3 화면에 나온 해시를 적으세요: ' seen </dev/tty
[ "$seen" = "${RESULT%% *}" ] || { echo "중단: 해시가 다릅니다. 사본을 지우지 않았습니다. 옮긴 파일을 확인하고 NB-165로 이어 갑니다: $WORK" >&2; exit 3; }
for n in $names; do left="$(docker ps -aq --no-trunc --filter "name=^/$n$")"; test -z "$left" || { echo "중단: 컨테이너가 남아 있습니다: $n" >&2; exit 1; }; done
left="$(docker volume ls -q --filter "name=^${names#* }$")"; test -z "$left" || { echo '중단: 볼륨이 남아 있습니다' >&2; exit 1; }
test ! -L "$COPY"; printf '%s  copy/manifest.json\n' "$PIN" | sha256sum -c -
unlink "$COPY/snapshot.dump"; unlink "$COPY/manifest.json"; rmdir "$COPY"; test ! -e "$COPY"; echo PC4_COPY_REMOVED
)
