set -eu
tmp=$(mktemp -d)
for site in "$SITE2" "$SITE5"; do
    python3 crls.py verify "$BASELINE" "$ROOT" "$ISSUING" "$site"
done
for f in sv-https-root-g2.crl sv-https-issuing-g2.crl sv-https-crls-g2.pem; do
    curl --noproxy '*' --fail --silent --show-error "$SITE2/$f" -o "$tmp/pc2-$f"
    curl --noproxy '*' --fail --silent --show-error "$SITE5/$f" -o "$tmp/pc5-$f"
    cmp "$tmp/pc2-$f" "$tmp/pc5-$f"
    sha256sum "$tmp/pc2-$f"
done
