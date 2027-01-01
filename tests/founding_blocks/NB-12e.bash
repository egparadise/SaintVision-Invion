( start || exit; umask 077
d="$(mktemp -d "${PRIVATE:?}/workspace.XXXXXX")"
for f in working objects restore; do sudo tar --numeric-owner -C /var/lib/saintvision -cf - "$f" > "$d/$f.tar"; done
sha256sum "$d"/*.tar
)
