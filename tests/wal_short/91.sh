filled() { local a; for a; do case "$a" in "") echo "중단: 빈 값이 있습니다" >&2; return 2;; *"<"*">"*) echo "중단: 채우지 않은 값: $a" >&2; return 2;; esac; done; }
files() { local f; filled "$@" || return; for f; do [[ $f = /* && -f $f && ! -L $f ]] || { echo "중단: 절대 경로의 파일이 아닙니다: $f" >&2; return 2; }; done; }
ready() { local n v ok; for n; do v="${!n-}"; ok=0; case "$n" in
    *SHA) [[ $v =~ ^[0-9a-f]{40}$ ]] && ok=1;; PY|*PYTHON*) [[ $v = /* && -x $v ]] && ok=1;; *NODE) filled "$v" && ok=1;;
    *) [[ $v = /* && $v != /tmp && $v != /tmp/* && -d $v && ! -L $v ]] && ok=1;; esac
  if [ $ok = 1 ]; then echo "$n=$v"; else echo "중단: $n 값을 고쳐 다시 붙이세요: $v" >&2; unset "$n"; fi; done; }
start() { set -euo pipefail; exec </dev/null; trap 'echo "종료 코드 $?"' EXIT; }
readenv() { local f="$1"; shift; files "$f"; readonly REPO APPROVED_SHA "$@"; exec 3>&2; trap 'echo "중단: 환경 파일을 읽지 못했습니다. 종료 코드 $?" >&3' EXIT; set -a; . "$f" >/dev/null 2>&1; set +a; exec 3>&-; trap 'echo "종료 코드 $?"' EXIT; }
tooldir() { filled "$@" "${APPROVED_SHA-}" || return; unset PYTHONPATH; export PYTHONDONTWRITEBYTECODE=1
  cd -P -- "$1" && [ -O . ] && [ -O tools/pc3_restore.py ] && [ "$(git rev-parse HEAD)" = "$APPROVED_SHA" ] && [ -z "$(git status --porcelain --untracked-files=all --ignored -- tools || echo x)" ] && [ -z "$(git ls-files -v -- tools | grep -v '^H ')" ] || { echo '중단: 복원 도구 폴더가 이 계정이 소유한 승인 커밋의 깨끗한 체크아웃이 아닙니다' >&2; return 2; }
  [ -z "${2-}" ] || [[ $PWD/ != "$(cd -P -- "$2" && pwd)"/* ]] || { echo '중단: 복원 도구 폴더가 운영 폴더와 분리되지 않았습니다' >&2; return 2; }; }
restored() { "$1" -I -c 'import json, sys
r = json.load(open(sys.argv[1]))
if r.get("pinConfirmed") is not True or r.get("contentMatched") is not True: raise SystemExit("중단: 복원 확인 값이 true가 아닙니다")
print("RESTORE_OK", r["revision"], "manifestSha256=" + r["manifestSha256"], "archiveSha256=" + r["archiveSha256"])' "$2"; }
run() { filled "$@" || return; "$@"; }
save() { local name="$1" dir rc=0; filled "$@" || return; shift
  case "$name" in */*|.*|-*) echo "중단: 파일 이름이 잘못됨: $name" >&2; return 2;; esac
  dir="$(mktemp -d "${PRIVATE:?}/out.XXXXXX")" || return; (umask 077; "$@" >"$dir/$name") || rc=$?
  [ $rc != 0 ] || [ -s "$dir/$name" ] || rc=1
  if [ $rc = 0 ]; then echo "저장: $dir/$name"; else mv "$dir/$name" "$dir/$name.failed"; echo "실패: 저장하지 않았습니다" >&2; fi; return $rc; }
sure() { local what="$1" target="$2" why="$3" again code; filled "$@" || return; shift 3
  printf '%s\n  대상: %s\n  사유: %s\n' "$what" "$target" "$why"
  while read -r -s -t 0.2 -N 4096 again </dev/tty; do :; done
  code="$(od -An -N4 -tu4 /dev/urandom)"; code=$(( code % 9000 + 1000 ))
  read -r -p "대상 이름과 번호를 한 칸 띄어 적으세요. 번호 $code: " again </dev/tty
  [ "$again" = "$target $code" ] || { echo "중단: 대상이나 번호가 다릅니다. 실행하지 않았습니다" >&2; return 2; }; "$@"; }
askdsn() { read -r -s -p 'DSN(화면에 나오지 않음): ' INV_PROVISION_DSN </dev/tty; echo
  [ -n "$INV_PROVISION_DSN" ] || { echo '중단: DSN이 비었습니다' >&2; return 2; }; }

REPO=$PWD
PYTHON_BIN=/usr/bin/python3
( start || exit
EVERY=7
[[ $EVERY =~ ^[1-9][0-9]?$ ]] || { echo '중단: 며칠마다인지 숫자로 적으세요' >&2; exit 2; }
ready REPO PYTHON_BIN; : "${REPO:?}" "${PYTHON_BIN:?}"; tool() { "$PYTHON_BIN" -B "$REPO/tools/pitr_archive.py" --config /etc/saintvision/pitr.json "$@"; }
rc=0; tool check || rc=$?
size=0; tool capacity --backup-every-days "$EVERY" || size=$?
[ $rc = 0 ] && echo CHECK_OK || echo 'CHECK_NOT_READY: problems에 적힌 것을 먼저 고칩니다' >&2
[ $size = 0 ] && echo CAPACITY_OK || echo 'CAPACITY_NOT_CONFIRMED: 디스크가 모자라거나 아직 재지 못했습니다' >&2
exit $rc
)
