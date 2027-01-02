( start || exit
STORE='<이번 PC4 보관 폴더>' IDENTITY='<PC4 복구 신원 경로>' PIN='<COPY_TO_CUSTODIAN의 암호문 해시>'
test "$(id -u)" = 0; files "$STORE/release.tar.age" "$IDENTITY"
test "$(stat -c %u:%a "$STORE")" = 0:700; test "$(stat -c %u:%a "$STORE/release.tar.age")" = 0:600
printf '%s  %s\n' "$PIN" "$STORE/release.tar.age" | sha256sum -c -
/usr/bin/age -d -i "$IDENTITY" "$STORE/release.tar.age" >/dev/null
sha256sum "$STORE/release.tar.age"
)
