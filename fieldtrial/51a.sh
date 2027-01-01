( start || exit
tooldir '<승인 SHA 복원 도구 체크아웃 폴더>' "${REPO:?}"
echo '{{C19_PC3_RESTORE_SHA256}}  tools/pc3_restore.py' | sha256sum -c
PGSERVICE='<원본 DB의 PGSERVICE>'; filled "$PGSERVICE"; echo "백업할 서비스: $PGSERVICE"
PGSERVICE="$PGSERVICE" run '<복원 도구 python>' tools/pc3_restore.py backup --directory '<아직 없는 새 백업 폴더>' --revision 0091_single_operator_approval --expect-renewal extended --ledger-owner '<승인된 운영자 역할>'
)
