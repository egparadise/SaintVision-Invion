---
doc_id: "PREREG-AC11-EXTERNAL-OBSERVER-V1"
title: "AC-11 외부 monotonic 관측자 24시간 창 사전 등록 (external-monotonic-v1, 비파괴)"
version: "1.0.0"
status: "proposed"
author: "Claude"
reviewer: "Codex"
audience: "agent"
updated: "2026-12-04T08:30:00+09:00"
timezone: "Asia/Seoul"
source_of_truth: "Git"
base_sha: "addc922274a8196a6e8174101c370d74fde62dba"
task_ids: ["S11-BE"]
tags: ["ac11", "long-soak", "external-observer", "preregistration", "adr-100", "claude"]
---

# AC-11 외부 monotonic 관측자 — 24시간 창 사전 등록

이 문서는 창을 **시작하기 전에** 판정 규칙을 고정한다. 창이 시작된 뒤에는 아래 값을 바꾸지 않는다. 바꿔야 하면 그 창을 버리고 새 revision으로 다시 등록한다.

## 1. 범위

- 대상: [[AC-11_long-soak_사내망_실행_절차]] §0의 `observer: external-monotonic-v1`과 criterion `externalObserverCoveragePpm >= 990000`.
- **비파괴만 한다.** TCP connect 후 즉시 close 한 번이 표본당 Node별 유일한 접촉이다. session·TLS·인증·요청 byte가 없고 fault injection(`controlled-v1`, G-24)은 이 등록의 범위가 아니다.
- 이 창 하나로 long-soak 축이 PASS가 되지 않는다. 열·전원·switch·WAN 고장 case, WS, storage/hosted reference가 같은 창에 별도로 필요하다(절차 §3). 이 창의 산출물은 `externalObserverReceipt`와 그 coverage 하나다.

## 2. 고정 값

| 항목 | 값 | 근거 |
|---|---|---|
| 생산자 | `tools/external_monotonic_observer.py`, 독립 검토를 받은 정확한 commit | 이 문서와 같은 branch |
| 창 길이 | `--duration-seconds 86400` (monotonic) | importer: `finishedAt - startedAt >= 24h` |
| cadence | 10초 | 설계 §2.1: 60초 이하 |
| `maxGapSeconds` | 60초. 연속 표본 간격이 60초를 넘으면 그 구간 전체가 `TELEMETRY_GAP`이고 coverage에 0을 더한다 | 설계 §2.1: gap을 채우지 않는다 |
| connect timeout | 3초, 다섯 Node 병렬 | 한 Node 지연이 tick을 늘리지 않게 |
| 통과 기준 | `coveragePpm >= 990000` (= 창의 99% 이상, 허용 gap 합계 ≤ 864초) | target registry criterion |
| coverage 정의 | 관측자 자신의 연속성. Node 도달 실패는 Node별 `unreachable`·`longestUnreachableSeconds`로 따로 기록하고 coverage에서 빼지 않는다 | 관측자 coverage와 telemetry coverage는 별개 지표(절차 §3) |
| 시계 | 판정은 monotonic만 쓴다. UTC는 기록하고 `maxWallMinusMonotonicMillis`로 벽시계 계단을 드러낸다 | 설계 §2.1: UTC와 monotonic offset을 함께 |

## 3. 대상과 ADR-100 범위

- 등록 Node 5, CP 독립 worker 4(`measurementEligible=true`), CP 겸임 1(`coLocatedWithControlPlane=true`, 제외). 생산자는 이 구성이 아니면 시작하지 않는다.
- 각 Node의 endpoint는 item 3 연결 owner가 확인한 **읽기 전용 TCP port 하나**다. 주소·port는 private targets 파일에만 두고 산출물에는 alias만 쓴다.
- 겸임 Node도 관측한다(등록 5대 smoke). 그 결과는 `coLocatedWithControlPlane=true`로 남고 CP 독립 4대 지표와 합치지 않는다.

## 4. 관측자 호스트

- **CP 호스트(Windows)도, 다섯 Node 중 하나도 아니다.** ADR-100 S07 4항: CP 호스트가 함께 사라지는 장애를 CP 자신의 시간으로 재면 공백을 숨긴다. 생산자는 target이 loopback이거나 자기 주소이면 거부한다.
- 가능한 한 CP·switch·WAN과 다른 전원·네트워크 장애 영역(설계 §2.1). 같은 switch에 있으면 그 사실을 실행 기록에 적는다.
- 24시간 동안 절전·재부팅·업데이트를 끈다. 한 번의 절전은 거의 확실히 864초 허용치를 넘는다.
- 2026-12-04 08:00 KST 기준: 승인된 여섯 번째 관측자 호스트는 **없다**(코디네이터 확인, 기록 검색 결과 승인된 배치 없음).

## 5. 시작 조건 — 모두 참일 때만 시작한다

| # | 조건 | 2026-12-04 08:00 KST 상태 |
|---|---|---|
| S1 | item 3이 검증한 inventory revision: Node별 `nodeId`·공개 인증서 fingerprint·`hostId`·`failureDomainId`·`coLocatedWithControlPlane`·`measurementEligible`·NTP source/offset/sync | **없음.** 유일한 파일은 09-30 `inventory.json`이고 fingerprint가 null, revision 필드가 없다 |
| S2 | 다섯 target이 live: 제품 heartbeat가 fresh하고 readiness 200 | **아님.** 07:53 KST PC3 readiness 503, DB listener 0, heartbeat 미검증. PC1/PC5 등록 identity 미결 |
| S3 | §4를 만족하는 관측자 호스트가 승인됨 | **없음** |
| S4 | 생산자 commit이 독립 검토를 통과함 | 검토 대기 |
| S5 | 그 commit의 clean checkout에서 실행 | 시작 시 확인 |

조건 하나라도 거짓이면 시작하지 않는다. 시작 직전 S1·S2를 다시 확인하고 그 시각을 KST로 남긴다.

## 6. 창 운영 규칙

- 실제 시작 시각 = samples 파일 header의 `startedAt`(UTC)을 KST로 환산한 값. **가장 이른 완료 = 실제 시작 + 24시간.**
- 창이 중간에 끊기면(end 기록 없음, exit 3) 그 창은 수용 근거가 아니다. **다른 날·다른 inventory·다른 SHA의 창과 이어 붙이지 않는다**(target v0 §5). 새 창을 처음부터 다시 연다.
- inventory revision이 창 도중 바뀌면 그 창은 그 revision에 결속되지 않으므로 버린다.
- 창 동안 같은 Node에 중복 관측 probe를 추가하지 않는다. 기존 CP heartbeat/observe loop는 그대로 둔다.

## 7. 산출물과 검증

- `<label>.samples.jsonl`(header, 표본, end), `<label>.summary.json`(공개 요약과 receipt). 둘 다 alias만 쓴다.
- 누구나 `python tools/external_monotonic_observer.py summarize --samples <file>`로 요약을 다시 계산해 대조한다. samples의 sha256이 요약의 `samplesSha256`이다.
- receipt는 importer가 요구하는 정확한 모양 `{kind: external-monotonic-v1, inventoryRevision, coveragePpm, redacted: true}`이며, 최종 physical report의 `inventoryRevision`·`metrics.externalObserverCoveragePpm`과 같아야 한다.
- exit: 0 완료+기준 충족, 1 완료+기준 미달, 2 입력 거부, 3 미완료.

## 8. 하지 않는 것

- 기준을 낮추거나 gap을 메우지 않는다. 짧은 창을 24시간으로 부르지 않는다.
- 고장을 주입하지 않는다. 노드 서비스·인증서·DB를 바꾸지 않는다.
- 관측자를 CP 호스트에 두고 외부 관측이라고 부르지 않는다.
