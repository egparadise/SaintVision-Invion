( start || exit
TENANT='<조직 UUID>' ACTOR='<담당자 사용자 번호 usr_>' CONTAINER='<운영 PostgreSQL 컨테이너 이름>' RECIPIENT='<복구용 공개 키 age1>'
WORK='<평문이 잠시 놓이는 PC3 작업 폴더>' KEEP='<PC3 보관 폴더>' NAME='<새 백업 이름. 예: base-20270115.tar.age>'
ready PYTHON_BIN REPO WORK KEEP; : "${PYTHON_BIN:?}" "${REPO:?}" "${WORK:?}" "${KEEP:?}"
askdsn
out="$(INV_BASE_BACKUP_DSN="$INV_PROVISION_DSN" PYTHONDONTWRITEBYTECODE=1 run "$PYTHON_BIN" "$REPO/tools/record_base_backup.py" --tenant "$TENANT" --actor "$ACTOR" --container "$CONTAINER" --recipient "$RECIPIENT" --work "$WORK" --out "$KEEP/$NAME" --location-ref "control-server/base/$NAME")" || { echo "$out"; exit 2; }
echo "$out"
"$PYTHON_BIN" -I -c 'import json, sys
r = json.loads(sys.argv[1])
print("BASE_BACKUP_OK", r["status"], r["completedAt"])
print("NAME=\x27%s\x27 BACKUP=\x27%s\x27 SHA256=\x27%s\x27 PLAIN_SHA256=\x27%s\x27" % (sys.argv[2], r["backupId"], r["sha256"], r["plaintextSha256"]))' "$out" "$NAME"
)
