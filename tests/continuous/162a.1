( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
SERVICE='<NB-54a의 서비스 이름>'
SERVICE_FILE='<root만 읽는 서비스 파일의 절대 경로>'
PASS_FILE='<root만 읽는 암호 파일의 절대 경로>'
TENANT='<조직 UUID>'
EPOCH='<복구 세대 UUID>'
ORIGINAL='</root 또는 /srv 아래 0700 폴더 안의 아직 없는 절대 경로>'
[[ $ORIGINAL =~ ^/(root|srv)(/[A-Za-z0-9_][A-Za-z0-9._-]*){2,}$ ]] || { echo '중단: ORIGINAL은 /root/폴더/이름처럼 두 단계 아래여야 하고, 이름마다 영문, 숫자, 밑줄로 시작하며 그 뒤에는 점과 하이픈만 더 쓸 수 있습니다' >&2; exit 2; }
P="$(dirname -- "$ORIGINAL")"; [ -d "$P" ] && [ ! -L "$P" ] && [ "$(stat -c %u:%a -- "$P")" = 0:700 ] && [ ! -e "$ORIGINAL" ] || { echo "중단: $P는 미리 만든 root 소유 0700 폴더여야 하고 ORIGINAL은 아직 없어야 합니다" >&2; exit 2; }
filled "$SERVICE" "$TENANT" "$EPOCH" "$ORIGINAL"; files "$SERVICE_FILE" "$PASS_FILE"; unset "${!PG@}"
run "$PYTHON_BIN" "${REPO:?}/tools/founding_snapshot.py" capture --service "$SERVICE" --service-file "$SERVICE_FILE" --pass-file "$PASS_FILE" --tenant "$TENANT" --epoch "$EPOCH" --backup "$ORIGINAL"
ls -l -- "$ORIGINAL"
(( $(stat -c %s -- "$ORIGINAL/snapshot.dump") <= 268435456 )) || { echo "중단: snapshot.dump가 256MiB를 넘어 PC4가 받지 않습니다. 원본을 두고 알립니다" >&2; exit 3; }
)
