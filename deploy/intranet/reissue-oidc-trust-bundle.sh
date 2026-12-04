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
# Optional: a command that prints the SHA-256 of the bundle AS THE READER SEES IT, for
# example "docker exec api96 sha256sum /run/sv-api/public-jwks.json". When set, a publish
# or a recovery is complete only when the reader reports the expected digest.
READER_CMD="${SV_OIDC_READER_SHA256_CMD:-}"

# In-place publication journal. While "$JOURNAL" exists a publish is in flight (or was
# interrupted): it records the digest of the previous bundle, kept verbatim in "$PREV",
# and of the bundle being written. Every run starts by settling it, so a publisher killed
# mid-write (even by SIGKILL or power loss) is repaired before anything new is written.
JOURNAL="${DEST}.publish"
PREV="${DEST}.prev"

sha() { sha256sum "$1" | cut -c1-64; }
flush() { sync 2>/dev/null || true; }

reader_sees() {
  # The file as re-read from disk must have the digest; so must the reader, when declared.
  [ "$(sha "$DEST")" = "$1" ] || return 1
  [ -z "$READER_CMD" ] && return 0
  sh -c "$READER_CMD" 2>/dev/null | grep -qF "$1"
}

restore_previous() {
  # $1: the digest the previous bundle must have. Returns non-zero (journal kept) if the
  # previous bytes cannot be proven and written back.
  [ -f "$PREV" ] && [ "$(sha "$PREV")" = "$1" ] || return 1
  cat "$PREV" > "$DEST" || return 1
  flush
  reader_sees "$1"
}

recover() {
  [ -e "$JOURNAL" ] || return 0
  want_prev="$(sed -n 's/^prev \([0-9a-f]\{64\}\)$/\1/p' "$JOURNAL")"
  want_next="$(sed -n 's/^next \([0-9a-f]\{64\}\)$/\1/p' "$JOURNAL")"
  if [ -z "$want_prev" ] || [ -z "$want_next" ]; then
    echo "refused: unreadable publish journal $JOURNAL; restore $PREV by hand" >&2
    exit 3
  fi
  if [ -f "$DEST" ] && reader_sees "$want_next"; then
    echo "recovered: the interrupted publish had completed ($want_next)"
  elif restore_previous "$want_prev"; then
    echo "recovered: interrupted publish rolled back to the previous bundle ($want_prev)"
  else
    echo "refused: interrupted publish cannot be settled; the journal is kept" >&2
    exit 3
  fi
  rm -f "$JOURNAL"
  flush
}

if command -v flock >/dev/null 2>&1; then
  exec 9>"${DEST}.lock"
  flock -n 9 || { echo "refused: another publisher holds ${DEST}.lock" >&2; exit 3; }
fi
recover
if [ "${1:-}" = "--recover" ]; then
  exit 0
fi

umask 022
TMP="$(mktemp "${DEST}.new.XXXXXX")"
trap 'rm -f "$TMP"' EXIT

"$PYTHON" "$REPO/tools/make_oidc_trust_bundle.py" \
  --issuer "$ISSUER" --jwks-url "$JWKS_URL" --output "$TMP" --force

# Read it back the way the verifier will, before anything is replaced.
validate() {
  "$PYTHON" - "$REPO" "$1" "$ISSUER" <<'PY'
import datetime as dt, json, sys
sys.path.insert(0, sys.argv[1])
from tools.make_oidc_trust_bundle import BundleRefused, validate_bundle

bundle = json.loads(open(sys.argv[2], encoding="utf-8").read())
validate_bundle(bundle, now=dt.datetime.now(dt.timezone.utc))
if bundle["issuer"] != sys.argv[3]:
    raise BundleRefused("issuer does not match the configured issuer")
PY
}
validate "$TMP"

if [ ! -f "$DEST" ] || [ -L "$DEST" ]; then
  chmod 644 "$TMP"
  mv -f "$TMP" "$DEST"
  trap - EXIT
  echo "issued $DEST from $JWKS_URL"
  exit 0
fi

# Replace IN PLACE. A container that bind-mounts the single file pins its inode: "mv"
# would create a new inode, the container would keep reading the old (expiring) bundle,
# and readiness would fail until it was recreated. Writing through the existing file
# keeps the inode, owner and mode. A reader that re-reads during the write can see a
# partial file; the verifier refuses it (fail closed) and the next read sees the result.
OLD="$(sha "$DEST")"
NEW="$(sha "$TMP")"
cp -p "$DEST" "$PREV"
flush
[ "$(sha "$PREV")" = "$OLD" ] || { echo "refused: could not keep the previous bundle" >&2; exit 1; }
printf 'prev %s\nnext %s\n' "$OLD" "$NEW" > "${JOURNAL}.tmp"
flush
mv -f "${JOURNAL}.tmp" "$JOURNAL"
flush

interrupted() {
  trap - TERM INT HUP
  if restore_previous "$OLD"; then
    rm -f "$JOURNAL" "$TMP"
    echo "refused: publish interrupted; previous bundle restored and verified" >&2
  else
    echo "refused: publish interrupted; journal kept for recovery at the next start" >&2
  fi
  exit 143
}
trap interrupted TERM INT HUP

if ! cat "$TMP" > "$DEST" || ! flush || ! reader_sees "$NEW" || ! validate "$DEST"; then
  trap - TERM INT HUP
  if restore_previous "$OLD"; then
    rm -f "$JOURNAL"
    echo "refused: in-place publish not verified; previous bundle restored and verified" >&2
  else
    echo "refused: in-place publish not verified; journal kept for recovery at the next start" >&2
  fi
  exit 1
fi
trap - TERM INT HUP
rm -f "$JOURNAL" "$TMP"
flush
trap - EXIT
echo "reissued $DEST from $JWKS_URL (sha256 $NEW, reader verified)"
