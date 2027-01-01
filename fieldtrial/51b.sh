( start || exit
PRIVATE='<이 서버의 비공개 작업 폴더>'; APPROVED_SHA='<최종 승인 SHA 40자>'; ready PRIVATE APPROVED_SHA
tooldir '<승인 SHA 복원 도구 체크아웃 폴더>'
echo '{{C19_PC3_RESTORE_SHA256}}  tools/pc3_restore.py' | sha256sum -c
save restore-result.json '<복원 도구 python>' tools/pc3_restore.py restore --directory '<옮긴 백업 사본 폴더>' --image '<sha256:으로 시작하는 원본 PG16 이미지 ID>' --manifest-sha256 '<NB-51a가 준 transferSha256>' --expect-renewal extended --ledger-owner '<승인된 운영자 역할>'
)
