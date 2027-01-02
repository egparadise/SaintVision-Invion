( start || exit
tooldir '<승인 SHA 복원 도구 체크아웃 폴더>' "${REPO:?}"
echo '{{C19_PC3_RESTORE_SHA256}}  tools/pc3_restore.py' | sha256sum -c
for name in "${!PG@}"; do echo '중단: PG 변수가 남아 있습니다. 새 전용 터미널에서 준비하세요.' >&2; exit 2; done
PGSERVICE='<원본 DB의 서비스 이름>'
PGSERVICEFILE='<서비스 파일의 절대 경로>'
PGPASSFILE='<암호 파일의 절대 경로>'
filled "$PGSERVICE"
files "$PGSERVICEFILE" "$PGPASSFILE"
export PGSERVICE PGSERVICEFILE PGPASSFILE
run '<복원 도구 python>' tools/pc3_restore.py backup --directory '<아직 없는 새 백업 폴더>' --revision 0091_single_operator_approval --expect-renewal extended --ledger-owner '<승인된 운영자 역할>'
)
