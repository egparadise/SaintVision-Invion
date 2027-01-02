( start || exit
SOURCE='<후보 커밋의 깨끗한 체크아웃 폴더>'
APPROVED_SHA='<최종 승인 SHA 40자>'
EXPORT='<아직 없는 새 전달 폴더의 절대 경로>'
filled "$SOURCE" "$EXPORT"; ready APPROVED_SHA; umask 077; cd "$SOURCE"
test "$(git rev-parse HEAD)" = "${APPROVED_SHA:?}"
test -z "$(git status --porcelain)"
python3 tools/ci_images.py postgres:16
APPROVED_SHA="$APPROVED_SHA" python3 tools/build_pc4_restore.py
TOOLS="$(docker image inspect -f '{{.Id}}' pc4-check)"
docker run --rm --network=none --pull=never --entrypoint /bin/sh "$TOOLS" -ec 'pg_dump --version; pg_restore --version; python -c "import psycopg; print(psycopg.__version__)"'
mkdir -m 700 "$EXPORT"
docker save -o "$EXPORT/verify.tar" "$TOOLS"
install -m 600 tools/pc4_restore.py tools/pc4_founding_restore.py "$EXPORT/"
(cd "$EXPORT" && sha256sum verify.tar pc4_restore.py pc4_founding_restore.py); echo "TOOLS $TOOLS"
)
