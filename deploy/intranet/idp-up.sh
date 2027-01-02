#!/usr/bin/env bash
# Bring up the intranet identity provider: Keycloak with its own PostgreSQL.
#
# Run on the IdP node. Re-runnable: it recreates the containers from the same
# pinned digests and the same secrets files, and never regenerates a password that
# already exists -- regenerating one would lock Keycloak out of its own database.
#
# Images are pinned by digest, not tag: a tag is a moving target, and an identity
# provider is the last place to accept one. The tags the digests resolved to on
# 2027-01-02 are recorded beside them so a human can tell what they are looking at.
#
# SECRETS NEVER APPEAR IN ARGV OR IN THE CONTAINER CONFIG.
# "docker run -e PASSWORD=$SECRET" leaks twice: once into the host process list
# while it runs, and then permanently into "docker inspect" output, which is
# readable by anyone who can reach the daemon. So:
#   * PostgreSQL reads POSTGRES_PASSWORD_FILE;
#   * Keycloak starts through a launcher that sources a mounted file and execs
#     kc.sh, so KC_DB_PASSWORD and the bootstrap admin password exist only inside
#     the process, never in Config.Env.
#
# EACH CONTAINER GETS ONLY THE FILES IT NEEDS, mounted one by one. Mounting the
# whole secrets directory into both would hand the database container the
# Keycloak bootstrap admin password -- a credential it has no use for, in a
# container whose job is to serve one database to one client. The database sees
# exactly one file; Keycloak sees its own env file and the launcher.
# tests/core/test_idp_scripts_keep_secrets_out_of_argv.py fails if this regresses.
#
# THE 0700/0400/0500 MODES DEPEND ON A UID COINCIDENCE, and it is worth stating.
# These files are owned by the host user (uid 1000 on this node) and the Keycloak
# image runs as uid 1000, so the container reads them as their owner. The PostgreSQL
# image starts as root and drops to postgres afterwards, so root reads db-password
# before the step-down regardless of mode. On a host where the login user is not
# uid 1000, Keycloak would be unable to read its own secrets and would fail to start
# -- loudly, not silently, but the cause would be non-obvious. Fixing that properly
# means aligning the ownership rather than loosening the mode.
#
# TLS only. Supply the approved DNS name, public root CA and server certificate directory.
set +x
set -euo pipefail

KEYCLOAK_IMAGE="${SV_IDP_IMAGE:-quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165}"  # 26.8.4
POSTGRES_IMAGE="${SV_IDP_DB_IMAGE:-postgres@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93}"          # 16.16-alpine
SV_IDP_HOME="${SV_IDP_HOME:-$HOME/.sv-idp}"
NETWORK="${SV_IDP_NETWORK:-sv-idp-net}"
VOLUME="${SV_IDP_VOLUME:-sv-idp-db-data}"
DB_CONTAINER="${SV_IDP_DB_CONTAINER:-sv-idp-db}"
CONTAINER="${SV_IDP_CONTAINER:-sv-idp}"
# Every container this script creates carries this label, and it refuses to remove
# a container carrying somebody else's. Other projects run on these nodes.
OWNER="${SV_IDP_OWNER:-card152-intranet-idp}"
OWNER_KEY="sv.owner"

# The issuer Keycloak advertises. Every token carries it and the control plane
# compares it byte for byte, so changing this is a coordinated change: see the
# TLS cutover step in the runbook.
HOSTNAME_URL="${SV_IDP_HOSTNAME_URL:?HTTPS issuer required}"
CERT_DIR="${SV_IDP_CERT_DIR:?TLS certificate directory required}"
HTTPS_PORT="${SV_IDP_HTTPS_PORT:-443}"
: "${S0_LOGIN_HOST:?approved login DNS name required}" "${S0_CA:?public root CA required}"
[[ "$S0_LOGIN_HOST" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]]
[[ "$HOSTNAME_URL" == "https://$S0_LOGIN_HOST" || "$HOSTNAME_URL" == "https://$S0_LOGIN_HOST:"[0-9]* ]]
[[ "$HOSTNAME_URL" =~ ^https://[a-z0-9.-]+(:[0-9]{1,5})?$ ]]
[[ "$HTTPS_PORT" =~ ^([0-9.]+:)?[0-9]{1,5}$ ]]
[[ -s "$S0_CA" && -s "$CERT_DIR/server-key.pem" && -s "$CERT_DIR/server-chain.pem" ]]
openssl verify -no-CApath -no-CAstore -CAfile "$S0_CA" -untrusted "$CERT_DIR/server-chain.pem" \
  -purpose sslserver -verify_hostname "$S0_LOGIN_HOST" "$CERT_DIR/server-chain.pem" >/dev/null
cmp <(openssl x509 -in "$CERT_DIR/server-chain.pem" -pubkey -noout) \
    <(openssl pkey -in "$CERT_DIR/server-key.pem" -passin pass: -pubout)
chmod 700 "$CERT_DIR"
chmod 444 "$CERT_DIR/server-chain.pem"
chmod 400 "$CERT_DIR/server-key.pem"

umask 077
mkdir -p "$SV_IDP_HOME"
trust_dir="$(mktemp -d "$SV_IDP_HOME/.trust.XXXXXXXX")"
keytool -importcert -noprompt -storetype JKS -alias issuer -file "$S0_CA" \
  -keystore "$trust_dir/public.jks" -storepass public-only
chmod 444 "$trust_dir/public.jks"
mv -fT "$trust_dir/public.jks" "$SV_IDP_HOME/public.jks"
rmdir "$trust_dir"
SECRETS="$SV_IDP_HOME/secrets"
mkdir -p "$SECRETS"
chmod 700 "$SECRETS"

if [ ! -f "$SV_IDP_HOME/env" ]; then
  {
    printf 'SV_IDP_DB_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'SV_IDP_ADMIN_USER=%s\n' "${SV_IDP_ADMIN_USER:-sv-idp-admin}"
    printf 'SV_IDP_ADMIN_PASSWORD=%s\n' "$(openssl rand -hex 32)"
  } > "$SV_IDP_HOME/env"
  chmod 600 "$SV_IDP_HOME/env"
  echo "generated $SV_IDP_HOME/env (0600)"
fi
if [ ! -f "$SV_IDP_HOME/env-users" ]; then
  {
    printf 'SV_USER1=%s\n' "${SV_USER1:-sv.operator}"
    printf 'SV_USER1_PASSWORD=%s\n' "$(openssl rand -hex 24)"
    printf 'SV_USER2=%s\n' "${SV_USER2:-sv.viewer}"
    printf 'SV_USER2_PASSWORD=%s\n' "$(openssl rand -hex 24)"
  } > "$SV_IDP_HOME/env-users"
  chmod 600 "$SV_IDP_HOME/env-users"
  echo "generated $SV_IDP_HOME/env-users (0600)"
fi
set -a; . "$SV_IDP_HOME/env"; set +a

# Rewritten every run from the one source of truth, so the mounted copies can
# never drift from $SV_IDP_HOME/env. The previous run left them read-only, so make
# them writable again first -- a re-run must not fail on its own hardening.
chmod u+w "$SECRETS"/* 2>/dev/null || true
printf '%s' "$SV_IDP_DB_PASSWORD" > "$SECRETS/db-password"
{
  printf 'KC_DB_PASSWORD=%s\n' "$SV_IDP_DB_PASSWORD"
  printf 'KC_BOOTSTRAP_ADMIN_USERNAME=%s\n' "$SV_IDP_ADMIN_USER"
  printf 'KC_BOOTSTRAP_ADMIN_PASSWORD=%s\n' "$SV_IDP_ADMIN_PASSWORD"
} > "$SECRETS/keycloak.env"
chmod 400 "$SECRETS/db-password" "$SECRETS/keycloak.env"

# The launcher is not secret; the file it reads is. Keeping the export inside the
# container is what keeps the values out of Config.Env.
cat > "$SECRETS/keycloak-entry.sh" <<'LAUNCHER'
#!/bin/sh
set -eu
set -a
. /run/secrets/keycloak.env
set +a
exec /opt/keycloak/bin/kc.sh "$@"
LAUNCHER
chmod 500 "$SECRETS/keycloak-entry.sh"

# A container we did not create is never removed. An unlabelled container under
# our own name is one of ours from before labels existed, so that one we replace.
remove_if_ours() {
  name="$1"
  owner="$(docker inspect --format "{{index .Config.Labels \"$OWNER_KEY\"}}" "$name" 2>/dev/null || true)"
  if [ -n "$owner" ] && [ "$owner" != "$OWNER" ]; then
    echo "refusing to remove $name: owned by '$owner', not '$OWNER'" >&2
    exit 2
  fi
  docker rm -f "$name" >/dev/null 2>&1 || true
}

docker network inspect "$NETWORK" >/dev/null 2>&1 || docker network create "$NETWORK" >/dev/null
docker volume inspect "$VOLUME" >/dev/null 2>&1 || docker volume create "$VOLUME" >/dev/null

# The database is not published. Keycloak reaches it over the container network,
# and nothing else has any business talking to it.
remove_if_ours "$DB_CONTAINER"
docker run -d --name "$DB_CONTAINER" --network "$NETWORK" --restart unless-stopped \
  --label "$OWNER_KEY=$OWNER" \
  -e POSTGRES_DB=keycloak -e POSTGRES_USER=keycloak \
  -e POSTGRES_PASSWORD_FILE=/run/secrets/db-password \
  -v "$SECRETS/db-password:/run/secrets/db-password:ro" \
  -v "$VOLUME:/var/lib/postgresql/data" \
  "$POSTGRES_IMAGE" >/dev/null

for _ in $(seq 1 60); do
  docker exec "$DB_CONTAINER" pg_isready -U keycloak -d keycloak >/dev/null 2>&1 && break
  sleep 1
done

remove_if_ours "$CONTAINER"
# shellcheck disable=SC2086
docker run -d --name "$CONTAINER" --network "$NETWORK" --restart unless-stopped \
  --label "$OWNER_KEY=$OWNER" \
  -p "$HTTPS_PORT:8443" --add-host "$S0_LOGIN_HOST:127.0.0.1" \
  -v "$CERT_DIR:/run/certs:ro" -v "$SV_IDP_HOME/public.jks:/run/public.jks:ro" \
  -e KC_DB=postgres -e KC_DB_URL_HOST="$DB_CONTAINER" -e KC_DB_USERNAME=keycloak \
  -e KC_HEALTH_ENABLED=true \
  -v "$SECRETS/keycloak.env:/run/secrets/keycloak.env:ro" \
  -v "$SECRETS/keycloak-entry.sh:/run/secrets/keycloak-entry.sh:ro" \
  --entrypoint /run/secrets/keycloak-entry.sh \
  "$KEYCLOAK_IMAGE" \
  start --hostname="$HOSTNAME_URL" --hostname-strict=true --http-enabled=false --https-port=8443 \
  --https-certificate-file=/run/certs/server-chain.pem --https-certificate-key-file=/run/certs/server-key.pem >/dev/null

probe_host=127.0.0.1
if [[ "$HTTPS_PORT" == *:* && "$HTTPS_PORT" != 0.0.0.0:* ]]; then probe_host="${HTTPS_PORT%:*}"; fi
probe_port="${HTTPS_PORT##*:}"
for i in $(seq 1 120); do
  if [[ "$(curl -q --noproxy '*' --cacert "$S0_CA" --max-time 3 -s -o /dev/null -w '%{http_code}' \
      --resolve "$S0_LOGIN_HOST:$probe_port:$probe_host" "https://$S0_LOGIN_HOST:$probe_port/realms/master")" == 200 ]]; then
    echo "idp up after ${i}s, https on $HTTPS_PORT, issuing as $HOSTNAME_URL (HTTP disabled)"
    exit 0
  fi
  sleep 1
done
echo "idp did not answer" >&2
exit 1
