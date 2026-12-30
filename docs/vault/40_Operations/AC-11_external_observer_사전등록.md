---
doc_id: "PREREG-AC11-EXTERNAL-OBSERVER-V1"
title: "AC-11 외부 monotonic 관측자 24시간 창 사전 등록 (external-monotonic-v1, 비파괴)"
version: "1.1.0"
status: "proposed"
author: "Kimi"
reviewer: "독립 검토 대기"
audience: "agent"
updated: "2026-12-30T11:55:17+09:00"
timezone: "Asia/Seoul"
source_of_truth: "Git"
base_sha: "7098e53ac89b9dcc7a51a6db82828caa09291de6"
task_ids: ["S11-BE"]
tags: ["ac11", "long-soak", "external-observer", "preregistration", "adr-100"]
---

# AC-11 외부 monotonic 관측자 — 24시간 창 사전 등록

이 문서는 창을 **시작하기 전에** 판정 규칙을 고정한다. 창이 시작된 뒤에는 값을 바꾸지 않는다. 바꿔야 하면 그 창을 버리고 새 revision으로 다시 등록한다. 여기 있는 alias·주소·시간은 모두 합성 예시이며 실제 관측이나 운영 수용을 기록하지 않는다.

## 1. 범위

- 대상: [[AC-11_long-soak_사내망_실행_절차]]의 `observer: external-monotonic-v1`과 criterion `externalObserverCoveragePpm >= 990000`.
- **비파괴만 한다.** TCP connect 후 즉시 close 한 번이 표본당 Node별 유일한 접촉이다. session·TLS·인증·요청 byte가 없고 fault injection(`controlled-v1`, G-24)은 이 등록의 범위가 아니다.
- 이 창 하나로 long-soak 축이 PASS가 되지 않는다. 열·전원·switch·WAN 고장 case, WS, storage/hosted reference가 같은 창에 별도로 필요하다. 이 창의 산출물은 `externalObserverReceipt`와 그 coverage 하나다.
- 자기 관측 receipt는 진단 근거로 보존할 수 있지만 importer가 독립 외부 관측 evidence로 수용하지 않는다.

## 2. 고정 값

| 항목 | 값 | 근거 |
|---|---|---|
| 생산자 | `tools/external_monotonic_observer.py`, 독립 검토를 받은 정확한 commit | 이 문서와 같은 branch |
| 창 길이 | `--duration-seconds 86400` (monotonic) | importer: `finishedAt - startedAt >= 24h` |
| cadence | 10초 | 설계: 60초 이하 |
| `maxGapSeconds` | 60초. 연속 표본 간격이 60초를 넘으면 그 구간 전체가 `TELEMETRY_GAP`이고 coverage에 0을 더한다 | gap을 채우지 않는다 |
| connect timeout | 3초, 다섯 Node 병렬 | 한 Node 지연이 tick을 늘리지 않게 |
| 통과 기준 | `coveragePpm >= 990000` (= 창의 99% 이상) | target registry criterion |
| coverage 정의 | 관측자 자신의 연속성. Node 도달 실패는 Node별 `unreachable`·`longestUnreachableSeconds`로 따로 기록하고 coverage에서 빼지 않는다 | 관측자 coverage와 telemetry coverage는 별개 지표 |
| 시계 | coverage 판정은 monotonic만 쓴다. UTC는 기록하고 `maxWallMinusMonotonicMillis`로 벽시계 계단을 드러낸다 | UTC와 monotonic offset을 함께 기록 |
| UTC 연장 | monotonic 24시간 후 UTC 경과가 24시간 미만이면 같은 cadence로 계속 표본을 찍는다. 연장은 최대 3600초이고, 그래도 UTC 24시간에 못 미치면 게시하지 않는다 | importer는 UTC 창도 검사 |

## 3. 대상과 ADR-100 범위

- 등록 Node 5, CP 독립 worker 4(`measurementEligible=true`), CP 겸임 1(`coLocatedWithControlPlane=true`, 제외). 생산자는 이 구성이 아니면 시작하지 않는다.
- 각 Node의 endpoint는 연결 owner가 확인한 **읽기 전용 TCP port 하나**다. 주소·port는 private targets 파일에만 두고 산출물에는 alias만 쓴다.
- 겸임 Node도 관측한다. 그 결과는 `coLocatedWithControlPlane=true`로 남고 CP 독립 4대 지표와 합치지 않는다.
- `tools/external_monotonic_observer.targets.example.json`은 TEST-NET 주소와 합성 alias만 사용한 형식 예시다. 실제 inventory revision·endpoint·승인으로 간주하지 않는다.

## 4. 관측자 호스트와 자기 관측 예외

- 기본적으로 관측자는 **CP 호스트도, 다섯 Node 중 하나도 아니어야** 하며 자기 target을 거부한다. CP 호스트가 함께 사라지는 장애를 CP 자신의 시간으로 재면 공백을 숨길 수 있다.
- 별도 소유자 승인이 있는 경우에만 `--allow-self-target ALIAS`로 자기 target 정확히 한 대를 허용한다. 옵션이 없으면 거부하고, 두 대 이상 또는 옵션으로 지정하지 않은 자기 target도 거부한다. 나머지 자기 주소·DNS 겹침·중복 주소·loopback·unspecified·link-local 검사는 그대로다.
- samples header, summary, receipt에는 자기 관측 시 `selfObserved=true`, `selfObservedTargetAlias=ALIAS`, `independentExternalObservation=false`를 기록한다. 표시가 없거나 모순되면 `summarize`와 importer는 거부한다. 기본 외부 관측은 각각 `false`, `null`, `true`다.
- 자기 관측은 자기 장애와 독립 장애 영역을 입증하지 않는다. 자기 관측 coverage를 독립 외부 coverage로 부르거나 AC-11 PASS로 승격하지 않는다.

## 5. 시작 조건 — 모두 참일 때만 시작한다

| # | 조건 | 현재 상태 |
|---|---|---|
| S1 | 검증된 inventory revision과 Node별 `nodeId`·공개 인증서 fingerprint·`hostId`·`failureDomainId`·CP 겸임·측정 eligible·NTP 상태 | **미확인. 운영 입력 대기** |
| S2 | 다섯 target이 live: 제품 heartbeat가 fresh하고 readiness 200 | **미확인. 운영 입력 대기** |
| S3 | 독립 외부 관측 호스트와 장애 영역이 확인되거나, 자기 관측이면 별도 소유자 승인과 한계 기록이 있음 | **미확인. 운영 입력 대기** |
| S4 | 생산자 commit이 독립 검토를 통과함 | **독립 검토 대기. 검토 전 관측 시작 금지** |
| S5 | 검토된 그 commit의 clean checkout에서 실행 | 시작 시 확인 |

조건 하나라도 거짓이면 시작하지 않는다. 시작 직전 S1·S2를 다시 확인하고 그 시각을 KST로 남긴다. 이 문서와 합성 시험 통과는 운영 수용이 아니다.

## 6. 창 운영 규칙

- 실제 시작 시각 = samples 파일 header의 `startedAt`(UTC)을 KST로 환산한 값. **가장 이른 완료 = 실제 시작 + 24시간.**
- 창이 중간에 끊기거나 계획 길이보다 일찍 끝나면 그 창은 수용 근거가 아니다. **다른 날·다른 inventory·다른 SHA의 창과 이어 붙이지 않는다.** 새 창을 처음부터 다시 연다.
- inventory revision이 창 도중 바뀌면 그 창은 그 revision에 결속되지 않으므로 버린다.
- 창 동안 같은 Node에 중복 관측 probe를 추가하지 않는다. 기존 CP heartbeat/observe loop는 그대로 둔다.

## 7. 산출물, 10분 진행 기록과 검증

- `<label>.samples.jsonl`(header, 표본, end)과, **게시 가능한 창일 때만** `<label>.summary.json`(공개 요약과 receipt)을 쓴다. 게시 불가 창은 receipt 없는 `<label>.diagnostic.json`만 쓴다. 모두 alias만 쓴다.
- 게시 가능 = end 기록이 있고 계획 길이를 채움 + header 값이 §2와 정확히 같음 + monotonic 창 ≥ 86400초 + UTC 창 ≥ 86400초다. 아니면 `notPublishableReasons`에 이유를 남긴다.
- `run --progress-log <S01-progress.jsonl>`은 최종 summary와 섞지 않고 별도 JSONL에 `external-monotonic-progress:2` 진행 기록을 남긴다. monotonic 600초 경계 이후 첫 표본을 기록한 직후, 그때까지의 **정확한 samples byte 수·SHA-256·표본 수·실제 monotonic offset**과 예정 `intervalEndMonoOffsetNs`·`timing`을 한 줄로 기록한다. 예정 경계와 실제 offset이 같을 때만 `on-time`이고, 늦으면 `late`다. 24시간·10초 창에서는 600초와 1200초 등 매 경계가 필요하다. stall이 있으면 기록도 늦어지고 gap은 숨기지 않는다.
- 실행 중인 원본의 현재 진행 기록은 `python tools/external_monotonic_observer.py progress --samples <samples.jsonl>`로 계산한다. 이 수동 기록은 `timing=ad-hoc`이므로 예정 구간을 닫는 증거로 사용할 수 없다. S01 운영자는 예정 기록을 창 밖의 보존 영역에 그 시점 기록으로 남긴다.
- `python tools/external_monotonic_observer.py verify-progress --samples <samples.jsonl> --progress-log <S01-progress.jsonl>`은 시작 시각부터 마지막으로 관측된 offset까지 이미 끝난 600초 구간을 모두 계산하고, 각 구간에 정확히 한 개의 `on-time` 기록이 있는지 검사한다. 실행 중 아직 끝나지 않은 현재 구간은 누락으로 세지 않는다. 각 기록의 byte·monotonic offset·구간 순서와 중복, 최종 원본의 해당 byte prefix SHA-256·표본 수·실제 offset도 다시 계산하고 `summarize`로 samples 전체를 검증한다. `late`나 `ad-hoc` 기록은 prefix가 맞아도 빠진 구간을 정상으로 바꾸지 못한다. 하나라도 빠지면 `verified=false`, `status=INCOMPLETE`, 종료 코드 3과 함께 누락 구간의 offset·UTC 목록과 `lastVerifiedContiguousInterval`을 출력한다. 중복·순서 위반·변조는 종료 코드 2로 거부한다.
- **신뢰 한계:** S01이 창 당시 외부 보존 영역에 남긴 진행 로그와 최종 원본을 대조하면 초기 표본의 사후 변경을 탐지할 수 있다. 그러나 로그와 원본을 모두 같은 보안 영역에서 사후 조작하는 경우까지 막는 서명 시스템은 아니다. 진행 로그 자체의 독립 보존과 시점 증거는 S01 운영 책임이다.
- `summarize`는 header와 모든 표본의 type을 다시 검증하고 하나라도 어긋나면 거부한다(exit 2). 잘린 마지막 줄은 미완료(exit 3)다. samples 전체의 SHA-256이 요약의 `samplesSha256`이다.
- receipt는 `{kind: external-monotonic-v1, inventoryRevision, coveragePpm, redacted: true, selfObserved, selfObservedTargetAlias, independentExternalObservation, samplesSha256, observerHostAlias}` 모양이다.
- physical importer는 `--observer-samples <원본 samples.jsonl>`을 요구하고 원본에서 summary를 다시 계산한다. receipt의 모든 필드와 `samplesSha256`, 자기 관측 표시, 5+4+1 target topology, report 시작·종료 시각, inventory revision, coverage가 원본과 다르거나 원본이 없거나 게시 불가 창이면 거부한다.
- importer는 `selfObserved=false`, `selfObservedTargetAlias=null`, `independentExternalObservation=true`인 원본과 receipt만 독립 외부 관측으로 수용한다. 손으로 독립 외부 값으로 바꾼 receipt도 원본이 자기 관측이면 거부한다.
- 저 coverage는 importer 입력 형식 오류가 아니라 기존 criterion대로 `MEASURED_FAIL`이다. reference-only dry-run은 physical samples 없이 `NOT_OBSERVED`를 유지한다.
- 관측·요약 exit: 0 게시 가능+기준 충족, 1 게시 가능+기준 미달, 2 입력 거부, 3 미완료·조기 종료, 4 완료했지만 게시 불가다. `verify-progress`는 0 모든 경과 구간 검증, 2 잘못된 입력, 3 구간 누락·불완전이다. 자기 관측의 exit 0은 자기 관측 창의 continuity 기준 충족만 뜻하며 독립 외부 관측이나 AC-11 수용이 아니다.

## 8. 하지 않는 것

- 기준을 낮추거나 gap을 메우지 않는다. 짧은 창을 24시간으로 부르지 않는다.
- 고장을 주입하지 않는다. 노드 서비스·인증서·DB를 바꾸지 않는다.
- 옵션 없이 자기 target을 허용하거나 자기 관측 receipt를 독립 외부 관측이라고 부르지 않는다.
- 실제 관측·운영 수용이 없는 상태에서 합성 예시나 fake-clock 시험을 실측 evidence로 제시하지 않는다.
