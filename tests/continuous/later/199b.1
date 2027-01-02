( start || exit
umask 077
ISSUER=''; LOGIN_CA=''; DIR=''; API_SHA=''; OUT=''
filled "$ISSUER" "$LOGIN_CA" "$DIR" "$API_SHA" "$OUT"
[[ $EUID == 0 && $OUT = /* && $API_SHA =~ ^[a-f0-9]{64}$ && $APPROVED_SHA =~ ^[a-f0-9]{40}$ ]]
files "$LOGIN_CA" "$DIR/api.json"
mkdir -m700 -- "$OUT"
printf '%s  %s\n' "$API_SHA" "$DIR/api.json" | sha256sum -c -
[[ $(docker inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' saintvision-control-plane) = "$APPROVED_SHA" ]]
docker exec saintvision-control-plane cat /run/saintvision/api.json | cmp - "$DIR/api.json"
jq -e --arg i "$ISSUER" --arg o https://127.0.0.1:18443 '.business == true and .identity.issuer==$i and .identity.audience=="sv-api" and .identity.client_ids==["sv-portal"] and .approvalLogin.portalOrigin==$o and (.allowedOrigins|index($o)!=null)' "$DIR/api.json" >/dev/null
J=$(jq -er .identity.jwks_file "$DIR/api.json")
[[ $J =~ ^/run/saintvision/[a-zA-Z0-9_.-]+$ ]]
docker exec saintvision-control-plane cat "$J" > "$OUT/expected.json"
jq -e --arg i "$ISSUER" '.issuer==$i and .expiresAt>(now+3600) and .expiresAt<=(now+604800)' "$OUT/expected.json" >/dev/null
curl --proto '=https' -fsS --noproxy '*' --cacert "$LOGIN_CA" "$ISSUER/.well-known/openid-configuration" -o "$OUT/discovery.json"
curl --proto '=https' -fsS --noproxy '*' --cacert "$LOGIN_CA" "$ISSUER/protocol/openid-connect/certs" -o "$OUT/live.json"
"$PYTHON_BIN" -B "$REPO/tools/render_portal_idp_config.py" render --profile cutover --issuer "$ISSUER" --redirect-uri https://127.0.0.1:18443/callback --discovery-file "$OUT/discovery.json" --live-jwks-file "$OUT/live.json" --jwks-file "$OUT/expected.json" --out-dir "$OUT/public"
sha256sum "$OUT/public/auth-config.js"
)
