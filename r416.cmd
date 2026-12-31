set +e
unshare --mount --propagation private python3 -B ./backup.py ./backup-approval.json
rc=$?
echo "종료 코드 $rc"
