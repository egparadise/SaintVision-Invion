# 서비스 중지와 계획 이탈 전에 복원 준비 확인

검토용 초안. 승인된 뒤 PC3에서만 쓴다. 이 확인은 권한이나 데이터를 바꾸지 않는다. 실제 백업, 격리 복원, 정의자 검사와 원본 확인은 그대로 해야 한다. 기존 `01b-0`의 `NB-00a~c`와 승인된 도구는 유지한다. 새 판은 `field-restore-precheck-v2/precheck.py`다.

| 끼워 넣을 위치 | MODE | 언제 멈추는가 |
|---|---|---|
| NB-120 · 11-1 전환 전 읽기 확인 직후, 11-2 관찰 서비스와 타이머 중지 전 | 원장 없는 전환 후 DB는 `0090`. 기존 원장에 0090 이관만 했다면 `migration-only`. 이미 추가 설치까지 마친 승인 상태라면 `extended`. | 일치할 때까지 11-2를 시작하지 않는다. 중간에 대상이나 설정이 바뀌거나 시간이 벌어지면 중지 직전에 다시 한다. |
| NB-121 · 11-3 원장과 추가 설치, sync-reader와 정의자 확인 직후, NB-56a 바로 전 | `extended` | 백업과 검사 로그인 발급을 중단한다. 중지한 서비스는 11단계의 승인된 복귀 절차와 예산을 따른다. |
| NB-122 · 계획 이탈 NB-42 바로 전 | `extended` | 계획 회수를 시작하지 않는다. 긴급 회수는 기존 05의 지침대로 지연하지 않는다. 확인을 병행하거나 회수 직후 실행하고 이상이 있으면 안전 격리를 유지한 채 나머지 일반 절차를 중단하고 보고한다. |

0074는 기존 NB-00c에서만 확인한다. 예상 상태를 승인 기록에서 먼저 정한다. 실패할 때 다른 모드를 차례로 넣어 진행하지 않는다. 중단 예산에는 실제 소요 시간을 넣고 기존 제한은 늘리지 않는다. 잠금 대기나 45초 제한을 넘겨도 통과가 아니다.

## 준비

- PC3 관리자가 새 전용 Linux 터미널에서 `00-terminal.md`의 `NB-T0`만 붙인다. 기록·화면 공유·셸 추적을 끈다. 관리자 외에는 접근할 수 없는 경로를 사용한다. 비공개 값은 셸에 붙이지 않는다. 환경에 PG로 시작하는 변수가 남아 있으면 새 세션에서 준비한다.
- 복원 도구용 Python 3.12 가상 환경과 승인된 깨끗한 별도 체크아웃을 쓴다. `ba5b798e66c251ae914a6a46e2d4bd048a06425e`에서 고정한 복원 함수, 정의자 정책과 이관 파일 해시를 도구가 대조한다. 최종 SHA의 해당 파일이 다르면 중단하고 다시 검토한다.
- 원본은 NB-00a와 NB-00b의 독립 확인을 거친 현재 승인 파일 `approved`로 지정한다. 서버 또는 DB가 바뀌었거나 실행 계정이 다르면 현재 관리자 계정으로 두 세션의 독립 확인을 새로 한다. 검사 대상에서 기대값을 만들어 쓰지 않는다.
- 저장소 밖 PC3 관리자 소유의 전용 폴더(0700)에 설정 JSON, 서비스 파일과 암호 파일을 둔다. 각 파일은 같은 관리자 소유 0400 또는 0600 일반 파일이며 링크를 쓰지 않는다. 설정은 관리자 전용 편집기에서만 작성한다. 다섯 키의 값은 모두 문자열이다. `service`는 다음 백업의 서비스, `expected`는 별도 승인서에서 확인한 서비스, `services`와 `passwords`는 같은 백업에서 사용할 서비스 파일과 암호 파일의 절대 경로다. `operator`는 다음 백업의 `--ledger-owner` 값이며 옵션을 쓰지 않는 경우만 빈 문자열이다. 원장이 있으면 필수다. NB-51a는 해당 계정 기본 파일과 대조한다.
- 결과는 매번 새로 준비한 빈 관리자 전용 폴더(0700)에 둔다. 이름이 필요한 경우에만 `details.json`(0600)이 생긴다. 해당 파일을 보내거나 화면·기록에 옮기지 않는다. 공유 기록에는 단계, 종료 코드, 고정 상태·종류·개수만 남긴다.

- `RESTORE_PYTHON`에는 가상 환경의 bin/python 절대 경로를 적는다. `PYTHON_TARGET`에는 별도로 승인한 설치 기록의 최종 실행 파일 절대 경로를 적는다. 링크를 따라가서 나온 값을 그대로 승인값에 복사하지 않는다. 실행 파일과 경로의 각 폴더는 root 또는 현재 관리자 소유이고 그룹과 다른 사용자가 쓸 수 없어야 한다. 가상 환경의 실행 파일 링크는 허용한다. 링크가 있는 상위 폴더, 상대 상위 참조, 신뢰하지 않는 소유자, 승인 대상과 다른 파일은 거절한다. 실행할 때는 가상 환경 경로를 유지한다.

### NB-120 (PC3 관리자, 11-1 읽기 확인 직후, 11-2 중지 전)

원장이 없으면 `0090`, 원장이 있고 추가 SQL이 없으면 `migration-only`, 추가 SQL까지 있으면 `extended`를 고른다. 정답은 `NB-120 0090`, `NB-120 migration-only`, `NB-120 extended` 중 승인 상태에 맞는 한 줄 다음에 `MATCH checked 0`과 `종료 코드 0`이 차례로 나오는 것이다.

```bash
( start || exit
set +x
umask 077
MODE='<0090 또는 migration-only 또는 extended>'
CHECK='<새 판 precheck.py 절대 경로>'
RESTORE_PYTHON='<복원 가상 환경 bin/python 절대 경로>'
PYTHON_TARGET='<별도 승인된 최종 Python 실행 파일 절대 경로>'
RESTORE_TOOLS_DIR='<승인한 복원 도구 체크아웃 절대 경로>'
CHECK_SETTINGS='<관리자 설정 파일 절대 경로>'
APPROVED_SOURCE_FILE='<두 세션이 확인한 approved 절대 경로>'
CHECK_OUTPUT='<새 빈 관리자 전용 폴더 절대 경로>'
case "$MODE" in 0090|migration-only|extended) ;; *) echo 'UNKNOWN unconfirmed 0'; exit 2;; esac
trusted_path() {
  local p="$1" owner bits
  while :; do
    [[ ! -L $p ]] || return 1
    owner="$(stat -c %u -- "$p")" || return 1
    bits="$(stat -c %a -- "$p")" || return 1
    [[ $owner = 0 || $owner = "$EUID" ]] && (( (8#$bits & 0022) == 0 )) || return 1
    [[ $p != / ]] || break
    p="${p%/*}"; p="${p:-/}"
  done
}
python_ok() {
  local p="$RESTORE_PYTHON" parent link uid hops=0
  [[ $p = /* && -x $p && -f $p && $PYTHON_TARGET = /* ]] || return 1
  [[ $(readlink -e -- "$p") = "$PYTHON_TARGET" ]] || return 1
  while [[ -L $p ]]; do
    (( ++hops <= 40 )) || return 1
    parent="${p%/*}"; parent="${parent:-/}"
    [[ $(readlink -e -- "$parent") = "$parent" ]] && trusted_path "$parent" || return 1
    uid="$(stat -c %u -- "$p")" || return 1
    [[ $uid = 0 || $uid = "$EUID" ]] || return 1
    link="$(readlink -- "$p")" || return 1
    if [[ $link = /* ]]; then p="$link"; else p="$parent/$link"; fi
  done
  [[ $p = "$PYTHON_TARGET" && -f $p && -x $p ]] && trusted_path "$p"
}
if ! (
  files "$CHECK" "$CHECK_SETTINGS" "$APPROVED_SOURCE_FILE" &&
  filled "$RESTORE_PYTHON" "$PYTHON_TARGET" && python_ok &&
  [[ -O $CHECK && $CHECK_OUTPUT != "$RESTORE_TOOLS_DIR" ]] &&
  filled "$RESTORE_TOOLS_DIR" "$CHECK_OUTPUT" &&
  [[ $RESTORE_TOOLS_DIR = /* && $CHECK_OUTPUT = /* && -d $CHECK_OUTPUT && ! -L $CHECK_OUTPUT ]] &&
  [[ $(sha256sum <"$CHECK") = '3642ae5d13452f44b843fbc6783aca55d383e9ca63cd6619437dd6c7e57e3c8c  -' ]]
) >/dev/null 2>&1; then echo 'UNKNOWN unconfirmed 0'; exit 2; fi
export RESTORE_TOOLS_DIR CHECK_SETTINGS APPROVED_SOURCE_FILE CHECK_OUTPUT
printf 'NB-120 %s\n' "$MODE"
timeout -k 5s 45s "$RESTORE_PYTHON" -I -B "$CHECK" "$MODE" 2>/dev/null
)
```

### NB-121 (PC3 관리자, 11-3 sync-reader와 정의자 확인 직후, NB-56a 직전)

원장 상태는 `extended`로 고정한다. MODE를 바꾸지 않는다. 정답은 `NB-121 extended` 다음에 `MATCH checked 0`과 `종료 코드 0`이 차례로 나오는 것이다.

```bash
( start || exit
set +x
umask 077
MODE='extended'
CHECK='<새 판 precheck.py 절대 경로>'
RESTORE_PYTHON='<복원 가상 환경 bin/python 절대 경로>'
PYTHON_TARGET='<별도 승인된 최종 Python 실행 파일 절대 경로>'
RESTORE_TOOLS_DIR='<승인한 복원 도구 체크아웃 절대 경로>'
CHECK_SETTINGS='<관리자 설정 파일 절대 경로>'
APPROVED_SOURCE_FILE='<두 세션이 확인한 approved 절대 경로>'
CHECK_OUTPUT='<새 빈 관리자 전용 폴더 절대 경로>'
case "$MODE" in extended) ;; *) echo 'UNKNOWN unconfirmed 0'; exit 2;; esac
trusted_path() {
  local p="$1" owner bits
  while :; do
    [[ ! -L $p ]] || return 1
    owner="$(stat -c %u -- "$p")" || return 1
    bits="$(stat -c %a -- "$p")" || return 1
    [[ $owner = 0 || $owner = "$EUID" ]] && (( (8#$bits & 0022) == 0 )) || return 1
    [[ $p != / ]] || break
    p="${p%/*}"; p="${p:-/}"
  done
}
python_ok() {
  local p="$RESTORE_PYTHON" parent link uid hops=0
  [[ $p = /* && -x $p && -f $p && $PYTHON_TARGET = /* ]] || return 1
  [[ $(readlink -e -- "$p") = "$PYTHON_TARGET" ]] || return 1
  while [[ -L $p ]]; do
    (( ++hops <= 40 )) || return 1
    parent="${p%/*}"; parent="${parent:-/}"
    [[ $(readlink -e -- "$parent") = "$parent" ]] && trusted_path "$parent" || return 1
    uid="$(stat -c %u -- "$p")" || return 1
    [[ $uid = 0 || $uid = "$EUID" ]] || return 1
    link="$(readlink -- "$p")" || return 1
    if [[ $link = /* ]]; then p="$link"; else p="$parent/$link"; fi
  done
  [[ $p = "$PYTHON_TARGET" && -f $p && -x $p ]] && trusted_path "$p"
}
if ! (
  files "$CHECK" "$CHECK_SETTINGS" "$APPROVED_SOURCE_FILE" &&
  filled "$RESTORE_PYTHON" "$PYTHON_TARGET" && python_ok &&
  [[ -O $CHECK && $CHECK_OUTPUT != "$RESTORE_TOOLS_DIR" ]] &&
  filled "$RESTORE_TOOLS_DIR" "$CHECK_OUTPUT" &&
  [[ $RESTORE_TOOLS_DIR = /* && $CHECK_OUTPUT = /* && -d $CHECK_OUTPUT && ! -L $CHECK_OUTPUT ]] &&
  [[ $(sha256sum <"$CHECK") = '3642ae5d13452f44b843fbc6783aca55d383e9ca63cd6619437dd6c7e57e3c8c  -' ]]
) >/dev/null 2>&1; then echo 'UNKNOWN unconfirmed 0'; exit 2; fi
export RESTORE_TOOLS_DIR CHECK_SETTINGS APPROVED_SOURCE_FILE CHECK_OUTPUT
printf 'NB-121 %s\n' "$MODE"
timeout -k 5s 45s "$RESTORE_PYTHON" -I -B "$CHECK" "$MODE" 2>/dev/null
)
```

### NB-122 (PC3 관리자, 계획 이탈 NB-42 직전)

원장 상태는 `extended`로 고정한다. MODE를 바꾸지 않는다. 정답은 `NB-122 extended` 다음에 `MATCH checked 0`과 `종료 코드 0`이 차례로 나오는 것이다.

```bash
( start || exit
set +x
umask 077
MODE='extended'
CHECK='<새 판 precheck.py 절대 경로>'
RESTORE_PYTHON='<복원 가상 환경 bin/python 절대 경로>'
PYTHON_TARGET='<별도 승인된 최종 Python 실행 파일 절대 경로>'
RESTORE_TOOLS_DIR='<승인한 복원 도구 체크아웃 절대 경로>'
CHECK_SETTINGS='<관리자 설정 파일 절대 경로>'
APPROVED_SOURCE_FILE='<두 세션이 확인한 approved 절대 경로>'
CHECK_OUTPUT='<새 빈 관리자 전용 폴더 절대 경로>'
case "$MODE" in extended) ;; *) echo 'UNKNOWN unconfirmed 0'; exit 2;; esac
trusted_path() {
  local p="$1" owner bits
  while :; do
    [[ ! -L $p ]] || return 1
    owner="$(stat -c %u -- "$p")" || return 1
    bits="$(stat -c %a -- "$p")" || return 1
    [[ $owner = 0 || $owner = "$EUID" ]] && (( (8#$bits & 0022) == 0 )) || return 1
    [[ $p != / ]] || break
    p="${p%/*}"; p="${p:-/}"
  done
}
python_ok() {
  local p="$RESTORE_PYTHON" parent link uid hops=0
  [[ $p = /* && -x $p && -f $p && $PYTHON_TARGET = /* ]] || return 1
  [[ $(readlink -e -- "$p") = "$PYTHON_TARGET" ]] || return 1
  while [[ -L $p ]]; do
    (( ++hops <= 40 )) || return 1
    parent="${p%/*}"; parent="${parent:-/}"
    [[ $(readlink -e -- "$parent") = "$parent" ]] && trusted_path "$parent" || return 1
    uid="$(stat -c %u -- "$p")" || return 1
    [[ $uid = 0 || $uid = "$EUID" ]] || return 1
    link="$(readlink -- "$p")" || return 1
    if [[ $link = /* ]]; then p="$link"; else p="$parent/$link"; fi
  done
  [[ $p = "$PYTHON_TARGET" && -f $p && -x $p ]] && trusted_path "$p"
}
if ! (
  files "$CHECK" "$CHECK_SETTINGS" "$APPROVED_SOURCE_FILE" &&
  filled "$RESTORE_PYTHON" "$PYTHON_TARGET" && python_ok &&
  [[ -O $CHECK && $CHECK_OUTPUT != "$RESTORE_TOOLS_DIR" ]] &&
  filled "$RESTORE_TOOLS_DIR" "$CHECK_OUTPUT" &&
  [[ $RESTORE_TOOLS_DIR = /* && $CHECK_OUTPUT = /* && -d $CHECK_OUTPUT && ! -L $CHECK_OUTPUT ]] &&
  [[ $(sha256sum <"$CHECK") = '3642ae5d13452f44b843fbc6783aca55d383e9ca63cd6619437dd6c7e57e3c8c  -' ]]
) >/dev/null 2>&1; then echo 'UNKNOWN unconfirmed 0'; exit 2; fi
export RESTORE_TOOLS_DIR CHECK_SETTINGS APPROVED_SOURCE_FILE CHECK_OUTPUT
printf 'NB-122 %s\n' "$MODE"
timeout -k 5s 45s "$RESTORE_PYTHON" -I -B "$CHECK" "$MODE" 2>/dev/null
)
```

## 멈춤 조건

번호와 상태가 해당 위치와 일치해야 한다. `MISMATCH`와 종료 1은 불일치, `UNKNOWN`과 종료 2는 확인 불가다. `objects`는 원본 객체, `database`는 DB 범위, `profile`은 상태나 설정이다. 숫자는 확인한 첫 불일치 종류에서 식별한 이름 수이며 0이어도 불일치일 수 있다. 출력 없음, 다른 출력 또는 다른 종료 코드도 중단하고 보고한다. 확인 도중 상태가 바뀌면 이전 결과는 폐기하고 새 폴더에서 다시 한다. 이 블록으로 복구나 권한 조정을 시도하지 않는다.
