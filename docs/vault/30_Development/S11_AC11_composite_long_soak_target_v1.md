---
doc_id: "TARGET-S11-AC11-COMPOSITE-LONG-SOAK-002"
title: "S11 AC-11 composite long-soak target v1 (고장 시험 창 분리)"
version: "1.0.0"
status: "proposed"
author: "Claude"
reviewer: "Codex"
updated: "2027-01-02T00:40:00+09:00"
source_of_truth: "Git"
task_id: "S11-BE"
acceptance_id: "AC-11"
---

# S11 AC-11 composite long-soak target v1 (고장 시험 창 분리)

[[S11_AC11_composite_long_soak_target_v0]]을 대체한다. 바뀌는 것은 **계획한 고장을 24시간 관측과 다른 시간에 일으킨다**는 점뿐이다. 합격 숫자, 횟수, 시간, 14개 case, 20개 fault class는 v0과 같다. v0 파일은 고치지 않는다. 여기에 적지 않은 case 설명, fault class 목록, 온도 기준, 측정 방법과 신뢰 경계는 v0을 그대로 쓴다.

결정: 장애 시험은 24시간 관측과 다른 시간에 한다([[AC-11_소유자_결정_2027-01-02]]).

## 1. target entry

- `targetId`: `s11-ac11-composite-long-soak-v1`
- `axis`: `long-soak`
- `requiredEnvironment`: v0의 열 항목을 그대로 쓰고 `caseWindowPolicy=separate-preregistered-v1`을 더한다. `windowClass=physical-24h`는 조용한 관측 창을 뜻한다.
- case 배열 SHA-256 `d4638030330f8c2ba857e63976cc050bf2d631491d59472fab225142eccd49c3`, fault class 배열 SHA-256 `62aa166b06ac2b91adef51b5af10d2d2939da5e8a9e008e2a4104b8865cfd27b`는 v0과 같다.

### 1.1 criteria (v0과 같음)

| metric | operator | value | 의미 |
|---|---:|---:|---|
| `windowSeconds` | `gte` | 86400 | 동일 inventory·release SHA의 연속 물리 관측창 |
| `registeredNodeCount` | `eq` | 5 | 서로 다른 node identity·인증서·epoch |
| `eligibleNodeCount` | `eq` | 4 | CP 독립 Ubuntu timed 분모 |
| `excludedNodeCount` | `eq` | 1 | CP 겸임 Node |
| `cpIndependentWorkerHostCount` | `eq` | 4 | 물리 독립 worker host |
| `cpColocatedNodeCount` | `eq` | 1 | CP와 장애 영역을 공유하는 Node |
| `requiredCaseCount` | `eq` | 14 | §2 exact case universe |
| `executedRequiredCaseCount` | `eq` | 14 | 중복 없이 전부 실행 |
| `telemetryCoveragePpm` | `gte` | 990000 | 60초 이하 sampling cadence에서 유효 표본 비율 |
| `externalObserverCoveragePpm` | `gte` | 990000 | CP 장애 중에도 유지되는 별도 observer 표본 비율 |
| `minThermalHeadroomMilliC` | `gte` | 5000 | inventory에 pin한 vendor critical limit까지 최소 여유 |
| `thermalThrottleSeconds` | `eq` | 0 | eligible worker 열 throttle 누적 |
| `criticalThermalEventCount` | `eq` | 0 | critical sensor event |
| `plannedPowerFaultCaseCount` | `gte` | 2 | worker와 CP source-loss 각 1건 이상 |
| `powerRecoveryPassCount` | `gte` | 2 | 두 power case 복원·identity 재확인 |
| `maxPowerRecoverySeconds` | `lte` | 900 | 외부 monotonic observer 기준 |
| `unexpectedPowerLossCount` | `eq` | 0 | 계획 밖 reboot/source loss |
| `maxAbsClockSkewMillis` | `lte` | 5000 | 커널 적격성 경계와 같은 ±5초 |
| `clockSkewUnmeasuredSampleCount` | `eq` | 0 | online eligible worker의 NULL/비유한 표본 |
| `clockResyncPassCount` | `gte` | 1 | source loss 뒤 동기화 회복 |
| `maxClockResyncSeconds` | `lte` | 300 | 외부 monotonic observer 기준 |
| `switchFaultCaseCount` | `gte` | 2 | worker uplink와 CP uplink 각 1건 이상 |
| `switchRecoveryPassCount` | `gte` | 2 | 링크·mTLS·identity 복원 |
| `maxSwitchRecoverySeconds` | `lte` | 300 | 외부 observer 기준 |
| `wanFaultCaseCount` | `gte` | 2 | path loss와 latency/loss impairment |
| `wanRecoveryPassCount` | `gte` | 2 | 새 ticket을 포함한 remote path 복원 |
| `maxWanRecoverySeconds` | `lte` | 120 | 외부 client 기준 |
| `wsSteadySessionCount` | `gte` | 4 | eligible Ubuntu worker별 실제 session 1개 이상 |
| `wsRoundTripCount` | `gte` | 1000 | 전체 창의 sequence+nonce 검증 round trip |
| `wsReconnectPassCount` | `gte` | 1 | WAN loss 뒤 새 30초 ticket으로 재연결 |
| `maxWsReconnectSeconds` | `lte` | 60 | 외부 client 기준 |
| `wsPayloadMismatchCount` | `eq` | 0 | byte/sequence/nonce 불일치 |
| `wsDuplicateExecutionCount` | `eq` | 0 | reconnect 뒤 명령 중복 실행 |
| `unauthorizedWsReplayAcceptanceCount` | `eq` | 0 | 만료·재사용 ticket 수락 |
| `storagePhysicalReferencePassCount` | `eq` | 1 | #185의 같은 창·SHA·inventory 물리 reference |
| `hostedDriftReferencePassCount` | `eq` | 1 | 같은 code SHA의 hosted reference가 red가 아님 |
| `hostedDriftReferenceFailureCount` | `eq` | 0 | known hosted regression 없음 |
| `memoryGrowthBytes` | `lte` | 268435456 | physical storage reference와 동일 정의 |
| `fileDescriptorGrowthCount` | `lte` | 32 | physical storage reference와 동일 정의 |
| `dbConnectionGrowthCount` | `lte` | 4 | physical storage reference와 동일 정의 |
| `falseSuccessCount` | `eq` | 0 | 오류·미관측을 성공으로 기록한 수 |
| `classificationMismatchCount` | `eq` | 0 | §3 밖/오분류 fault |
| `unexpectedProcessRestartCount` | `eq` | 0 | 계획 fault 밖 CP·Node·DB·proxy restart |
| `identityDriftCount` | `eq` | 0 | node/cert/epoch/inventory revision drift |
| `committedDataLossCount` | `eq` | 0 | committed object/workspace/result 손실 |
| `staleWriteCount` | `eq` | 0 | fenced/old epoch write 수락 |
| `unclassifiedFaultCount` | `eq` | 0 | §3 exact class 밖 fault |
| `cleanupResidueCount` | `eq` | 0 | fault shaping·임시 session·test object residue |

## 2. 두 창

- **조용한 관측 창**: 끊기지 않은 24시간 이상이다. 계획한 고장을 넣지 않는다. `windowSeconds`는 이 창만 센다. 외부 관측의 건강 판정은 [[AC-11_external_observer_사전등록]] 그대로다.
- **고장 시험 창**: 시작 전에 승인된 지정서에 시작과 끝을 적는다. 아래 아홉 case의 주입과 복구가 모두 이 창 안에서 끝난다.

```json
["NTP-01/ubuntu-worker/source-loss","NTP-02/ubuntu-worker/resync","POWER-01/ubuntu-worker/controlled-source-loss","POWER-02/control-plane/controlled-source-loss-external-observer","SWITCH-01/ubuntu-worker/uplink-loss","SWITCH-02/control-plane/uplink-loss-external-observer","WAN-01/remote-operator/path-loss","WAN-02/remote-operator/latency-loss","WS-02/ubuntu-worker/reconnect-after-wan-loss"]
```

- 두 창은 1초도 겹치지 않는다. 어느 쪽이 먼저여도 된다.
- 두 창의 release SHA, inventory revision, 장비 구성은 같다. 사이에 다시 배포하거나 구성을 바꾸면 둘 다 새로 한다.
- 시작한 뒤 창을 옮기거나 늘리지 않는다. 창 밖에서 일어난 주입이나 복구는 `INVALID_RUN`이다.
- 고장 시험 창에도 외부 관측기를 별도 실행 번호로 돌린다. 복구 시간은 그 원본으로 잰다. 이 원본이 없거나 자기 관측이면 복구 시간을 만들지 않는다. 이 창의 비정상 표본은 계획한 고장의 결과이므로 조용한 창의 건강 판정에 넣지 않는다.
- `STORAGE-01`의 24시간 storage soak는 조용한 관측 창과 시작, 끝이 같다. 그 안에 들어 있던 물리 storage 고장 세 가지의 주입은 고장 시험 창에서 한다.
- 부분 창을 더해 24시간을 채우지 않는다. 고장 시험 창의 길이는 24시간에 넣지 않는다.

## 3. 아직 도구가 확인하지 못하는 것

지금 importer는 고장 시험 창의 지정, 겹침, 외부 관측 원본, storage 고장의 창을 읽지 않는다. 그래서 **모든 criterion이 맞아도 계속 통과를 거부한다.** 이 네 가지를 모두 원본으로 확인하는 importer와 부정 시험이 독립 검토를 받은 뒤에만 그 거부를 푼다. 보고서에 적힌 복구 시각만 맞춰 보는 것으로는 풀지 않는다.

## 4. 적용 규칙

- registry entry의 `sourceDocument`는 이 파일의 고정 commit, path, blob이다. merge commit으로만 합친다.
- 적용된 후보에서 새로 잰 결과만 받는다.
- CP와 독립된 Ubuntu 장비 네 대가 없으면 `eligibleNodeCount`와 `cpIndependentWorkerHostCount`를 채울 수 없으므로 `미충족`이다. 숫자를 낮추지 않는다.
