(
set -eu
echo 'b788c5a72a764a2b3c8a598eb64a3087dc54e86064277c3830923579d1e27002  SHA256SUMS' | sha256sum --check -
sha256sum --check --strict SHA256SUMS
dest=/opt/saintvision
test "$(id -u)" = 0
test -d "$dest" && test ! -L "$dest" || exit 1
test "$(stat -c %u "$dest")" = 0
test -z "$(find "$dest" -maxdepth 0 -perm /022 -print)"
while read -r hash name; do
  test -f "$name" && test ! -L "$name" || exit 1
  test ! -e "$dest/$name" && test ! -L "$dest/$name" || exit 1
done < SHA256SUMS
while read -r hash name; do
  (umask 022; set -C; cat "$name" > "$dest/$name")
  echo "$hash  $dest/$name" | sha256sum --check -
done < SHA256SUMS
)
