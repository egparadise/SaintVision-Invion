( start || exit
WORK='<정리할 WORK>' TOOL_NAME='<화면의 pc4-verify- 이름>' DB_NAME='<화면의 pc3-restore- 또는 sv-independent-restore- 이름>' PIN='<그 복원의 PIN>'
[[ $TOOL_NAME =~ ^pc4-verify-[0-9a-f]{32}$ && $DB_NAME =~ ^(pc3-restore-|sv-independent-restore-)[0-9a-f]{32}$ ]] || { echo '중단: 이름 형식이 다릅니다' >&2; exit 2; }
for n in "$TOOL_NAME" "$DB_NAME"; do left="$(docker ps -aq --no-trunc --filter "name=^/$n$")"; test -z "$left" || { echo "중단: 컨테이너가 남아 있습니다: $n" >&2; exit 1; }; done
left="$(docker volume ls -q --filter "name=^$DB_NAME$")"; test -z "$left" || { echo '중단: 볼륨이 남아 있습니다' >&2; exit 1; }
cd "$WORK"; test "$WORK" = "$(pwd -P)"; [[ $WORK == "$HOME/saintvision-share/pc4-check."???????? ]]; COPY="$WORK/copy"; test ! -L "$COPY"
if [[ $DB_NAME == sv-independent-restore-* ]]; then test -s verified/result.json; test -s verified/witness.json; else test -s pc4-restore.json; fi
printf '%s  copy/manifest.json\n' "$PIN" | sha256sum -c -
unlink "$COPY/snapshot.dump"; unlink "$COPY/manifest.json"; rmdir "$COPY"; test ! -e "$COPY"; echo PC4_COPY_REMOVED
)
