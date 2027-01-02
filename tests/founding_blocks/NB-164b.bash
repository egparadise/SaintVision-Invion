( start || exit
WORK='<S3용으로 새로 만든 WORK>' ORIGINAL='<PC3의 NB-162a ORIGINAL 경로>'
TOOLS='<승인 기록의 도구 이미지 sha256: ID>' POSTGRES='<승인 기록의 postgres:16-alpine 이미지 sha256: ID>'
TAR_SHA='<승인 기록의 verify.tar 해시>' LAUNCHER_SHA='<승인 기록의 pc4_restore.py 해시>' FOUNDING_SHA='<승인 기록의 pc4_founding_restore.py 해시>'
PIN='<NB-162a의 manifestSha256>' ARCHIVE='<NB-162a의 archiveSha256>'
filled "$WORK" "$ORIGINAL" "$TOOLS" "$POSTGRES" "$TAR_SHA" "$LAUNCHER_SHA" "$FOUNDING_SHA" "$PIN" "$ARCHIVE"; umask 077; cd "$WORK"; COPY="$WORK/copy"; set -o noclobber
date -u +%Y-%m-%dT%H:%M:%SZ > start.utc
printf '%s  verify.tar\n%s  pc4_restore.py\n%s  pc4_founding_restore.py\n' "$TAR_SHA" "$LAUNCHER_SHA" "$FOUNDING_SHA" | sha256sum -c -
test "$(docker image inspect -f '{{.Id}}' postgres:16-alpine)" = "$POSTGRES"
docker load -i verify.tar; test "$(docker image inspect -f '{{.Id}}' "$TOOLS")" = "$TOOLS"
for f in "$COPY/manifest.json" "$COPY/snapshot.dump"; do test -f "$f" && test ! -L "$f" && test "$(stat -c %a "$f")" = 600 || { echo "중단: 사본이 다릅니다: $f" >&2; exit 2; }; done
printf '%s  copy/manifest.json\n%s  copy/snapshot.dump\n' "$PIN" "$ARCHIVE" | sha256sum -c -
python3 -I ./pc4_founding_restore.py --tools "$TOOLS" --postgres "$POSTGRES" --copy "$COPY" --pin "$PIN" --archive "$ARCHIVE" --original "$ORIGINAL" --out "$WORK/verified"
sha256sum verified/result.json verified/witness.json; echo PC4_FOUNDING_RESTORE_OK
)
