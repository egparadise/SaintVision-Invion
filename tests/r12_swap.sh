printf '%s  %s\n' '480a5944cec9c7754a12fd20709953cfd50e2f532879db050696bca3fab14bbc' 'tests/rollback-01b1-restore.sh' | sha256sum -c -
# 위 출력이 OK일 때만 실행한다.
bash 'tests/rollback-01b1-restore.sh'
