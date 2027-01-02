(
start || exit
SOURCE='<아직 없는 새 폴더의 절대 경로>'
SHA='{{C19_COMMIT}}'; TREE='{{C19_TREE}}'
filled "$SOURCE"
[[ $SOURCE = /* && $SOURCE != /tmp && $SOURCE != /tmp/* && ! -e $SOURCE && ! -L $SOURCE ]] || { echo '중단: 아직 없는 폴더의 절대 경로를 적으세요. /tmp 아래는 쓰지 않습니다' >&2; exit 2; }
export GIT_TERMINAL_PROMPT=0
git init -q -- "$SOURCE"
git -C "$SOURCE" remote add origin https://github.com/egparadise/SaintVision-Invion.git
git -C "$SOURCE" fetch -q origin "$SHA" +refs/heads/{{C19_RELEASE_BRANCH}}:refs/remotes/origin/{{C19_RELEASE_BRANCH}}
git -C "$SOURCE" -c advice.detachedHead=false checkout -q --detach "$SHA"
[ "$(git -C "$SOURCE" rev-parse HEAD)" = "$SHA" ] && [ "$(git -C "$SOURCE" rev-parse 'HEAD^{tree}')" = "$TREE" ] && [ -z "$(git -C "$SOURCE" status --porcelain --untracked-files=all --ignored || echo x)" ] || { echo '중단: 승인 커밋이 아니거나 폴더가 깨끗하지 않습니다. 이 폴더를 쓰지 마세요' >&2; exit 2; }
[ -n "$(git -C "$SOURCE" branch -r --contains "$SHA")" ] || { echo '중단: 승인 커밋이 원격 저장소의 기록에 없습니다. 이 폴더를 쓰지 마세요' >&2; exit 2; }
echo "승인 커밋 확인: $SHA"
echo "폴더: $SOURCE"
)
