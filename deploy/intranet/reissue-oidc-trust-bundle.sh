#!/usr/bin/env bash
# Reissue the control plane's OIDC trust bundle from the live IdP.
#
# Run on the control-plane host, where identity.jwks_file lives.
#
# The bundle the control plane trusts expires at most seven days out -- that is the
# verifier's rule, not a convention -- so this has to run on a schedule or the
# control plane stops accepting tokens. The timer beside this script runs it DAILY,
# not weekly: with a seven-day bundle and a weekly job, one failed run is an
# outage. Daily leaves six days of margin to notice.
#
# Nothing is replaced unless the new bundle is complete and acceptable: the builder
# writes only what the verifier would accept, this script builds to a temporary file
# first, and the old bundle stays in place on any failure. An existing bundle is
# rewritten in place (same inode), so a single-file bind mount sees the new keys.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${SV_REPO:-$(cd "$HERE/../.." && pwd)}"
PYTHON="${SV_PYTHON:-python3}"

ISSUER="${SV_OIDC_ISSUER:?set SV_OIDC_ISSUER to exactly the configured identity.issuer}"
JWKS_URL="${SV_OIDC_JWKS_URL:-$ISSUER/protocol/openid-connect/certs}"
DEST="${SV_OIDC_BUNDLE:?set SV_OIDC_BUNDLE to the configured identity.jwks_file}"

umask 022
TMP="$(mktemp "${DEST}.new.XXXXXX")"
trap 'rm -f "$TMP"' EXIT

"$PYTHON" "$REPO/tools/make_oidc_trust_bundle.py" \
  --issuer "$ISSUER" --jwks-url "$JWKS_URL" --output "$TMP" --force

# Read it back the way the verifier will, before anything is replaced.
"$PYTHON" - "$REPO" "$TMP" "$ISSUER" <<'PY'
import datetime as dt, json, sys
sys.path.insert(0, sys.argv[1])
from tools.make_oidc_trust_bundle import BundleRefused, validate_bundle

bundle = json.loads(open(sys.argv[2], encoding="utf-8").read())
validate_bundle(bundle, now=dt.datetime.now(dt.timezone.utc))
if bundle["issuer"] != sys.argv[3]:
    raise BundleRefused("issuer does not match the configured issuer")
PY

# Replace IN PLACE when a bundle already exists. A container that bind-mounts the
# single file pins its inode: "mv" would create a new inode, the container would keep
# reading the old (expiring) bundle, and readiness would fail until it was recreated.
# Writing through the existing file keeps the inode, the owner and the mode the
# operator chose; the previous bytes are kept beside it and restored on any failure.
if [ -f "$DEST" ] && [ ! -L "$DEST" ]; then
  PREV="${DEST}.prev"
  cp -p "$DEST" "$PREV"
  if ! cat "$TMP" > "$DEST" || ! cmp -s "$TMP" "$DEST"; then
    cat "$PREV" > "$DEST"
    echo "refused: in-place write failed; previous bundle restored" >&2
    exit 1
  fi
else
  chmod 644 "$TMP"
  mv -f "$TMP" "$DEST"
fi
rm -f "$TMP"
trap - EXIT
echo "reissued $DEST from $JWKS_URL"
