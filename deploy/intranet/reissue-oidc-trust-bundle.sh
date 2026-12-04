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
# REQUIRED: a command that prints the SHA-256 of the bundle AS THE ACTUAL READER SEES IT,
# for example "docker exec api96 sha256sum /run/sv-api/public-jwks.json", or for a process
# that reads the host file directly "sha256sum /etc/saintvision/oidc-trust-bundle.json".
# No publish, recovery or verification reports success until the reader shows the digest:
# a host file the reader does not see (a recreated path, a single-file bind on an older
# inode) is not a published bundle.
READER_CMD="${SV_OIDC_READER_SHA256_CMD:?set SV_OIDC_READER_SHA256_CMD to print the reader-side SHA-256 of the bundle}"

# In-place publication journal. While "$JOURNAL" exists a publish is in flight (or was
# interrupted): it records the digest of the previous bundle, kept verbatim in "$PREV",
# and of the bundle being written. Every run starts by settling it, so a publisher killed
# mid-write (even by SIGKILL or power loss) is repaired before anything new is written.
JOURNAL="${DEST}.publish"
PREV="${DEST}.prev"

sha() { sha256sum "$1" | cut -c1-64; }
flush() { sync 2>/dev/null || true; }

read_reader() {
  # Runs the reader command once and sets READER_RC, READER_DIGEST and READER_STATE. The exit
  # status is kept and checked BEFORE stdout is parsed: a reader that prints a digest and then
  # fails has not verified anything. Its output must name exactly one distinct digest.
  READER_RC=0
  READER_OUT="$(sh -c "$READER_CMD" 2>/dev/null)" || READER_RC=$?
  READER_DIGEST=""
  if [ "$READER_RC" != 0 ]; then
    READER_STATE="a failed reader command (exit $READER_RC)"
    return 1
  fi
  digests="$(printf '%s\n' "$READER_OUT" | grep -oE '[0-9a-f]{64}' | sort -u || true)"
  if [ -z "$digests" ] || [ "$(printf '%s\n' "$digests" | wc -l | tr -d ' ')" != 1 ]; then
    READER_STATE="no single digest from the reader command"
    return 1
  fi
  READER_DIGEST="$digests"
  READER_STATE="sha256 $READER_DIGEST"
  return 0
}

reader_sees() {
  # Both the file as re-read from the host path and the actual reader must show the digest.
  [ -f "$DEST" ] && [ "$(sha "$DEST")" = "$1" ] || return 1
  read_reader || return 1
  [ "$READER_DIGEST" = "$1" ]
}

reader_state() {
  read_reader || true
  printf '%s' "$READER_STATE"
}

remount_required() {
  # $1: what happened to the host path. The reader's own bytes were not touched.
  echo "REMOUNT_REQUIRED: $1. The host file $DEST now has sha256 $(sha "$DEST"), but the reader" \
       "reports ${2:-no digest}, so it still holds an older inode (its last usable bundle is" \
       "untouched). Recreate or remount the reader so it binds $DEST, then run this script with" \
       "--verify." >&2
  exit 4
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
case "${1:-}" in
  --recover)
    exit 0
    ;;
  --verify)
    # After a remount: success only when the reader serves exactly the host file's bytes.
    [ -f "$DEST" ] || { echo "refused: $DEST does not exist" >&2; exit 4; }
    if reader_sees "$(sha "$DEST")"; then
      echo "verified: the reader serves $DEST (sha256 $(sha "$DEST"))"
      exit 0
    fi
    remount_required "the reader does not serve the host file" "$(reader_state)"
    ;;
esac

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
  # No existing regular file to rewrite in place (first issue, a vanished host path, or a
  # symlink). The new file is written, but it counts only if the actual reader serves it.
  if [ -L "$DEST" ]; then WHY="the host path was a symlink and was replaced by a new file"
  elif [ -e "$DEST" ]; then echo "refused: $DEST is not a regular file" >&2; exit 2
  else WHY="the host path was missing and was issued as a new file"; fi
  NEW="$(sha "$TMP")"
  chmod 644 "$TMP"
  mv -f "$TMP" "$DEST"
  trap - EXIT
  flush
  if reader_sees "$NEW" && validate "$DEST"; then
    echo "issued $DEST from $JWKS_URL (sha256 $NEW, reader verified)"
    exit 0
  fi
  remount_required "$WHY" "$(reader_state)"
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
