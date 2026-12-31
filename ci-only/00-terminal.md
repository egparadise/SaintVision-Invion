# 터미널을 열 때 한 번 붙이는 것

Linux 터미널을 새로 열 때마다 `NB-T0`을 먼저 붙이고, 그 터미널에서 할 일에 맞는 값 묶음을 하나 이어서 붙인다. PC5의 PowerShell에는 붙이지 않는다.

- `<…>`를 고치지 않은 값, 빈 값, 없는 폴더는 여기서 지워지므로 뒤의 명령이 실행되지 않는다.
- 다른 묶음, 다른 이탈, 다른 노드 PC로 넘어갈 때는 새 터미널을 연다.
- 모든 블록은 괄호 안에서 돌아 실패해도 터미널이 닫히지 않는다. 마지막 줄 `종료 코드`를 확인한다.

### NB-T0 (모든 Linux 터미널)

```bash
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
```

### NB-T1 (PC3의 모든 작업)

```bash
export REPO='<후보 저장소 폴더>'
export PYTHON_BIN='/opt/saintvision/venv/bin/python'
export APPROVED_SHA='<최종 승인 SHA 40자>'
export PRIVATE='<비공개 작업 폴더>'
ready REPO PYTHON_BIN APPROVED_SHA PRIVATE
```

### NB-T2 (PC3 정기 갱신과 이탈. `NB-T1` 다음)

```bash
export NORMAL='<대조한 정기갱신 패키지 폴더>'
export STATE='<state 폴더>'
export BUNDLE='<이번 묶음 폴더>'
ready NORMAL STATE BUNDLE
export PYTHONPATH="$NORMAL/deploy/lan:$NORMAL/tools:$REPO:$REPO/src:$REPO/services/control-plane/src"
```

이어서 `NB-P`를 붙여 `GUARD_P_OK`를 확인한다. `NB-P`가 멈추면 이 터미널로 진행하지 않는다.

### NB-P (공용 패키지가 후보의 것인지 확인)

```bash
( start || exit
run "$PYTHON_BIN" - "${REPO:?}/services/control-plane/src/inv" <<'PY'
import hashlib, pathlib, sys
import cryptography, psycopg, inv
def tree(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*.py") if "__pycache__" not in p.parts}
want, got = pathlib.Path(sys.argv[1]).resolve(), pathlib.Path(inv.__file__).resolve().parent
if not tree(want) or tree(want) != tree(got):
    raise SystemExit(f"inv 패키지가 후보와 다름: {got}")
print("GUARD_P_OK", sys.executable, got, len(tree(got)))
PY
)
```

### NB-T3 (PC3 `443` 관문. `NB-T1` 다음)

네 명령 모두 관리 주체와 주소가 필요하다. 주소는 `127.0.0.1`이어도 직접 적는다.

```bash
export INV_GATEWAY_MANAGER='<container:이름 또는 systemd:nginx.service>'
export INV_GATEWAY_IPV4='<127.0.0.1 또는 PC3의 LAN 주소>'
export LIVE='<영구 관문 설정 폴더>'
ready LIVE
```

### NB-T4 (노드 PC의 `root`)

```bash
export THIS_NODE='<이 PC의 노드 ID>'
export PY='<노드 영구 python>'
export LAN='<노드 영구 LAN 폴더>'
export ROOT='<노드 worker-root>'
export NORMAL='<정기갱신 패키지 폴더>'
export PRIVATE='<비공개 작업 폴더>'
ready THIS_NODE PY LAN ROOT NORMAL PRIVATE
```

첫 부팅 등록처럼 정기갱신 패키지를 쓰지 않는 때에는 `NORMAL` 중단 안내가 나와도 `NB-10`은 진행할 수 있다.
