# AC-11 비공개 현장 입력 v1

## 배치 부하 수집 계약

측정기는 UTF-8 JSON 객체 하나를 만든다. 이 객체 전체가 measurement.json의 axes 아래 physical-five-node-ac05-placement-load 값이다. 아래의 이름은 필수이며 다른 필드를 허용하지 않는다. 모든 해시는 소문자 hex, 시각은 UTC RFC3339다. 실제 자료는 저장소와 CI 밖에 둔다.

- sourceHeadSha, checkoutTreeSha는 각각 후보 커밋과 트리의 40자리 Git 값이다. cleanCheckout은 불리언, sourceRunId는 재사용하지 않는 문자열이다.
- nodes는 worker1, worker2, worker3, worker4, colocated를 키로 하고 현장 지정서와 동일한 서로 다른 장비 식별 해시 5개를 값으로 둔다. inventoryRevision은 지정한 구성의 SHA-256이다.
- environment는 topology가 physical-five-node, eligibleNodeCount가 4, excludedNodeCount가 1, comparableGroup이 inventoryRevision인 객체다.
- startedAt과 finishedAt은 전체 시험 시각이다. residue는 정리 후 남은 항목 배열이다.
- raw는 아래 다섯 필드만 담는다.
  - sourceHeadSha는 위와 같다. images는 역할명에서 실행 이미지 SHA-256(64자리, 접두어 없음)으로 가는 비어 있지 않은 객체다. 지정서의 images와 같아야 한다.
  - workers는 worker1부터 worker4까지 네 키를 갖는다. 각 값은 capacity와 reserved 두 객체다. 둘 다 같은 자원 이름을 키로 하고 같은 단위의 음이 아닌 정수를 값으로 둔다. reserved는 시작 직전 이미 예약한 양이다.
  - interruptions는 시험이 중단된 내역 배열이다. 중단 시 시각과 이유를 기록한다. 빈 배열만 합격할 수 있다.
  - requests는 실패까지 포함한 전 요청 배열이다. 각 원소는 requestIndex(0부터 연속), status(success, failure 또는 interrupted), startUs, endUs(시험 시작부터 단조 시계로 잰 마이크로초 정수), decision(실제 배치 worker1~4), snapshotId, schedulerInput, schedulerInputSha256, resources(해당 worker와 같은 자원 키의 요청량), error(성공 시 null, 실패 시 비식별 오류 분류)다. 실패 시 관측하지 못한 값은 null로 보존한다. 한 건이라도 실패하거나 중단되면 거절한다.
  - schedulerInput은 inv.scheduler.place에 넘긴 request, candidates, now, snapshot_id, policy_version이다. Request와 Candidate는 모든 dataclass 필드를 그대로 사용한다. Decimal은 문자열, 시각은 UTC, gpu_devices는 배열이다. node_id의 UTF-8 SHA-256이 nodes의 해당 값이다. schedulerInputSha256은 approvals.digest와 같이 키 정렬·공백 없는 Python JSON 기본 ASCII 인코딩으로 계산한다. snapshotId는 snapshot_id와 같아야 한다. 검증기가 같은 커밋의 place를 직접 호출한다. 자원 키는 cpuMillis, memoryBytes, gpuCount다.
  - 한 번에 겹쳐 실행한 예약 묶음 하나를 제출한다. 묶음이 끝날 때까지 예약을 유지한다. 도구는 모든 요청의 지연시간에서 최근접 순위 P95를 구하고 각 장비의 시작 예약량에 요청량을 더해 자원별 초과를 검사한다. 기준은 S05 자원 배치의 동시 50개, P95 2초 이하, 같은 입력의 배치 불일치와 예약 초과 각 0건이다.

## 후보 확정 전에 할 일

- 운영 관리자가 서로 다른 두 사람의 신원과 Ed25519 공개키를 별도 경로로 확인하고 Linux의 node_transition_approval.TRUST 아래 ac11-approvers/<승인자 UUID>/approver.pub와 approver.spki-sha256에 설치한다. 공개키는 PEM, 고정값은 DER SPKI의 SHA-256이다. 모든 상위 경로를 포함해 root 소유이며 심볼릭 링크, 그룹·타인 쓰기를 허용하지 않는다. 다른 업무의 승인 권한은 자동 승계하지 않는다. 저장소와 현장 입력에서 승인자 명부를 받지 않는다.
- 미등록 장애 복구 기준과 관측창을 승인하고 정본 등록표와 관련 Git blob 고정을 함께 검토한다. 이 버전은 두 조건이 해결되지 않아 현장 합격을 거부한다. 수집기 자동화와 보관 화면은 이후에 추가할 수 있다.
- 운영자는 전체 이력이 있는 깨끗한 후보 체크아웃과 Python 3.11 이상, 제품 인증 의존성을 준비한다. 후보에서 collect_release_verdict.py fetch로 네 GitHub 실행을 포함한 자료를 별도 비공개 디렉터리에 저장한다. 각 실행은 해당 SHA의 첫 시도 workflow_dispatch 성공이어야 한다. 저장된 runs.json에 expiresAt이 없으면 새로 fetch한다.

## 현장 지정과 서명

현장 담당자가 시험 전에 별도 장치에서 측정 키를 만든다. 모든 개인키는 담당자 장치에만 둔다. 지정서와 서명, 원본, JWKS는 공개 저장소와 CI 및 에이전트에 보내지 않는다. 아래 파일명은 고정이다. JSON은 UTF-8 원문 바이트 그대로 해시·서명하며 중복 키는 거절한다.

1. approval.json은 purpose(ac11-approval-v1), sourceHeadSha, requester(요청자 UUID), measurementKey(Ed25519 원시 공개키 hex), nodes, inventoryRevision, images, approvedAt, expiresAt, oidc(tenant_id, issuer, audience, client_id), jwksSha256을 담는다. 지정 시 실제 신원과 이미지, 장비 구성, 인증 정책과 유효기간을 확인한다. 구성 변경 시 기존 결과를 재사용하지 않는다.
2. approval.signatures.json은 요청자와 다른 승인자 두 명의 UUID에서 서명 hex로 가는 객체다. 서명 입력은 ASCII ac11-approval-v1, NUL 한 바이트, approval.json 원문 순서다. 세 공개키는 모두 달라야 한다.
3. measurement.json은 purpose(ac11-measurement-v1), sourceHeadSha, approvalSha256, signedAt, expiresAt, hosted, manual, axes를 담는다. measurement.sig는 ASCII ac11-measurement-v1, NUL, measurement.json 원문을 순서대로 결합한 바이트의 Ed25519 서명 원본이다. 유효기간은 지정서보다 길 수 없다.
4. hosted의 키는 ac11-migration-rehearsal.yml, ac11-security-scan.yml, ac11-accessibility-e2e.yml, ac11-aggregate.yml이다. 각 값은 run과 artifact 숫자 ID, digest(sha256: 접두어 포함), expiresAt이다. 측정 서명자는 GitHub에서 받은 원본과 대조하고 서명한다. 판정기는 선택한 실행, ZIP 해시, 기한, 종합 원본과 재계산 결과를 다시 대조한다.
5. manual에는 사람이 직접 작성한 기존 ac11-accessibility-manual-session-v1 세션을 넣는다. jwks.json은 지정한 인증 공개키 파일이다. 자동 실행 종료 뒤 사람이 시험하고, 그 뒤 다시 로그인하여 토큰을 표준 입력으로만 전달한다. 원본 JSON과 JUnit은 변경하지 않는다. 검증한 동일 실행에서 생성한 JUnit과 바이트가 같은 경우에만 수동 누락 한 건을 결합 결과로 대체한다.
6. 전체 실행은 python tools/collect_release_verdict.py judge --sha <후보 SHA> --out <fetch 디렉터리> --ac11-field <현장 디렉터리> 이다. 기존 S12 검증 인수는 그대로 필요하다. 거절 시 이전 판정 파일을 사용하지 않는다. 종료 2는 입력 거부, 1은 판정 실패다. AC-11 합격만으로 전체 인수가 완료되지 않는다.

## 네 축의 원본

axes는 각 축 이름에서 위 배치 계약의 공통 필드와 raw를 담은 객체로 간다. 각 축의 environment는 정본 requiredEnvironment를 만족해야 한다. 장시간 관측 이외에는 comparableGroup을 inventoryRevision으로 둔다.

- actual-pitr-rpo-rto-retention의 raw는 smokes, faults, archive, deleted, residue다. smokes는 시간순 실제 복원 배열이다. restoredThrough, incident, ready는 복원한 마지막 기록·장애·사용 가능 시각이다. expected와 observed는 원본과 복원본의 SHA-256이다. faults는 S11_ST_storage_failure_target_v0 §2.4의 세 식별자를 키로 하며 각 복원 기록에 sourceExit, verifierExit를 추가한다. archive는 보존 구간 순서로 from, through, sha256, observedSha256을 담은 실제 검증 목록이다. 끝 시각까지 공백 없이 이어져야 한다. deleted는 삭제된 기록의 시각 배열이고 residue는 공통 잔여 목록과 동일하다. 주간 간격은 달력상의 주차가 바뀐 횟수가 아니라 실제 경과 일수로 센다.
- physical-five-node-failure-recovery는 미등록이다. raw.trials는 kind(power/network/disk), worker, trial(1부터), lastSignal, detected, staleWrites, expected, observed, restoredAt을 담는다. 미복원 시 마지막 두 값은 null이다. 12회 선택은 복구율을 판정하지 않는다. 실측 복구 시각에 임의의 제한 시간을 두지 않는다.
- long-soak의 raw는 기존 물리 report, storage, hosted와 samplesSha256, progressSha256이다. samples.jsonl과 progress.jsonl 원본을 함께 둔다. 기존 24시간·외부 관측 및 10분 기록 검사를 그대로 적용한다. AC11_RECOVERY_NOT_REGISTERED는 장애 복구 등록 전, AC11_SOAK_WINDOW_NOT_REGISTERED는 고장 시험 창 승인 전을 뜻한다.

## 별도 검토 중인 고장 시험 창

이 절과 분리 창 구현은 사용자 승인 전에는 후보에 포함하지 않는다. 승인 뒤에는 두 사람이 서명하는 지정서에 faultWindow를 추가한다. from과 through는 지정 이후이며 측정 서명 전에 끝나는 UTC 구간이다. 기존 24시간 관측과 겹치지 않아야 한다. long-soak의 raw.faultEvents에는 POWER·SWITCH·WAN·NTP 각 두 사례와 WS-02의 전체 caseIdentity를 키로 넣는다. 각 값은 injectedAt과 recoveredAt이다. 검증기가 기록된 시작·복구 시각으로 종류별 최대 시간을 다시 계산한다. 하나라도 빠지거나 승인 범위를 벗어나거나 기존 측정값과 다르면 거절한다. 기존 관측 표본과 10분 기록, 등록된 시간 제한은 그대로 적용한다.
