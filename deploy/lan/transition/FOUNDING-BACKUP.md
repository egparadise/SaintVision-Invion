# 창설을 마친 뒤 첫 갱신 전에 백업하기

최종 창설 마감과 다섯 채널을 확인한 직후, **첫 갱신 요청 전**에 한 번 실행한다. 배정 차단과 쓰기 정지를 유지한다. 작업·복구·갱신이 진행 중이거나 창설 승인 원문의 SHA-256을 별도로 확인할 수 없으면 멈춘다. 백업 중 파일이 바뀌거나 채널이 바뀌면 새로 확인한다. 백업 도구가 업무를 자동으로 중단하지 않는다.

## 한 번 준비할 것

- Linux 각 장비에 승인된 도구와 Python, cryptography, age를 설치한다. PC3은 psycopg와 서버 버전에 맞는 pg_dump, PC4는 같은 버전 이상 pg_restore가 필요하다. PC3의 로컬 PostgreSQL 서비스 이름 하나로 창설 마감과 채널을 읽고 같은 스냅샷으로 전체 DB를 덤프할 수 있어야 한다. 접속 파일과 암호는 PC3에 둔다. 읽기 권한이나 행 보안 때문에 전체 덤프가 안 되면 진행하지 않는다.
- PC5는 기존 `SaintVisionIssuance/relay.json`의 node1~4 호스트 키 고정 SSH 설정과 node5의 고정된 managerImage를 사용하는 PC5 관리 이미지 경로(renewal_relay.routes → pc5_manager.manager), 기존 `writer-operator`의 암호화된 operator.pk8과 공개키·지문을 쓴다. PC4의 `operator.pub`와 `operator.spki-sha256`도 그 키와 일치시킨다. **서명 키를 만들지 않는다.** 정지 중계의 64KiB 메시지 채널로 백업을 보내지 않는다.
- root 소유이고 다른 사용자가 쓸 수 없는 도구 트리에서 `/opt/saintvision/founding-backup-endpoint`를 아래 고정 실행 파일로 설치한다. 경로는 현장 설치 경로에 맞춘다. 기존 정지 중계 권한만으로 이 명령을 실행할 수 없다면 관리자가 이 고정 명령만 허용할 때까지 중단한다. 일반 셸·임의 Python 실행 권한을 부여하지 않는다. 새 공유 폴더나 DB 포트는 필요 없다.

```sh
#!/bin/sh
exec /usr/bin/python3 -EsB /opt/saintvision/tools/node_founding_backup.py "$@"
```

각 Linux 장비의 `/etc/saintvision/node-transition-approval`가 아래 신뢰 폴더다. 그 아래에 root 소유 0600으로 `founding-backup.json`을 설치한다. 각 장비의 `slot`은 해당 node1~5, `workerRoot`는 서명된 fixed-host.json이 있는 절대 경로다. `approval`은 **최종 창설** 승인 JSON 원문의 절대 경로, `approvalSHA256`은 해당 원문을 독립 확인한 소문자 64자리다. PC3은 `service`에 로컬 PG 서비스 이름을 추가한다.

## PC4의 복구 신원

PC4 설정은 우선 `slot`을 `node4`로, `identity`를 기존 age 신원 절대 경로로 지정한다. 부모는 root 전용 0700, 파일은 root 전용 0400 또는 0600, 링크 금지다. PC4의 root 터미널에서 아래 명령으로 공개 수신자 한 줄을 확인한다.

```sh
/opt/saintvision/founding-backup-endpoint recipient
```

기존 신원이 없다는 사실과 보관 계획을 확인한 최초 한 번에만 다음 명령을 쓴다. 기존 파일을 덮어쓰지 않는다. 기존 키를 못 찾거나 읽기 오류가 나면 새 키로 대체하지 않는다.

```sh
/opt/saintvision/founding-backup-endpoint create-identity
```

**age-keygen이 만든 복구 신원은 암호 없이 저장된다.** PC4의 root 권한이나 디스크를 탈취한 사람은 백업 속 노드 개인 키와 DB를 읽을 수 있다. 암호화된 디스크와 별도 잠긴 복구 보관 정책이 필요하다. 신원을 PC5나 PC3에 옮기지 않는다. PC4에서 일반 스왑·메모리 덤프·최대 절전으로 평문이 남을 수 있으므로 비활성 또는 암호화 여부를 확인한다. 도구는 코어 덤프 한도를 0으로 하고 복호화 출력은 파이프와 메모리에서만 읽는다.

PC4에서 확인한 공개 수신자만 각 장비 설정의 `recipient`에 고정한다. PC4에는 추가로 `folder`(이번 전용 빈 절대 경로, root 0700), `expires`(첫 마감 허가를 모두 낼 때까지 유효하고 기존 서버와 다섯 노드 인증서의 가장 이른 만료 이하인 UTC 시각)를 지정한다. 신뢰 폴더 아래 `first-release-inventories`도 root 전용으로 준비한다. 모든 상위 폴더는 root 소유이고 그룹·기타 쓰기와 심볼릭 링크가 없어야 한다.

## PC5에서 한 번에 수집하고 서명하기

승인된 제품 폴더에서 PowerShell을 연다. 꺾쇠 부분을 실제 값으로 바꾼다. 원문과 빈 작업 폴더 모두 보호된 SaintVisionIssuance 아래에 두고 키 폴더와 구분한다.

```powershell
$Py = '<승인된 Python 절대 경로>'
$Approval = '<최종 창설 승인 원문 경로>'
$Pin = '<원문 SHA256>'
$End = '<PC4와 같은 UTC 만료 문자열>'
$Work = '<이번 전용 빈 폴더>'
& $Py -B tools/node_founding_backup_relay.py collect --approval $Approval --sha256 $Pin --expires $End --work $Work
if ($LASTEXITCODE -ne 0) { throw 'STOP' }
```

각 노드는 config에서 state를 제외하고 두 묶음을 각각 PC4 수신자로 바로 암호화한다. PC3은 DB도 파이프로 암호화한다. PC5에는 암호문만 통과한다. PC4가 11개 모두 age 인증, tar 전체 읽기와 노드 키·인증서·정책 대조, DB의 pg_restore 전체 SQL 출력 읽기(/dev/null)를 마친 뒤 목록이 나온다. **운영 DB에 복원하거나 복구된 서비스가 기동하는 시험까지 한 것은 아니다.**

조직, 세대, operation(최종 창설 작업 번호), previousBatch(그 창설 원문의 planDigest), 장비 다섯 대, 만료, 파일 11개를 대조한다. 맞으면 표시된 목록 해시를 다시 입력하고 기존 운영자 키 암호를 입력한다. PC4가 check_cutover로 재검증한 뒤 `Verified and pinned`와 같은 해시를 확인한다. PC4의 폴더에는 확장자가 .tar 또는 .dump인 **암호문** 11개와 backup.json, backup.sig가 남는다. 신뢰 폴더의 `first-release-inventories/<작업 번호>.sha256`에는 backup.json의 해시가 남는다. 첫 마감까지 이동·덮어쓰기·권한 변경을 하지 않는다.

## 표식이 있는 새 창설의 백업과 복원

PC4에는 이 판의 node_fixed_host와 node_signed_layout도 필요하다. 백업할 때 원래 노드는 서명된 배치와 실제 폴더를 전후로 검사한다. config 묶음은 최상위 .sv-founding-id, transition-layout/layout.json과 layout.sig 및 별도 .sv-host-evidence/fixed-host.json과 fixed-host.sig를 담는다. 마지막 두 파일은 workerRoot에서 가져온 증거이므로 config에 그대로 설치하지 않는다. state 묶음은 최상위와 journal 아래의 .sv-founding-id를 보존한다. 세 표식은 각각 root:root 0400인 32바이트 파일이다.

PC4는 목록을 만들거나 재개할 때 메모리에서 두 배치 서명과 조직·세대·장비·실행 파일·경로·배치 해시 및 세 표식의 SHA256을 대조한다. 누락, 다른 장비의 값, 서명이나 권한 불일치가 있으면 서명 단계로 가지 않는다. 이 확인은 백업 시점의 원본을 입증한다. 과거 배치에 표식을 임의로 추가하거나 기존 서명을 고치지 않는다.

**디스크를 잃은 뒤에는 복원 사본으로 기동하지 않는다.** 정상 재부팅으로 세 폴더와 표식 파일의 inode 및 표식 내용이 유지되면 기존 식별 검사를 통과할 수 있다. 새 디스크에 같은 내용을 풀어 inode가 바뀌면 node_fixed_host.check_sources가 거절한다. 배정을 보류하고 암호문, 서명과 원장을 그대로 보관한다. node_fixed_relocation.verify_relocation은 증거 검사 함수이며 이 판에는 이를 호출해 새 위치를 승인하는 운영 명령이 없다. 이미 완료한 창설은 node_founding_enroll.recover_committed로 재게시할 수 없다. 새 위치를 승인할 절차가 마련되기 전에는 기존 장비로 재등록하거나 새 창설을 임의로 실행하지 않는다.

## 끊겼을 때

- PC5에 온전한 backup.json이 있다면 입력값과 폴더를 그대로 두고 위 명령의 `collect`만 `resume`으로 바꾼다. PC4에서 다시 읽어 원문과 같을 때만 같은 서명과 핀을 확인한다.
- 그 전에 중단됐으면 부분 파일을 보존하고 원인을 확인한다. PC4와 PC5 모두 새 빈 작업 폴더를 지정하고 마감 상태가 그대로일 때만 다시 수집한다. 이미 핀이 있거나 원장·파일이 불일치하면 덮어쓰지 말고 중단한다.
- `STOP`, 원격 권한 실패, 다른 수신자, 복호화 실패, 예상 밖 파일, 시한 초과, 핀 불일치가 나오면 첫 갱신을 시작하지 않는다.
