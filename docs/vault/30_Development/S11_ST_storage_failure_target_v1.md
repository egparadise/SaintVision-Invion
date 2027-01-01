---
doc_id: "TARGET-S11-ST-FAILURE-002"
title: "S11-ST storage failure target v1 (PITR 고장 시험 장소)"
version: "1.0.0"
status: "proposed"
author: "Claude"
reviewer: "Codex"
updated: "2027-01-02T00:40:00+09:00"
source_of_truth: "Git"
task_id: "S11-ST"
acceptance_id: "AC-11"
---

# S11-ST storage failure target v1 (PITR 고장 시험 장소)

[[S11_ST_storage_failure_target_v0]]의 PITR 축(`actual-pitr-rpo-rto-retention`)만 대체한다. 바뀌는 것은 **고장 세 가지를 일으키는 장소**뿐이다. 합격 숫자, 횟수, 시간은 v0과 같다. v0 파일은 고치지 않으며 storage reference, 22개 case, 결과 분류는 v0을 그대로 쓴다.

결정: 백업 고장 시험 세 가지는 운영 백업이 아니라, 운영 자료를 복사한 별도 PC에서 한다([[AC-11_소유자_결정_2027-01-02]]).

## 1. target entry

### `s11-st-actual-pitr-archive-failure-v1`

- axis: `actual-pitr-rpo-rto-retention`
- requiredEnvironment: `topology=physical`, `failureDomain=separate`, `archiveKind=operational`, `faultArchiveKind=operational-copy`, `sameHost=false`, `faultInjection=controlled-v1`.
- criteria (v0과 같음):
  - `consecutiveWeeklyRestoreSmokeWeeks >= 2`
  - `maxRestoreSmokeGapDays <= 7`
  - `retentionDays >= 35`
  - `rpoSeconds <= 900`
  - `rtoSeconds <= 3600`
  - `walArchiveFaultCaseCount >= 1`
  - `recoveryAfterWalArchiveFaultPassCount >= 1`
  - `silentArchiveLossCaseCount >= 1`
  - `recoveryAfterSilentArchiveLossPassCount >= 1`
  - `retentionInterruptionCaseCount >= 1`
  - `recoveryAfterRetentionInterruptionPassCount >= 1`
  - `falsePitrPassCount == 0`
  - `retainedBoundaryDeletionCount == 0`
  - `cleanupResidueCount == 0`

`archiveKind=operational`은 주간 복원, 35일 보존, 보관 목록, 삭제 기록이 **실제 운영 보관소**의 것이라는 뜻이다. `faultArchiveKind=operational-copy`는 고장 세 가지와 그 뒤의 복구가 **복사본**에서 이루어졌다는 뜻이다. 하나만 있거나 값이 다르면 거절한다.

## 2. 고장 세 가지의 이름

SHA-256 `03b0ac814b5683680ae1877ba290dd85c87a8652b3fbafa2c298d6b73350bc1b`.

```json
["PITR-ARCHIVE-NONZERO/physical/operational-copy","PITR-ARCHIVE-SILENT-EMPTY/physical/operational-copy","PITR-RETENTION-INTERRUPTION/physical/operational-copy"]
```

v0의 `…/physical/operational` 이름으로 낸 고장 결과는 v1에서 받지 않는다. 복사본에서 잰 결과를 운영 백업의 결과로 적는 것을 이름에서부터 막기 위해서다.

## 3. 지킬 것

- **운영 백업, 운영 WAL, 운영 DB, 복원 PC의 장비 밖 보관본에는 고장을 일으키지 않는다.** 보관을 끄거나, 명령을 바꾸거나, 파일을 지우거나, 디스크를 채우지 않는다.
- 별도 PC는 운영 DB가 있는 PC도, 장비 밖 보관본이 있는 PC도, 등록된 노드 다섯 대도 아니다. 복사본은 운영과 연결을 끊은 뒤 쓰며 운영 보관소를 쓰기 가능하게 연결하지 않는다.
- 복사본은 승인된 기준 백업과 WAL을 읽기만 해서 만든다. 복사한 시각, 원본 번호, 원본과 복사본의 SHA-256을 남긴다. 해시가 다르면 시작하지 않는다.
- 결과에는 `operational-copy`라고 적는다. 운영 백업이 그 고장을 견뎠다고 적지 않는다.
- 복사본의 복구 시간도 v0과 같은 RPO 900초, RTO 3,600초를 넘으면 불합격이다. 운영 복원 값과 섞어 평균 내지 않고 둘 가운데 나쁜 값을 쓴다.
- 시험 뒤 복사본, 복호화한 파일, 시험 설정의 처리와 잔여물 0건을 기록한다. 운영 자료이므로 접근 권한과 폐기 방법을 시작 전에 정한다.

## 4. 복사본으로 확인할 수 없는 것

| 항목 | 이유 | 따로 확인할 곳 |
|---|---|---|
| 운영 보관소의 35일 연속 보존 | 복사한 시점의 일부만 있다 | 운영 보관소의 보존 기록 |
| 운영 WAL 수집, 타이머, 장비 밖 전송, 경보 | 복사본에는 운영의 연결과 일정이 없다 | 운영 상태 점검 |
| 운영 디스크의 여유와 속도, 고장 중 운영 DB의 정지 시간 | 장비와 쓰기 양이 다르다 | 미확인으로 남는다 |
| 실제 업무 쓰기 중에 고장이 났을 때의 동작 | 복사본에는 실제 사용자가 없다 | 미확인으로 남는다 |
| 서비스 전체의 복구 시간 | DB만 복구한다 | 별도 복구 훈련 |
| 운영 계정과 권한 설정의 문제 | 복사본의 계정과 설정은 시험용이다 | 운영 권한 점검 |

미확인 항목은 통과로 적지 않는다.

## 5. 적용 규칙

- registry entry의 `sourceDocument`는 이 파일의 고정 commit, path, blob이다. 그 commit이 후보의 조상으로 남도록 merge commit으로만 합친다.
- registry, `TARGET_REGISTRY_BLOB`, 모든 importer의 고정값, 현장 입력 도구의 고장 이름, 시험은 이 문서 commit 위에 이어서 바꾸고 한 묶음으로 합친다. 일부만 들어간 판은 쓰지 않는다.
- 적용된 후보에서 새로 잰 결과만 받는다. 적용 전 후보의 결과에 이 기준을 소급하지 않는다.
- 별도 PC, 고장 주입 절차, 승인된 복사 방법이 없으면 시험하지 않고 `미충족`으로 적는다.
