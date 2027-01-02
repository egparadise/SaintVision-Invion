( start || exit
NAME='<NB-82a의 NAME>' SHA256='<NB-82a의 SHA256>' PLAIN_SHA256='<NB-82a의 PLAIN_SHA256>'
FAR='<복원 PC의 보관 폴더>' KEY='<복구 식별 키 파일>' OPEN='<아직 없는 새 폴더>' IMAGE='<sha256:으로 시작하는 원본 PG16 이미지 ID>'
AFTER='<확인 뒤 지우면 delete, 이 폴더로 복원하면 keep>'
[[ $AFTER = delete || $AFTER = keep ]] || { echo '중단: AFTER는 delete 또는 keep입니다' >&2; exit 2; }
[[ $PLAIN_SHA256 =~ ^[0-9a-f]{64}$ && $OPEN = /* && ! -e $OPEN ]] || { echo '중단: PLAIN_SHA256의 형식이 다르거나 새 폴더가 이미 있습니다' >&2; exit 2; }
filled "$NAME" "$SHA256" "$OPEN" "$IMAGE"; files "$FAR/$NAME" "$KEY"
echo "$SHA256  $FAR/$NAME" | sha256sum -c
(umask 077; mkdir -- "$OPEN" "$OPEN/data")
clean() { rc=$?; trap "" INT TERM HUP; set +e
  [ $rc = 0 ] && [ $AFTER = keep ] || { rm -rf -- "$OPEN"; [ ! -e "$OPEN" ] || { [ $rc != 0 ] || rc=3; echo "주의: 평문이 남았습니다. 직접 지우세요: $OPEN" >&2; }; }; echo "종료 코드 $rc"; exit $rc; }
trap clean EXIT; trap 'exit 130' INT TERM HUP
(umask 077; /usr/bin/age -d -i "$KEY" -o "$OPEN/base.tar" "$FAR/$NAME")
echo "$PLAIN_SHA256  $OPEN/base.tar" | sha256sum -c || { echo '중단: 복호화한 백업이 PC3에서 검사한 백업과 다릅니다' >&2; exit 2; }
tar -xpf "$OPEN/base.tar" -C "$OPEN/data"; rm -- "$OPEN/base.tar"
docker run --rm --pull never --network none --user "$(id -u):$(id -g)" -v "$OPEN/data:/backup:ro" "$IMAGE" pg_verifybackup /backup
echo "OPEN_OK $NAME $AFTER"
)
