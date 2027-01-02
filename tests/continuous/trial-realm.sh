#!/usr/bin/env bash
# Configure the intranet Keycloak realm so it mints tokens inv.identity accepts.
#
# Run on the IdP node. Re-runnable, and re-runnable is the point: it re-applies the
# canonical values every time rather than only creating what is missing, because a
# relaxed setting leaves every object in place and a create-if-missing script would
# keep reporting success. It ends by reading the live configuration back and failing
# closed if anything drifted.
#
# The realm is not the interesting part -- the token shape is. inv.identity.verify
# is far stricter than a default OIDC client, and each setting below exists because
# the verifier refuses a token without it:
#
#   typ=at+jwt      header["typ"] must be at+jwt (RFC 9068), not the Keycloak default JWT
#   aud=sv-api      strict_aud forbids a list, so "account" must not be in the audience
#   client_id       "require" lists client_id; Keycloak emits azp instead
#   scope inv.api   the verifier refuses a token whose scope lacks inv.api, which needs
#                   both the default-scope assignment AND include.in.token.scope on the
#                   scope itself -- the assignment alone puts nothing in the token
#   exp-iat<=3600   accessTokenLifespan stays at 300s
#
# NO PASSWORD APPEARS IN ANY ARGV. The admin password is read inside the container
# from the mounted secrets file and handed to kcadm through KC_CLI_PASSWORD -- its
# interactive prompt is not usable here, because without a TTY kcadm refuses with
# "Console is not active". User passwords are sent as stdin JSON to the
# reset-password endpoint. tests/core/test_idp_scripts_keep_secrets_out_of_argv.py
# fails if this regresses.
set +x
set -euo pipefail

REALM="${SV_IDP_REALM:-saintvision}"
API_CLIENT="${SV_IDP_API_CLIENT:-sv-api}"
PORTAL_CLIENT="${SV_IDP_PORTAL_CLIENT:-sv-portal}"
SCOPE="${SV_IDP_SCOPE:-inv.api}"
CONTAINER="${SV_IDP_CONTAINER:-sv-idp}"
USERS_FILE="${SV_IDP_USERS_ENV:-$HOME/.sv-idp/env-users}"
SECRETS_IN_CONTAINER="${SV_IDP_CONTAINER_SECRETS:-/run/secrets/keycloak.env}"
# https, or loopback. A loopback redirect never leaves the machine, which is why
# native-app flows may use it; "http://portal.sv.lan" would carry codes over the LAN.
PORTAL_ORIGINS="${SV_IDP_PORTAL_ORIGINS:-https://portal.sv.lan http://localhost:3005}"
EMAIL_DOMAIN="${SV_IDP_EMAIL_DOMAIN:-sv.lan}"
TOKEN_LIFESPAN="${SV_IDP_TOKEN_LIFESPAN:-300}"
BROWSER_FLOW="${SV_IDP_BROWSER_FLOW:-browser}"
# TLS is required on the listener, independent of this realm setting.
SSL_REQUIRED="${SV_IDP_SSL_REQUIRED:-external}"
CHECKER="${SV_REALM_CHECKER:-}"
APPLY_MODE="${SV_IDP_APPLY_MODE:-full}"
# Optional and off by default: the one confidential client the external node observer uses
# for a client-credentials token. Unset, this script changes nothing it did not change before.
OBSERVER_CLIENT="${SV_IDP_OBSERVER_CLIENT:-}"
OBSERVER_ROLE="${SV_IDP_OBSERVER_ROLE:-inv-node-observer}"

case "$APPLY_MODE" in
  full|fresh-auth-only) ;;
  *)
    echo "unsupported SV_IDP_APPLY_MODE: expected full or fresh-auth-only" >&2
    exit 2
    ;;
esac

# The fresh-auth-only mode is the safe operational repair path: it never reads
# user credentials and never creates, updates, or resets a user.  It also
# refuses to create realm/client/scope prerequisites.  Operators can therefore
# re-assert the two token mappers and the two browser execution references
# without widening the change into account or client administration.
if [ "$APPLY_MODE" = "full" ]; then
  set -a; . "$USERS_FILE"; set +a
fi

# -i only where a heredoc feeds kcadm. Without that split, a "docker exec -i"
# with no input of its own swallows the rest of this script when it is piped
# into bash -s, and the run stops after the login line with no error.
kc() { docker exec "$CONTAINER" /opt/keycloak/bin/kcadm.sh "$@"; }
kc_in() { docker exec -i "$CONTAINER" /opt/keycloak/bin/kcadm.sh "$@"; }
csv() { kc "$@" --format csv --noquotes; }

# The admin password is read from the mounted 0400 file INSIDE the container and
# handed to kcadm through KC_CLI_PASSWORD, which is kcadm's own documented
# alternative to --password. What this achieves, precisely:
#   * nothing on the host command line, so it is not in the host process list;
#   * nothing in "docker run -e", so it is not in Config.Env and not in the
#     permanent record "docker inspect" returns;
#   * nothing in any argv, so no process list on either side shows it.
# It is in the environment of that one short-lived process, readable through
# /proc by uid 1000 in this container -- the same uid that can already read the
# mounted file, so this adds no reader. kcadm's interactive prompt is not an
# option here: without a TTY it refuses with "Console is not active".
: "${S0_LOGIN_HOST:?approved login DNS name required}"
[[ "$S0_LOGIN_HOST" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]]
docker exec "$CONTAINER" sh -c '
  set -eu
  test -s /run/public.jks
  found=no
  while read -r ip host rest; do
    if [ "$host" = "$1" ]; then
      [ "$ip" = 127.0.0.1 ] || exit 2
      found=yes
    fi
  done < /etc/hosts
  [ "$found" = yes ] || exit 2
  /opt/keycloak/bin/kcadm.sh config truststore --trustpass public-only /run/public.jks
  . "$2"
  KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD" \
    /opt/keycloak/bin/kcadm.sh config credentials \
      --server "https://$1:8443" --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"
' sh "$S0_LOGIN_HOST" "$SECRETS_IN_CONTAINER" >/dev/null

if [ "$APPLY_MODE" = "full" ]; then
  if ! kc get "realms/$REALM" --fields realm >/dev/null 2>&1; then
    kc create realms -s "realm=$REALM" -s enabled=true
  fi
  # Re-asserted every run, not only on create. The verifier refuses exp - iat > 3600,
  # so a widened lifespan is a broken realm that still has all the right objects in it,
  # and a "create if missing" script would keep reporting success.
  kc update "realms/$REALM" -s enabled=true -s "accessTokenLifespan=$TOKEN_LIFESPAN" \
    -s "sslRequired=$SSL_REQUIRED"
elif ! kc get "realms/$REALM" --fields realm >/dev/null 2>&1; then
  echo "fresh-auth-only refuses to create missing realm: $REALM" >&2
  exit 2
fi

client_id_of() { csv get clients -r "$REALM" -q "clientId=$1" --fields id | head -1; }

# The API client exists only to name an audience; it never logs anyone in.
if [ -z "$(client_id_of "$API_CLIENT")" ]; then
  if [ "$APPLY_MODE" = "full" ]; then
    kc create clients -r "$REALM" -s "clientId=$API_CLIENT" -s enabled=true
  else
    echo "fresh-auth-only refuses to create missing client: $API_CLIENT" >&2
    exit 2
  fi
fi
API_ID="$(client_id_of "$API_CLIENT")"
if [ "$APPLY_MODE" = "full" ]; then
  kc update "clients/$API_ID" -r "$REALM" -s enabled=true -s publicClient=false \
    -s standardFlowEnabled=false -s directAccessGrantsEnabled=false \
    -s implicitFlowEnabled=false -s serviceAccountsEnabled=false
fi

# The portal is a browser client: public, so PKCE S256 is mandatory, and no
# direct access grants -- a password grant from a public client is a credential
# funnel, and the code below turns it off on every run in case someone enabled it.
if [ -z "$(client_id_of "$PORTAL_CLIENT")" ]; then
  if [ "$APPLY_MODE" = "full" ]; then
    kc create clients -r "$REALM" -s "clientId=$PORTAL_CLIENT" -s enabled=true \
      -s publicClient=true -s standardFlowEnabled=true
  else
    echo "fresh-auth-only refuses to create missing client: $PORTAL_CLIENT" >&2
    exit 2
  fi
fi
PORTAL_ID="$(client_id_of "$PORTAL_CLIENT")"

if [ "$APPLY_MODE" = "full" ]; then
  redirects=""; origins=""
  for origin in $PORTAL_ORIGINS; do
    redirects="$redirects\"$origin/*\","; origins="$origins\"$origin\","
  done
  kc_in update "clients/$PORTAL_ID" -r "$REALM" -f - <<JSON
{
  "enabled": true,
  "publicClient": true,
  "standardFlowEnabled": true,
  "directAccessGrantsEnabled": false,
  "implicitFlowEnabled": false,
  "serviceAccountsEnabled": false,
  "redirectUris": [${redirects%,}],
  "webOrigins": [${origins%,}],
  "attributes": {
    "pkce.code.challenge.method": "S256",
    "access.token.header.type.rfc9068": "true"
  }
}
JSON
fi

mapper_id() { csv get "clients/$PORTAL_ID/protocol-mappers/models" -r "$REALM" --fields id,name \
  | awk -F, -v want="$1" '$2 == want {print $1}' | head -1; }

# Created if absent, then overwritten either way: a mapper that stopped writing to
# the access token is still a mapper, and "create if missing" would leave it alone.
if [ "$APPLY_MODE" = "full" ]; then
  if [ -z "$(mapper_id "$API_CLIENT-audience")" ]; then
    kc_in create "clients/$PORTAL_ID/protocol-mappers/models" -r "$REALM" -f - <<JSON
{"name": "$API_CLIENT-audience", "protocol": "openid-connect",
 "protocolMapper": "oidc-audience-mapper",
 "config": {"included.client.audience": "$API_CLIENT",
            "access.token.claim": "true", "id.token.claim": "false"}}
JSON
  fi
  AUDIENCE_MAPPER_ID="$(mapper_id "$API_CLIENT-audience")"
  kc_in update "clients/$PORTAL_ID/protocol-mappers/models/$AUDIENCE_MAPPER_ID" -r "$REALM" -f - <<JSON
{"id": "$AUDIENCE_MAPPER_ID", "name": "$API_CLIENT-audience", "protocol": "openid-connect",
 "protocolMapper": "oidc-audience-mapper",
 "config": {"included.client.audience": "$API_CLIENT",
            "access.token.claim": "true", "id.token.claim": "false"}}
JSON
fi

# inv.identity requires a client_id claim; Keycloak emits azp and nothing else.
if [ "$APPLY_MODE" = "full" ]; then
  if [ -z "$(mapper_id "client-id")" ]; then
    kc_in create "clients/$PORTAL_ID/protocol-mappers/models" -r "$REALM" -f - <<JSON
{"name": "client-id", "protocol": "openid-connect",
 "protocolMapper": "oidc-hardcoded-claim-mapper",
 "config": {"claim.name": "client_id", "claim.value": "$PORTAL_CLIENT",
            "jsonType.label": "String",
            "access.token.claim": "true", "id.token.claim": "false"}}
JSON
  fi
  CLIENT_ID_MAPPER_ID="$(mapper_id "client-id")"
  kc_in update "clients/$PORTAL_ID/protocol-mappers/models/$CLIENT_ID_MAPPER_ID" -r "$REALM" -f - <<JSON
{"id": "$CLIENT_ID_MAPPER_ID", "name": "client-id", "protocol": "openid-connect",
 "protocolMapper": "oidc-hardcoded-claim-mapper",
 "config": {"claim.name": "client_id", "claim.value": "$PORTAL_CLIENT",
            "jsonType.label": "String",
            "access.token.claim": "true", "id.token.claim": "false"}}
JSON
fi

# The release-acceptance boundary never decodes an unverified token to recover
# these values.  auth_time comes from Keycloak's server-side user-session note;
# AMR comes from the completed authenticator execution references configured
# below.  Both mappers write access tokens only.  Keycloak 26 also assigns a
# realm-wide "basic" scope with an auth_time mapper.  This client-local mapper
# deliberately pins the same AUTH_TIME source, so the contract does not depend
# on realm-default-scope membership; both writers produce the same scalar.
if [ -z "$(mapper_id "fresh-auth-time")" ]; then
  kc_in create "clients/$PORTAL_ID/protocol-mappers/models" -r "$REALM" -f - <<JSON
{"name": "fresh-auth-time", "protocol": "openid-connect",
 "protocolMapper": "oidc-usersessionmodel-note-mapper",
 "config": {"user.session.note": "AUTH_TIME", "claim.name": "auth_time",
            "jsonType.label": "long", "access.token.claim": "true",
            "id.token.claim": "false", "userinfo.token.claim": "false"}}
JSON
fi
AUTH_TIME_MAPPER_ID="$(mapper_id "fresh-auth-time")"
kc_in update "clients/$PORTAL_ID/protocol-mappers/models/$AUTH_TIME_MAPPER_ID" -r "$REALM" -f - <<JSON
{"id": "$AUTH_TIME_MAPPER_ID", "name": "fresh-auth-time", "protocol": "openid-connect",
 "protocolMapper": "oidc-usersessionmodel-note-mapper",
 "config": {"user.session.note": "AUTH_TIME", "claim.name": "auth_time",
            "jsonType.label": "long", "access.token.claim": "true",
            "id.token.claim": "false", "userinfo.token.claim": "false"}}
JSON

if [ -z "$(mapper_id "fresh-auth-amr")" ]; then
  kc_in create "clients/$PORTAL_ID/protocol-mappers/models" -r "$REALM" -f - <<JSON
{"name": "fresh-auth-amr", "protocol": "openid-connect",
 "protocolMapper": "oidc-amr-mapper",
 "config": {"access.token.claim": "true", "id.token.claim": "false",
            "lightweight.claim": "false"}}
JSON
fi
AMR_MAPPER_ID="$(mapper_id "fresh-auth-amr")"
kc_in update "clients/$PORTAL_ID/protocol-mappers/models/$AMR_MAPPER_ID" -r "$REALM" -f - <<JSON
{"id": "$AMR_MAPPER_ID", "name": "fresh-auth-amr", "protocol": "openid-connect",
 "protocolMapper": "oidc-amr-mapper",
 "config": {"access.token.claim": "true", "id.token.claim": "false",
            "lightweight.claim": "false"}}
JSON

# Keycloak's AMR mapper reports only completed executions that have an explicit
# RFC 8176 reference.  The default browser flow has password and conditional OTP
# executions; pin both to the 300-second step-up window.  Hardware/software key
# values remain supported by the server policy, but are not claimed here because
# this realm does not yet configure such an execution.
BROWSER_EXECUTIONS="$(kc get "authentication/flows/$BROWSER_FLOW/executions" -r "$REALM")"
execution_info() {
  printf '%s' "$BROWSER_EXECUTIONS" | python3 -c '
import json, sys
provider = sys.argv[1]
matches = [item for item in json.load(sys.stdin) if item.get("providerId") == provider]
if len(matches) != 1:
    raise SystemExit(f"expected one {provider} execution, found {len(matches)}")
item = matches[0]
print(item.get("id", "") + "\t" + (item.get("authenticationConfig") or ""))
' "$1"
}

ensure_execution_reference() {
  provider="$1"; reference="$2"; alias="$3"
  info="$(execution_info "$provider")"
  execution_id="${info%%$'\t'*}"
  config_id="${info#*$'\t'}"
  if [ -z "$execution_id" ]; then
    echo "refusing to report success: $provider execution has no id" >&2
    exit 2
  fi
  if [ -z "$config_id" ]; then
    kc_in create "authentication/executions/$execution_id/config" -r "$REALM" -f - >/dev/null <<JSON
{"alias": "$alias", "config": {"default.reference.value": "$reference",
 "default.reference.maxAge": "300"}}
JSON
    BROWSER_EXECUTIONS="$(kc get "authentication/flows/$BROWSER_FLOW/executions" -r "$REALM")"
    info="$(execution_info "$provider")"
    config_id="${info#*$'\t'}"
  fi
  if [ -z "$config_id" ]; then
    echo "refusing to report success: $provider reference config was not created" >&2
    exit 2
  fi
  kc_in update "authentication/config/$config_id" -r "$REALM" -f - >/dev/null <<JSON
{"id": "$config_id", "alias": "$alias",
 "config": {"default.reference.value": "$reference", "default.reference.maxAge": "300"}}
JSON
  printf '%s' "$config_id"
}

PWD_REFERENCE_CONFIG_ID="$(ensure_execution_reference "auth-username-password-form" "pwd" "sv-amr-pwd")"
OTP_REFERENCE_CONFIG_ID="$(ensure_execution_reference "auth-otp-form" "otp" "sv-amr-otp")"

# strict_aud forbids an audience list, and the built-in "roles" scope adds
# "account" through its audience-resolve mapper. Drop the scope, not the mapper:
# the mapper lives in a realm-wide scope other clients may still want.
if [ "$APPLY_MODE" = "full" ]; then
  ROLES_ID="$(csv get "clients/$PORTAL_ID/default-client-scopes" -r "$REALM" --fields id,name \
    | awk -F, '$2 == "roles" {print $1}' | head -1)"
  if [ -n "$ROLES_ID" ]; then
    kc delete "clients/$PORTAL_ID/default-client-scopes/$ROLES_ID" -r "$REALM"
  fi
fi

scope_id() { csv get client-scopes -r "$REALM" --fields id,name \
  | awk -F, -v want="$1" '$2 == want {print $1}' | head -1; }

if [ -z "$(scope_id "$SCOPE")" ]; then
  if [ "$APPLY_MODE" = "full" ]; then
    kc_in create client-scopes -r "$REALM" -f - <<JSON
{"name": "$SCOPE", "protocol": "openid-connect",
 "attributes": {"include.in.token.scope": "true", "display.on.consent.screen": "false"}}
JSON
  else
    echo "fresh-auth-only refuses to create missing client scope: $SCOPE" >&2
    exit 2
  fi
fi
SCOPE_ID="$(scope_id "$SCOPE")"
# Re-applied every run. Assigning the scope to the client is not enough: with
# include.in.token.scope false the scope is assigned and the token still has no
# inv.api in it, so the verifier answers 401 while this script reports success.
if [ "$APPLY_MODE" = "full" ]; then
  kc_in update "client-scopes/$SCOPE_ID" -r "$REALM" -f - <<JSON
{"id": "$SCOPE_ID", "name": "$SCOPE", "protocol": "openid-connect",
 "attributes": {"include.in.token.scope": "true", "display.on.consent.screen": "false"}}
JSON
  if ! csv get "clients/$PORTAL_ID/default-client-scopes" -r "$REALM" --fields name \
    | grep -qx "$SCOPE"; then
    kc update "clients/$PORTAL_ID/default-client-scopes/$SCOPE_ID" -r "$REALM"
  fi
fi

# The node observer: one confidential client with a service account, and nothing else.
#
# It touches only its own client. The API and portal clients above are applied exactly as
# without it. The token it mints must pass inv.identity.verify_service: the same issuer,
# audience (sv-api), RFC 9068 header and inv.api scope as a person's token, plus
#   client_id   hardcoded to this client (Keycloak's azp names it too, and both must agree)
#   inv_service_roles  exactly [inv-node-observer], from this client's own role, so no role
#                      of sv-api or sv-portal is created, changed or reused
# and no auth_time/AMR mapper, because no person ever logs in through it. The client secret
# is generated by Keycloak and never printed here; the operator copies it to the observer
# host's restricted file (docs: AC-11 external observer reader).
if [ -n "$OBSERVER_CLIENT" ]; then
  if [ "$APPLY_MODE" != "full" ]; then
    echo "the node observer client is applied in full mode only" >&2
    exit 2
  fi
  if [ "$OBSERVER_CLIENT" = "$API_CLIENT" ] || [ "$OBSERVER_CLIENT" = "$PORTAL_CLIENT" ]; then
    echo "the node observer client must be its own client" >&2
    exit 2
  fi
  if [ -z "$(client_id_of "$OBSERVER_CLIENT")" ]; then
    kc create clients -r "$REALM" -s "clientId=$OBSERVER_CLIENT" -s enabled=true \
      -s publicClient=false -s serviceAccountsEnabled=true -s standardFlowEnabled=false
  fi
  OBSERVER_ID="$(client_id_of "$OBSERVER_CLIENT")"
  kc_in update "clients/$OBSERVER_ID" -r "$REALM" -f - <<JSON
{
  "enabled": true,
  "publicClient": false,
  "bearerOnly": false,
  "clientAuthenticatorType": "client-secret",
  "standardFlowEnabled": false,
  "directAccessGrantsEnabled": false,
  "implicitFlowEnabled": false,
  "serviceAccountsEnabled": true,
  "redirectUris": [],
  "webOrigins": [],
  "attributes": {
    "access.token.header.type.rfc9068": "true",
    "access.token.lifespan": "300",
    "client_credentials.use_refresh_token": "false",
    "use.refresh.tokens": "false"
  }
}
JSON
  if ! kc get "clients/$OBSERVER_ID/roles/$OBSERVER_ROLE" -r "$REALM" >/dev/null 2>&1; then
    kc create "clients/$OBSERVER_ID/roles" -r "$REALM" -s "name=$OBSERVER_ROLE"
  fi

  observer_mapper_id() { csv get "clients/$OBSERVER_ID/protocol-mappers/models" -r "$REALM" \
    --fields id,name | awk -F, -v want="$1" '$2 == want {print $1}' | head -1; }
  ensure_observer_mapper() {
    name="$1"; body="$2"
    if [ -z "$(observer_mapper_id "$name")" ]; then
      printf '%s' "{\"name\": \"$name\", $body}" \
        | kc_in create "clients/$OBSERVER_ID/protocol-mappers/models" -r "$REALM" -f -
    fi
    mapper="$(observer_mapper_id "$name")"
    printf '%s' "{\"id\": \"$mapper\", \"name\": \"$name\", $body}" \
      | kc_in update "clients/$OBSERVER_ID/protocol-mappers/models/$mapper" -r "$REALM" -f -
  }
  ensure_observer_mapper "$API_CLIENT-audience" '"protocol": "openid-connect",
 "protocolMapper": "oidc-audience-mapper",
 "config": {"included.client.audience": "'"$API_CLIENT"'",
            "access.token.claim": "true", "id.token.claim": "false"}'
  ensure_observer_mapper "client-id" '"protocol": "openid-connect",
 "protocolMapper": "oidc-hardcoded-claim-mapper",
 "config": {"claim.name": "client_id", "claim.value": "'"$OBSERVER_CLIENT"'",
            "jsonType.label": "String",
            "access.token.claim": "true", "id.token.claim": "false"}'
  ensure_observer_mapper "service-role" '"protocol": "openid-connect",
 "protocolMapper": "oidc-usermodel-client-role-mapper",
 "config": {"usermodel.clientRoleMapping.clientId": "'"$OBSERVER_CLIENT"'",
            "claim.name": "inv_service_roles", "jsonType.label": "String",
            "multivalued": "true", "access.token.claim": "true",
            "id.token.claim": "false", "userinfo.token.claim": "false"}'

  # Same audience rule as the portal: the roles scope would add "account" to aud.
  OBSERVER_ROLES_SCOPE="$(csv get "clients/$OBSERVER_ID/default-client-scopes" -r "$REALM" \
    --fields id,name | awk -F, '$2 == "roles" {print $1}' | head -1)"
  if [ -n "$OBSERVER_ROLES_SCOPE" ]; then
    kc delete "clients/$OBSERVER_ID/default-client-scopes/$OBSERVER_ROLES_SCOPE" -r "$REALM"
  fi
  if ! csv get "clients/$OBSERVER_ID/default-client-scopes" -r "$REALM" --fields name \
    | grep -qx "$SCOPE"; then
    kc update "clients/$OBSERVER_ID/default-client-scopes/$SCOPE_ID" -r "$REALM"
  fi

  # The service account holds this client's observer role and no other role of this client.
  OBSERVER_ACCOUNT="$(csv get "clients/$OBSERVER_ID/service-account-user" -r "$REALM" \
    --fields id | head -1)"
  if [ -z "$OBSERVER_ACCOUNT" ]; then
    echo "refusing to report success: $OBSERVER_CLIENT has no service account user" >&2
    exit 2
  fi
  kc add-roles -r "$REALM" --uid "$OBSERVER_ACCOUNT" --cclientid "$OBSERVER_CLIENT" \
    --rolename "$OBSERVER_ROLE"
fi

if [ "$APPLY_MODE" = "full" ]; then
  for pair in "$SV_USER1:$SV_USER1_PASSWORD" "$SV_USER2:$SV_USER2_PASSWORD"; do
  username="${pair%%:*}"; password="${pair#*:}"
  if [ -z "$(csv get users -r "$REALM" -q "username=$username" --fields id | head -1)" ]; then
    kc create users -r "$REALM" -s "username=$username" -s enabled=true
  fi
  uid="$(csv get users -r "$REALM" -q "username=$username" --fields id | head -1)"
  # A user with no profile trips the VERIFY_PROFILE required action, and every grant
  # then fails with "Account is not fully set up" -- which reads like a realm fault
  # rather than a missing surname. Fill the profile and clear the actions.
  kc_in update "users/$uid" -r "$REALM" -f - <<JSON
{"enabled": true, "emailVerified": true, "requiredActions": [],
 "email": "$username@$EMAIL_DOMAIN",
 "firstName": "${username%%.*}", "lastName": "${username#*.}"}
JSON
  # reset-password over stdin, so the value is in no argv. "kcadm set-password
  # --new-password X" would put it in both the host and the container process list.
  kc_in update "users/$uid/reset-password" -r "$REALM" -f - <<JSON
{"type": "password", "value": "$password", "temporary": false}
JSON
  done
fi

# Setting the realm is not the same as knowing it is still set. Read the live
# configuration back and judge it; an admin-console click that relaxes any of this
# leaves every object in place, so only a read-back catches it.
if [ -z "$CHECKER" ]; then
  for candidate in "$(dirname "${BASH_SOURCE[0]}")/../../tools/check_idp_realm_config.py" \
                   "$HOME/.sv-idp/bin/check_idp_realm_config.py"; do
    [ -f "$candidate" ] && CHECKER="$candidate" && break
  done
fi
if [ -z "$CHECKER" ]; then
  echo "refusing to report success: check_idp_realm_config.py not found." \
       "Set SV_REALM_CHECKER to its path." >&2
  exit 2
fi

SNAPSHOT="$(
  {
    kc get "realms/$REALM"
    kc get "clients/$API_ID" -r "$REALM"
    kc get "clients/$PORTAL_ID" -r "$REALM"
    kc get "clients/$PORTAL_ID/default-client-scopes" -r "$REALM"
    kc get "client-scopes/$SCOPE_ID" -r "$REALM"
    kc get "authentication/config/$PWD_REFERENCE_CONFIG_ID" -r "$REALM"
    kc get "authentication/config/$OTP_REFERENCE_CONFIG_ID" -r "$REALM"
    if [ -n "$OBSERVER_CLIENT" ]; then
      kc get "clients/$OBSERVER_ID" -r "$REALM"
      kc get "clients/$OBSERVER_ID/default-client-scopes" -r "$REALM"
      kc get "users/$OBSERVER_ACCOUNT/role-mappings/clients/$OBSERVER_ID" -r "$REALM"
      kc get "users/$OBSERVER_ACCOUNT/role-mappings/realm/composite" -r "$REALM"
    fi
  } | python3 -c '
import json, sys
# kcadm prints one JSON document per call; read them in order.
decoder, text, at, documents = json.JSONDecoder(), sys.stdin.read(), 0, []
while at < len(text):
    while at < len(text) and text[at].isspace():
        at += 1
    if at >= len(text):
        break
    value, at = decoder.raw_decode(text, at)
    documents.append(value)
realm, api, portal, scopes, scope, password_ref, otp_ref = documents[:7]
portal["defaultClientScopes"] = [s.get("name") for s in scopes]
snapshot = {"realm": realm,
            "clients": {api["clientId"]: api, portal["clientId"]: portal},
            "clientScopes": {scope["name"]: scope},
            "authenticatorReferences": {
                "auth-username-password-form": password_ref,
                "auth-otp-form": otp_ref}}
if len(documents) == 11:
    observer, observer_scopes, observer_roles, realm_roles = documents[7:]
    observer["defaultClientScopes"] = [s.get("name") for s in observer_scopes]
    observer["serviceAccountClientRoles"] = sorted(r.get("name") for r in observer_roles)
    observer["serviceAccountRealmRoles"] = sorted(r.get("name") for r in realm_roles)
    snapshot["clients"][observer["clientId"]] = observer
elif len(documents) != 7:
    raise SystemExit("unexpected realm snapshot")
print(json.dumps(snapshot))
'
)"

OBSERVER_ARGS=()
if [ -n "$OBSERVER_CLIENT" ]; then
  OBSERVER_ARGS=(--observer-client "$OBSERVER_CLIENT" --observer-role "$OBSERVER_ROLE")
fi
printf "%s" "$SNAPSHOT" | python3 "$CHECKER" --realm "$REALM" \
  --api-client "$API_CLIENT" --portal-client "$PORTAL_CLIENT" --scope "$SCOPE" \
  ${OBSERVER_ARGS[@]+"${OBSERVER_ARGS[@]}"}
