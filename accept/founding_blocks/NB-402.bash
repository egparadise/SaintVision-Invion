( start || exit
[[ $(id -u) = 0 ]] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
[[ ${APPROVED_SHA:?} = 825de23c349467ee959921bf426ded0194bdb7a8 ]] || { echo '중단: 이 블록은 후보 19의 커밋만 씁니다' >&2; exit 2; }
S=/opt/saintvision/s12-source; umask 077; export GIT_TERMINAL_PROMPT=0
good() { # 커밋, 깨끗함, 숨긴 변경, 원격 기록
  [ "$(git -C "$1" rev-parse HEAD)" = "$APPROVED_SHA" ] && [ -z "$(git -C "$1" status --porcelain --untracked-files=all --ignored || echo x)" ] && [ -z "$(git -C "$1" ls-files -v | grep -v '^H ')" ] && [ -n "$(git -C "$1" branch -r --contains "$APPROVED_SHA")" ]; }
for p in / /opt /opt/saintvision "$REPO"; do [[ $(realpath -e "$p") = "$p" && $(stat -c %u "$p") = 0 && -z $(find "$p" -maxdepth 0 -perm /022) ]] || { echo "중단: 다른 계정이 바꿀 수 있는 폴더입니다: $p" >&2; exit 2; }; done
good "$REPO" || { echo '중단: REPO가 승인 커밋이 아니거나, 깨끗하지 않거나, 그 커밋이 원격 저장소의 기록에 없습니다' >&2; exit 2; }
if [[ ! -e $S && ! -L $S ]]; then
  N="$(mktemp -d "$S.XXXXXX")"; git init -q -- "$N"
  git -C "$N" remote add origin "$(git -C "$REPO" remote get-url origin)"
  git -C "$N" fetch -q --no-tags "$REPO" '+refs/remotes/origin/*:refs/remotes/origin/*'
  git -C "$N" -c advice.detachedHead=false checkout -q --detach "$APPROVED_SHA"
  good "$N" || { echo "중단: 새 사본이 맞지 않습니다. 쓰지 말고 알립니다: $N" >&2; exit 2; }
  mv -T -n -- "$N" "$S"; [ ! -e "$N" ] || { echo "중단: 그사이 다른 폴더가 생겼습니다: $S" >&2; exit 2; }
fi
[[ ! -L $S && $(stat -c %u:%a "$S") = 0:700 ]] && good "$S" || { echo "중단: 이미 있는 사본이 맞지 않습니다. 고치지 말고 알립니다: $S" >&2; exit 2; }
echo "S12_SOURCE_READY $(git -C "$S" rev-parse 'HEAD^{tree}')"
)
