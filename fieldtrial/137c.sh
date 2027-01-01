( start || exit
PRESERVE_DB='<결과의 preserved>' ORIG_CONNLIMIT='<결과의 preservedConnectionLimit>' SWAPBACK='<rollback-01b1-swapback.sh의 절대 경로>'
filled "$PRESERVE_DB" "$ORIG_CONNLIMIT"; files "$SWAPBACK"
[[ $PRESERVE_DB =~ ^saintvision_preserved_[0-9]{8}_[0-9]{6}$ ]] || { echo '중단: 보관 DB 이름이 아닙니다' >&2; exit 2; }
echo "8fc0fab42b9b483d600aff8265b4a3a4e8f3f517bf1d6e2c7e57f92098862c65  $SWAPBACK" | sha256sum -c
names="$(docker ps --format '{{.Names}}')" || { echo '중단: 켜진 컨테이너를 조회하지 못했습니다' >&2; exit 2; }
! grep -Exq 'saintvision-(control-plane|worker|observer)|control-plane-approval-only' <<<"$names" || { echo '중단: 켜진 서버가 있습니다' >&2; exit 2; }
sure '되돌린 DB를 치우고 보관한 DB를 다시 씁니다' "$PRESERVE_DB" '되돌린 결과가 잘못됐습니다' env PRESERVE_DB="$PRESERVE_DB" ORIG_CONNLIMIT="$ORIG_CONNLIMIT" bash "$SWAPBACK"
)
