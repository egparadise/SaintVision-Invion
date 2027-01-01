#!/usr/bin/env bash
# Run after OTP enrollment, with a pre-authenticated kcadm session.
# Create only the isolated client and flow. Never modify the realm login
# flow, OTP policy, user credentials or portal. Leave disabled on failure.
set +x
set -euo pipefail
umask 077
kc() { "$KC" "$@"; }
rkc() { local op=$1 path=$2; shift 2; kc "$op" "$path" -r "$REALM" "$@"; }
FLOW=sv-approval-browser
ACTION=authentication/required-actions/CONFIGURE_TOTP
(
 set -euo pipefail
 : "${KC:?}" "${REALM:?}" "${OWNER_ID:?}" "${PRIVATE:?}" "${ORIGIN:?}"
 [[ "$ORIGIN" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ && "$PRIVATE" == /* && ! -L "$PRIVATE" ]]
 [[ "$(stat -c '%u:%a' "$PRIVATE")" == "$EUID:700" ]]
 set -C
 kc get "realms/$REALM" --fields otpPolicyType,otpPolicyCodeReusable > "$PRIVATE/policy.json"
 jq -e '.otpPolicyType=="totp" and .otpPolicyCodeReusable==false' "$PRIVATE/policy.json" >/dev/null
 rkc get "$ACTION" > "$PRIVATE/action.json"
 rkc get "users/$OWNER_ID" --fields requiredActions > "$PRIVATE/required.json"
 rkc get clients -q clientId=sv-approval | jq -e 'length==0' >/dev/null
 rkc get authentication/flows | jq -e --arg f "$FLOW" 'all(.[]; .alias!=$f)' >/dev/null
 rkc get client-scopes | jq -er '[.[]|select(.name=="inv.api" and .attributes["include.in.token.scope"]=="true")]|if length==1 then .[0].id else error("scope") end' > "$PRIVATE/scope"
)
(
 set -euo pipefail
 rkc get "$ACTION" | jq -e '.enabled==false and .defaultAction==false' >/dev/null
 rkc get "users/$OWNER_ID/credentials" --fields type | jq -e 'any(.[]; .type=="otp")' >/dev/null
)
(
 set -euo pipefail
 set -C
 F=$(rkc create authentication/flows -i -s "alias=$FLOW" -s providerId=basic-flow -s topLevel=true -s builtIn=false)
 test -n "$F"
 printf '%s\n' "$F" > "$PRIVATE/flow"
 for pair in auth-username-password-form:pwd:10 auth-otp-form:otp:20; do
   IFS=: read -r provider ref priority <<< "$pair"
   rkc create authentication/executions -s "parentFlow=$F" -s "authenticator=$provider" -s authenticatorFlow=false -s requirement=REQUIRED -s "priority=$priority"
   E=$(rkc get "authentication/flows/$FLOW/executions" | jq -er --arg p "$provider" '[.[]|select(.providerId==$p and .requirement=="REQUIRED")]|if length==1 then .[0].id else error("execution") end')
   jq -n --arg ref "$ref" '{alias:("sv-approval-"+$ref),config:{"default.reference.value":$ref,"default.reference.maxAge":"300"}}' |
     rkc create "authentication/executions/$E/config" -f -
 done
 rkc get "authentication/flows/$FLOW/executions" | jq -e 'map(.providerId)==["auth-username-password-form","auth-otp-form"] and all(.[];.requirement=="REQUIRED")' >/dev/null
 C=$(jq -n --arg f "$F" --arg o "$ORIGIN" '{clientId:"sv-approval",protocol:"openid-connect",publicClient:true,enabled:false,standardFlowEnabled:true,directAccessGrantsEnabled:false,implicitFlowEnabled:false,serviceAccountsEnabled:false,fullScopeAllowed:false,redirectUris:[($o+"/approval-callback")],webOrigins:[$o],attributes:{"pkce.code.challenge.method":"S256","access.token.header.type.rfc9068":"true","use.refresh.tokens":"false","access.token.lifespan":"300"},authenticationFlowBindingOverrides:{browser:$f}}' | rkc create clients -f - -i)
 test -n "$C"
 printf '%s\n' "$C" > "$PRIVATE/client"
 for collection in default-client-scopes optional-client-scopes; do
   rkc get "clients/$C/$collection" | jq -r --arg kind "$collection" '.[]|select($kind=="optional-client-scopes" or (.name!="basic" and .name!="inv.api"))|.id' |
     while read -r sid; do rkc delete "clients/$C/$collection/$sid"; done
 done
 rkc update "clients/$C/default-client-scopes/$(cat "$PRIVATE/scope")"
 mapper() {
   jq -n --arg n "$1" --arg p "$2" --argjson cfg "$3" '{name:$n,protocol:"openid-connect",protocolMapper:$p,config:$cfg}' |
     rkc create "clients/$C/protocol-mappers/models" -f -
 }
 mapper sv-api-audience oidc-audience-mapper '{"included.client.audience":"sv-api","access.token.claim":"true","id.token.claim":"false"}'
 mapper client-id oidc-hardcoded-claim-mapper '{"claim.name":"client_id","claim.value":"sv-approval","jsonType.label":"String","access.token.claim":"true","id.token.claim":"false"}'
 mapper fresh-auth-time oidc-usersessionmodel-note-mapper '{"user.session.note":"AUTH_TIME","claim.name":"auth_time","jsonType.label":"long","access.token.claim":"true","id.token.claim":"false","userinfo.token.claim":"false"}'
 mapper fresh-auth-amr oidc-amr-mapper '{"access.token.claim":"true","id.token.claim":"false","lightweight.claim":"false"}'
 mapper approval-nonce oidc-nonce-backwards-compatible-mapper '{}'
)

C=$(cat "$PRIVATE/client")
rkc get "clients/$C" | jq -e --arg origin "$ORIGIN" --arg flow "$(cat "$PRIVATE/flow")" '
  .enabled==false and .clientId=="sv-approval" and .publicClient==true
  and .authenticationFlowBindingOverrides.browser==$flow
  and .redirectUris==[($origin+"/approval-callback")] and .webOrigins==[$origin]
  and .standardFlowEnabled and (.implicitFlowEnabled|not) and (.directAccessGrantsEnabled|not)
  and (.serviceAccountsEnabled|not) and .attributes["pkce.code.challenge.method"]=="S256"
  and .attributes["use.refresh.tokens"]=="false"' >/dev/null
rkc get "clients/$C/protocol-mappers/models" | jq -e '
  map(.name)|sort==["approval-nonce","client-id","fresh-auth-amr","fresh-auth-time","sv-api-audience"]' >/dev/null
rkc update "clients/$C" -s enabled=true
