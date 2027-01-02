( start || exit
DOCUMENT="${DIR:?}/approval.json"
DBFILE='<원장 운영자 전용 접속 파일 절대 경로>'
files "$DOCUMENT" "$DBFILE"
run "$PYTHON_BIN" "${NORMAL:?}/tools/node_authority.py" register --document "$DOCUMENT" --dsn-file "$DBFILE" --confirm '<별도로 확인한 원문 SHA-256>'
)
