printf '%s  %s\n' 'b11b88733ff62657647e0d885f1d5f299e6458eb7e5eae7cb77dd1e039177e24' 'tests/rollback-01b1-swapback.sh' | sha256sum -c -
# 위 출력이 OK일 때만 실행한다. (export PRESERVE_DB=<2번출력값> ORIG_CONNLIMIT=<2번출력값>)
bash 'tests/rollback-01b1-swapback.sh'
