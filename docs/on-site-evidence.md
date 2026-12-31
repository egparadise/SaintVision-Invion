# PC3에서 만든 증거를 넣는 방법

AC-12의 네 항목은 운영 환경에서만 잴 수 있습니다. 증거를 주지 않으면 `BLOCKED_EXTERNAL`로 남습니다.
증거를 주었는데 읽을 수 없거나 맞지 않으면 `FAIL`입니다. 판정은 `tools/on_site_evidence.py`가 합니다.
파일에 적힌 PASS는 쓰지 않고, 원자료와 운영 DB의 기록으로 다시 판정합니다.

```
python tools/collect_s12_acceptance_evidence.py --tenant <테넌트> --executor <실행한 사람의 역할> \
  --on-site-evidence <저장소 밖의 폴더> --release-manifest <승인한 이미지 목록>
```

- `INV_READINESS_DSN`에는 운영 DB의 읽기 연결을 넣습니다.
- 이미지 목록은 `tools/role_release_manifest.py`가 쓰는 파일과 같습니다. 후보 다섯 서비스가 모두 있어야 하며 커밋, DB 버전, 세대가 모두 맞아야 합니다.
- 판정할 때 노드 다섯 대가 모두 연결되어 있어야 합니다. 15초 안의 생존 신호와 현재 인증서를 확인합니다. 최종 판정 때도 같습니다.
- 저장소는 후보 커밋을 그대로 받은 깨끗한 상태여야 합니다.
- **증거 폴더는 저장소에 넣지 않습니다.** 기기 식별값과 주소가 들어 있습니다. 결과 묶음에는 건수, 초, 시각, 해시만 남습니다.

## 모든 증거 파일에 있어야 하는 것

파일 이름은 `<항목>.json`입니다. 아래 항목이 모두 있어야 하고, 다른 항목이 있으면 거절합니다.

| 이름 | 값 |
|---|---|
| `schemaVersion` | `saintvision-on-site-evidence:1` |
| `item` | 항목 이름 |
| `codeSha` | 후보 커밋 40자 |
| `images` | 이미지 목록의 서비스 이름과 `sha256:` 값 전부 |
| `environment`, `syntheticData` | `production`, `false` |
| `systemIdSha256` | DB 기록(`snapshot`)에 나오는 값 |
| `startedAt`, `finishedAt` | 측정의 시작과 끝. 시간대를 적습니다. 후보 커밋보다 뒤이고, 끝난 지 14일 안이며, 3일을 넘지 않아야 합니다 |
| `facts` | 항목별 원자료. 파일은 `{"file": "이름", "sha256": "해시"}`로 적습니다 |

## 항목별 원자료

**`authenticated-browser-acceptance-on-physical-node`**
- `login`: `tools/verify_portal_login_acceptance.py`의 결과 파일
- `nodes`: `tools/verify_five_node_browser_acceptance.py`의 결과 파일. 시험용 화면의 기록은 거절합니다.
- `confirmation`(파일의 맨 바깥): 사람의 확인입니다. `userId`, `confirmedAt`, `checked`(`["login","five-nodes","logout"]`)를 적습니다.
  결과에는 자동 측정과 따로 표시하고, 사용자는 해시로만 남깁니다. 사람의 확인이 자동 측정을 대신하지 않습니다.

**`five-node-full-journey`** — 번호만 적으면 상태, 시각, 노드는 운영 DB에서 읽습니다.
- `runs`: 노드 다섯 대에서 하나씩 성공한 실행. `[{"node": …, "run": …}, …]`
- `developmentRun`: 작업공간에서 시작해 성공한 실행
- `deployment`: 두 사람이 승인해 `pilot`에 올린 배포
- `recovery`: 실패한 실행과 그것을 이어받아 성공한 실행. `{"failedRun": …, "recoveredRun": …}`

**`real-pitr-target-time-recovery`** — 운영 DB를 덮어쓰지 않고 별도 서버에 복원합니다.
- 업무 쓰기를 멈춘 상태에서 아래 순서로 DB 기록을 만듭니다.
  1. `before`: 원본의 기록
  2. `targetTime`: 되돌릴 목표 시각
  3. 목표 시각 뒤에 자료를 하나 바꾸고 `after`: 원본의 기록. 이 시각을 장애 시각으로 봅니다.
  4. 장비 밖의 백업과 보관된 WAL로 별도 서버에 복원하고 `target`: 복원한 DB의 기록
  5. `still`: 원본의 기록. 원본이 그대로임을 보입니다.
- `backup`: 사용한 기준 백업의 번호. 운영 DB에 검증됨과 장비 밖으로 기록되어 있어야 합니다.
- 네 기록 모두 운영 DB의 모든 표와 정해진 내용 비교 표, 권한과 행 보안을 담아야 합니다. 하나라도 빠지거나 읽지 못했으면 거절합니다.
- `target`이 `before`와 행 수, 내용, 권한까지 같아야 합니다. 잃는 시간은 15분 이하여야 합니다.

**`operational-rpo-rto-measured`** — 위와 같은 원자료에 더해 서비스 전체를 되살린 기록이 필요합니다.
- `objectsSource`, `objectsTarget`: 원본과 복원한 파일 저장소의 목록
- `service`: 복원한 서비스의 답. `[{"check": …, "status": …, "at": …}, …]`이고 `page` 200, `ready` 200,
  `session-without-token` 401, `session-with-token` 200이어야 합니다.
- 서비스는 `target` 기록을 만든 뒤에 확인합니다. 그 시각을 복원이 끝난 시각으로 보며, 먼저 확인한 답은 거절합니다.
- 장애 시각부터 서비스가 답할 때까지 60분 이하여야 합니다.

DB 기록과 파일 목록은 아래 두 단독 블록으로 나누어 실행하고 각 종료 코드 `0`을 따로 확인합니다. 읽기만 하며 이미 있는 파일은 덮어쓰지 않습니다.

DB 기록(`snapshot`) 단독 실행:

```bash
python tools/on_site_evidence.py snapshot --dsn-env '<연결 문자열이 든 환경 변수 이름>' --out '<before|after|target|still>.json'
```

객체 저장소 사본 목록(`objects`) 단독 실행(없는 폴더·빈 폴더·심볼릭 링크·권한 부족으로 빈 목록이 성공 처리되지 않도록 실행 직전에 확인합니다):

```bash
bash -euo pipefail -c '
  folder="${1:?사본 폴더 미지정}" out="${2:?출력 파일 미지정}"
  test -d "$folder"
  test ! -L "$folder"
  test -r "$folder"
  test -x "$folder"
  links="$(find "$folder" -type l)"
  test -z "$links"
  files="$(find "$folder" -type f)"
  test -n "$files"
  python tools/on_site_evidence.py objects --folder "$folder" --out "$out"
' _ '<내려받은 사본 폴더>' '<objects-source|objects-target>.json'
```

## 최종 판정에서 다시 확인하기

묶음에는 원자료가 없으므로 `tools/check_s12_acceptance_shape.py`는 형식만 봅니다. 최종 판정은 원자료를 다시 읽어
같은 결과가 나올 때만 이 네 항목을 인정합니다. 명령은 `docs/release-workflows.md`에 있습니다.
최종 판정이 끝날 때까지 원자료 폴더를 바꾸거나 지우지 마세요.

## 이 도구가 증명하지 못하는 것

결과 묶음의 `limits`에도 같은 내용이 남습니다.

- 파일을 누가 어디서 만들었는지는 증명하지 못합니다. 숫자가 서로 맞고 운영 DB의 기록과 맞는지만 봅니다.
- 운영 환경이고 합성 자료가 아니라는 말은 작성자의 신고입니다. CI 실행, 일회용 이름의 DB, 다른 DB의 기록은 거절합니다.
- 복원한 서비스의 답이 정말 복원한 쪽에서 나왔는지는 작성자의 기록입니다.
- 노드 다섯 대가 서로 다른 실제 PC인지, 백업이 실제로 다른 장소에 있는지는 사람이 확인해야 합니다.
- 화면 도구를 시험용 옵션으로 실행했는지는 모두 가려내지 못합니다.
