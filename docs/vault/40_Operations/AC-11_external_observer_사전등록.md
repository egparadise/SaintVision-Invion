---
doc_id: "PREREG-AC11-EXTERNAL-OBSERVER-V1"
title: "AC-11 외부 monotonic 관측자 24시간 창 사전 등록 (external-monotonic-v1, 비파괴)"
version: "1.7.0"
status: "proposed"
author: "Kimi"
reviewer: "독립 검토 대기"
audience: "agent"
updated: "2027-01-02T07:30:00+09:00"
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
- **비파괴만 한다.** TCP connect 후 즉시 close 한 번이 표본당 Node별 유일한 접촉이다. Node에는 session·TLS·인증·요청 byte가 없고 fault injection(`controlled-v1`, G-24)은 이 등록의 범위가 아니다.
- 10분 기록마다 서비스 이름 하나(targets 파일의 `service`)에 DNS 조회 한 번과 인증서·호스트 이름을 검증하는 TLS handshake 한 번을 한다. handshake가 끝나면 응용 데이터 없이 닫는다.
- 하트비트는 표본마다 읽기 전용 조회기로 읽는다. 조회기는 쓰기를 하지 않으며 이 도구는 자격 증명을 만들지 않는다. `run --heartbeat-reader <private 파일>`을 주면 `api-service-account` 조회기를 쓴다. 관측 전용 IdP client 하나의 서비스 계정이 client-credentials 토큰을 받고, API는 그 주체에게 **한 프로젝트의 `GET /v1/projects/{project}/nodes` 하나만** 허용한다. 응답의 `heartbeatAuthenticated`가 참인 Node만 `authenticated=true`가 되고, `observedAt`(같은 조회의 DB 현재 시각)이 `sourceNow`가 된다. 옵션이 없으면 `unconfigured` 조회기라 모든 하트비트가 `UNVERIFIED`이고 최종 판정은 통과하지 않는다.
- `heartbeatAuthenticated`는 `observation.accept`만 쓰는 `probe_started_at`과 짝을 이룬 하트비트(0–10초), 현재 복구 epoch, 활성·미만료·같은 epoch 채널, 현재 채널 버전의 `provision` 감사 시각 이후라는 조건을 모두 만족할 때만 참이다. 등록 기본값, 짝 없이 다시 쓴 값, 재등록·인증서 전환·폐기 전의 하트비트는 참이 되지 않는다.
- 조회기 private 파일은 `tokenUrl`, `apiBaseUrl`(https만), `projectId`, `clientId`, `clientSecretFile`, `caFile`, `nodes`(5 alias → `nodeId`)만 가진다. client secret은 저장소 밖, 소유자만 읽는 파일(POSIX `0600`·본인 소유, Windows는 본인 프로필 아래)에서 토큰을 받을 때마다 읽고 보관하지 않는다. 토큰은 메모리에만 두며 표본·10분 기록·stdout·stderr에는 고정 오류 코드만 남는다. 토큰 갱신 실패·폐기·로그인 서버 재시작은 그 표본을 `UNVERIFIED`(`token_*`, `api_unauthorized` 등)로 남기고 다음 표본에서 다시 시도한다. **한계:** API가 토큰을 오프라인으로 검증하므로 client 비활성화나 secret 교체로 이미 발급된 토큰을 회수할 수 없고, 폐기된 토큰도 만료 때까지 유효하다. 이 기간은 API가 관측 토큰의 수명(`exp - iat`)을 300초 이하로 강제해 최대 300초로 묶이며, IdP 관측 client의 `access.token.lifespan`도 300으로 고정하고 검사기가 확인한다. API는 조회마다 토큰을 다시 검증하므로 만료된 토큰은 다음 조회에서 바로 거절된다. 전용 `service` actor_type은 마이그레이션이 필요해 후속 개선으로 남기고, 지금은 감사 기록에 `actor_type=system`, `actor_id=service:oidc:<hash>`로 남긴다.
- 이 창 하나로 long-soak 축이 PASS가 되지 않는다. 열·전원·switch·WAN 고장 case, WS, storage/hosted reference가 별도로 필요하다. 이 창의 산출물은 `externalObserverReceipt`, 그 coverage와 10분 기록이다. 지금 physical importer는 report 하나에 14개 고장 case와 이 관측 창을 같은 시작·종료 시각으로 묶는다. 그래서 그런 report는 아래 규칙과 충돌하고 `MEASURED_PASS`가 될 수 없다(§7). 고장 case는 [[S11_AC11_composite_long_soak_target_v1]]에 따라 별도 창에서 한다. importer가 그 창의 원본을 확인하게 될 때까지 통과 거부는 그대로다.
- **이 24시간 관측 창에는 계획된 고장(전원·switch·NTP·WAN 등)을 넣지 않는다.** 장비가 60초 이상 끊기거나 한 10분 구간에 비정상 표본이 3개를 넘으면 그 구간은 `UNHEALTHY`이고, 창 전체의 비정상 표본이 1%를 넘어도 창은 통과하지 않는다. 고장 구간을 판정에서 빼는 기능은 없다. 물리 고장 case는 이 창과 겹치지 않는 별도 창에서 하기로 2027-01-02에 정했다.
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
| 10분 기록 간격 | 600초(monotonic). 24시간 창은 144개 | header `progressPolicy.intervalSeconds`. 600초가 아니면 게시 불가 |
| 제때 기록 | 구간 경계 뒤 **60초 이내**에 그 구간의 표본과 기록이 쓰였으면 `on-time`. 60초를 넘으면 `late`이고 빈 구간을 메우지 못한다 | 소유자 결정(2026-12-30). header `onTimeGraceSeconds` |
| 하트비트 신선도 | 기록 시점의 최신 인증 하트비트가 **15초 이하**이고 미래가 아니어야 `FRESH` | `Codex ToolGateway 실행 허가와 Sandbox 계약`(heartbeat 15초 이내·미래 아님), `tools/five_node_lab_preflight.py` `FIVE_NODE_FRESHNESS_SECONDS`. 소유자 결정(2026-12-30) |
| 하트비트 이탈 | 구간 안에서 관측된 가장 긴 경과가 **60초 초과**면 `departed` | AC-07 노드 Heartbeat 이탈 감지 ≤ 60초, `observation.py` offline 전이(60초) |
| 조회 시계 허용 | 조회 원천의 현재 시각(`sourceNow`)이 표본 UTC보다 5초 이상 이르거나 timeout+5초 이상 늦으면 그 읽기는 `UNVERIFIED` | 같은 계약의 clock skew ±5초, `observation.py` admission ±5초 |
| 비정상 표본 | 한 장비의 한 표본에서 TCP 실패, 미확인 읽기, 오래된 하트비트(15초 초과), 미래 시각 하트비트 중 하나라도 있으면 그 표본은 **비정상 표본 하나**다. 종류가 섞이거나 번갈아도 하나로 센다 | 소유자 결정(2026-12-30, c1bbafa9 검토 반영) |
| 연속 비정상 | 같은 장비의 비정상 표본이 **60초 이상** 이어지면 그 구간은 실패다. 이어진 시간은 첫 비정상 표본부터 다음 정상 표본까지(아직 이어지면 기록 표본까지)이고 구간 경계를 넘어 이어 센다 | 같은 결정. header `failureRunSeconds`. target registry에 Node별 도달성 criterion이 없어 더 엄격한 등록 기준은 없다 |
| 구간 비정상 수 | 한 10분 구간에서 같은 장비의 비정상 표본이 **3개를 넘으면** 그 구간은 실패다 | 같은 결정. header `intervalAbnormalSampleLimit` |
| 24시간 비정상 비율 | 창 전체에서 한 장비의 비정상 표본이 **1%를 넘으면**(10000 ppm 초과) 최종 판정은 통과하지 않는다. 마지막 10분 경계 뒤 기록 없는 표본도 센다 | 같은 결정. header `windowAbnormalSamplePpmLimit`. registry의 `externalObserverCoveragePpm >= 990000`과 같은 1%이며, 저장소의 SLO·인수 문서에 장비별로 더 엄격한 가용성 기준은 없다 |
| 장비 목록 | header `targets`의 5 alias. 시작 뒤 바꿀 수 없다 | ADR-100 |

위 일곱 값(제때·신선도·이탈·조회 시계·연속 비정상·구간 비정상 수·24시간 비정상 비율)과 근거 문구는 samples header의 `progressPolicy`에 시작 전에 기록된다. 도구에는 이 값을 바꾸는 옵션이 없고, `summarize`·`verify-progress`·importer는 header 값이 고정값과 하나라도 다르면 거부한다(exit 2).

### 2.1 관측 프로그램의 고정

어떤 프로그램으로 쟀는지 나중에 확인할 수 있도록 아래 빈칸을 **후보가 확정된 뒤, 창을 시작하기 전에** 채운다. 값은 확정된 제품 커밋의 원본에서 계산하며 PC5의 파일에서 계산하지 않는다. 채운 뒤 제품 커밋이 바뀌면 모두 다시 채운다. 이 표는 통과 기준을 바꾸지 않는다.

| 항목 | 값 |
|---|---|
| 제품 커밋(40자리) | `<확정 뒤 채움>` |
| `tools/external_monotonic_observer.py`의 SHA-256 | `<확정 뒤 채움>` |
| `tools/pc5_observer_task.py`의 SHA-256 (관측 명령의 인자를 만드는 파일) | `<확정 뒤 채움>` |
| `deploy/release/pc5-observer.ps1`의 SHA-256 | `<확정 뒤 채움>` |
| Python 판 (64비트 CPython 3.14의 정확한 판) | `<확정 뒤 채움. 예 3.14.N>` |
| 자기 관측 별칭 (승인받은 경우만. 없으면 `없음`) | `<확정 뒤 채움>` |
| 관측 명령의 인자 | `<확정 뒤 채움>` |
| 위 값을 담은 등록 값 파일의 SHA-256 | `<확정 뒤 채움>` |

인자에서 창마다 달라지는 자리는 `{commit}`, `{window}`, `{root}`로 적는다. 차례로 제품 커밋, 그 창의 결과 폴더, 예약 작업의 폴더다. 실제 주소와 계정은 적지 않는다.

시작은 등록 값 파일을 대조하는 시작 도구로만 한다. 시작 도구는 제품 밖의 현장 도구이며 마지막에 제품의 `pc5-observer.ps1 Start`를 부른다. 다음 중 하나라도 다르거나 빈칸이 있으면 창을 만들기 전에 거절한다.

- 등록 값 파일의 SHA-256
- 배포 사본의 세 파일과, 예약 작업이 실제로 실행하는 두 파일의 SHA-256
- 예약 작업에 등록된 Python의 판. 3.14가 아니면 등록 값과 관계없이 거절한다
- 예약 작업에 적힌 인자. 제품이 정한 `-I -B`와 실행 스크립트의 절대 경로여야 한다
- 그 스크립트가 관측기에 넘기는 인자

제품의 시작 명령만 직접 부르면 이 대조를 하지 않으므로, 그렇게 연 창은 이 등록의 근거로 쓰지 않는다. 시작 도구는 등록 값 파일을 창 폴더에 `pin.json`으로 남긴다. 창이 끝나면 같은 도구로 다시 대조해 시작할 때와 같은지 확인하고 결과를 함께 보관한다.

이 대조는 **시작할 때와 끝난 뒤의 두 시점이 같은지만** 확인한다. 도중에 바꿨다가 되돌린 것은 찾지 못한다. `targets.json`과 `reader.json`의 내용, 곧 대상과 조회 설정이 맞는지도 확인하지 않는다. 그것은 §5의 S1·S2·S6에서 따로 확인한다.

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
| S2 | 다섯 target이 live: 제품 heartbeat가 §2 기준(15초 이하, 미래 아님)으로 fresh하고 readiness 200 | **미확인. 운영 입력 대기** |
| S3 | 독립 외부 관측 호스트와 장애 영역이 확인되거나, 자기 관측이면 별도 소유자 승인과 한계 기록이 있음 | **미확인. 운영 입력 대기** |
| S4 | 생산자 commit이 독립 검토를 통과함 | **독립 검토 대기. 검토 전 관측 시작 금지** |
| S5 | 검토된 그 commit의 파일로 실행. §2.1의 빈칸이 모두 채워지고 시작 도구의 대조가 `SAME`으로 끝남 | **빈칸 있음. 후보 확정 뒤 채움** |
| S6 | 인증된 하트비트만 `authenticated=true`로 돌려주는 읽기 전용 무인 조회기가 독립 검토를 받아 연결됨. 5 alias와 S1 `nodeId`의 대응은 조회기의 private 설정에 둔다 | **구현됨(`api-service-account`), 독립 검토·실제 적용 전.** 관측 client 생성, API 설정, private 파일, 짧은 dry run이 끝나기 전에는 시작하지 않는다 |
| S7 | targets 파일의 `service`가 DNS 이름이고, 사설 CA면 `caFile`이 확인됨 | **미확인. 운영 입력 대기** |

조건 하나라도 거짓이면 시작하지 않는다. 시작 직전 S1·S2를 다시 확인하고 그 시각을 KST로 남긴다. 이 문서와 합성 시험 통과는 운영 수용이 아니다.

## 6. 창 운영 규칙

- 실제 시작 시각 = samples 파일 header의 `startedAt`(UTC)을 KST로 환산한 값. **가장 이른 완료 = 실제 시작 + 24시간.**
- 창이 중간에 끊기거나 계획 길이보다 일찍 끝나면 그 창은 수용 근거가 아니다. **다른 날·다른 inventory·다른 SHA의 창과 이어 붙이지 않는다.** 새 창을 처음부터 다시 연다.
- inventory revision이 창 도중 바뀌면 그 창은 그 revision에 결속되지 않으므로 버린다.
- 창 동안 같은 Node에 중복 관측 probe를 추가하지 않는다. 기존 CP heartbeat/observe loop는 그대로 둔다.

## 7. 산출물, 10분 진행 기록과 검증

- `<label>.samples.jsonl`(header, 표본, end)과, **게시 가능한 창일 때만** `<label>.summary.json`(공개 요약과 receipt)을 쓴다. 게시 불가 창은 receipt 없는 `<label>.diagnostic.json`만 쓴다. 모두 alias만 쓴다.
- 게시 가능 = end 기록이 있고 계획 길이를 채움 + header 값이 §2와 정확히 같음 + monotonic 창 ≥ 86400초 + UTC 창 ≥ 86400초다. 아니면 `notPublishableReasons`에 이유를 남긴다.
- `run --progress-log <S01-progress.jsonl>`은 필수다. 최종 summary와 섞지 않고 별도 JSONL에 `external-monotonic-progress:4` 10분 기록을 남긴다. monotonic 경계 이후 첫 표본을 기록한 직후 한 줄을 쓴다. samples header는 `external-monotonic-observer:4`다. 각 기록에는 다음이 있다.
  - 그때까지의 **정확한 samples byte 수·SHA-256·표본 수·표본 monotonic offset·표본 UTC**, 예정 `intervalEndMonoOffsetNs`, 기록을 쓴 시점의 `writtenMonoOffsetNs`와 그 시점 UTC `writtenUtc`, `timing`.
  - 표본 offset과 쓴 시점이 모두 경계 뒤 60초 이내면 `on-time`, 아니면 `late`.
  - 자기 관측 표시(`selfObserved`, `selfObservedTargetAlias`, `independentExternalObservation`)와 `limitations`. PC5가 자신을 관측하면 `self-observed-not-independent`, 조회기가 없으면 `heartbeat-reader-unconfigured`가 들어간다.
  - `interval`: 구간 표본 수, `TELEMETRY_GAP` 수와 가장 긴 표본 간격, DNS 결과(`ok`, `error`, `addressCount`, 주소는 쓰지 않음), TLS 결과(`ok`, `error`), 5대 각각의 최신 인증 하트비트 시각·경과(ms)·구간 최대 경과·판정(`FRESH`/`STALE`/`FUTURE`/`UNVERIFIED`)·`departed`, 비정상 표본 수(`abnormalSamples`)와 종류별 수(TCP 실패·미확인·오래됨·미래)·역행 수, 비정상 연속 구간 목록(`abnormalRuns`: 시작·끝 UTC, ms, 진행 중 여부, 60초 이상 여부, 섞인 종류)과 최장 ms, 그리고 구간 판정(`HEALTHY`/`UNHEALTHY`/`UNVERIFIED`)과 이유.
- 구간 판정: DNS·TLS 실패, 기록 시점의 `STALE`·`FUTURE`, `departed`, 하트비트 역행(구간 경계를 넘는 역행 포함), 60초 이상의 비정상 연속(`abnormal-run-over-limit`), 3개를 넘는 비정상 표본(`abnormal-samples-over-limit`)이 하나라도 있으면 `UNHEALTHY`다. 연속이나 개수 초과가 미확인 읽기로만 이루어졌으면 `unverified-run-over-limit`·`unverified-samples-over-limit`이고 구간은 `UNVERIFIED`다. 기록 시점의 읽기가 인증되지 않았거나 빠졌거나 조회 시계가 벗어나도 `UNVERIFIED`다. 한도 안의 짧은 실패도 숨기지 않고 구간·장비별로 기록한다. 등록 시 기본 시각처럼 인증 근거가 없는 값은 하트비트로 쓰지 않고 시각도 남기지 않는다. 5대 모두가 기록 시점에 `FRESH`이고 구간 전체가 한도 안일 때만 `HEALTHY`다.
- 관측 실패는 숨기지 않고 표본에 오류 class로 남긴 뒤 관측을 계속한다. 조회기 예외·timeout·이전 조회 미완료(`reader_busy`), DNS·TLS 오류, probe 예외, 10분 기록 쓰기 실패가 해당한다. 기록 쓰기 실패는 stderr에 알리고, 그 구간은 검증에서 누락으로 나온다.
- 실행 중인 원본의 현재 진행 기록은 `python tools/external_monotonic_observer.py progress --samples <samples.jsonl>`로 계산한다. 이 수동 기록은 `timing=ad-hoc`이므로 예정 구간을 닫는 증거로 사용할 수 없다. S01 운영자는 예정 기록을 창 밖의 보존 영역에 그 시점 기록으로 남긴다.
- `python tools/external_monotonic_observer.py verify-progress --samples <samples.jsonl> --progress-log <S01-progress.jsonl>`은 samples를 한 번 읽어 모든 기록을 다시 계산한다.
  - byte prefix SHA-256·표본 수·offset·표본 UTC를 대조하고, 기록이 경계 뒤 첫 표본에서 쓰였는지 확인한다. 60초 규칙으로 `timing`을 다시 정하고, `interval` 전체를 원본 표본에서 다시 계산해 한 글자라도 다르면 거부한다(exit 2). 중복·순서 위반·변조도 exit 2다.
  - 쓴 시점은 주변 표본에 묶는다. `writtenMonoOffsetNs`는 자기 표본과 다음 표본(또는 end 기록) 사이여야 하고 앞 기록보다 커야 한다. `writtenUtc`는 그 offset을 자기 표본이나 다음 표본의 `wallMinusMonoNs`로 바꾼 UTC와 1초 안에서 맞아야 한다. 어긋나면 거부한다(exit 2). 그래서 `writtenMonoOffsetNs`만 고쳐 늦은 기록을 제때로 바꿀 수 없다.
  - 관측자는 기록을 쓴 직후 다음 표본을 찍는다. `on-time` 기록인데 다음 표본이 기록 표본보다 `maxGapSeconds`(60초)보다 늦게 오면 그 기록이 제때 쓰였다는 것을 표본으로 보일 수 없으므로 `unprovenOnTimeIntervals`에 넣고 제때 기록으로 세지 않는다. 쓰기가 실제로 느렸던 경우와 offset·UTC를 함께 고친 경우가 여기에 걸린다.
  - 시작부터 마지막 offset까지 끝난 구간마다 제때 기록 하나가 있어야 한다. `late`, `ad-hoc`, `unprovenOnTime`은 빈 구간을 메우지 못한다.
  - 결과에는 장비별 24시간 합계(`serviceHealth.devices`: 표본 수, 비정상 표본 수와 ppm, 종류별 수, 연속 수, 60초 이상 연속 수, 최장 ms, 마지막 경계 뒤 60초 이상 연속 수), 구간·장비별 비정상 표본 수(`serviceHealth.intervalAbnormalSamples`), 창 단위 이유(`serviceHealth.windowReasons`: `abnormal-window-over-limit`, `abnormal-tail-run-over-limit` 등), 기록별 줄 해시(`recordSha256`)가 들어간다. 창 단위 이유가 있으면 서비스 상태는 `HEALTHY`가 아니다.
  - 결과는 **기록 온전성**(`status`)과 **서비스 상태**(`serviceHealth.status`)를 따로 낸다. 온전성은 `OK`, `INCOMPLETE`(구간 누락), `ENDED_EARLY`, `STALLED`(end 기록 없이 마지막 표본이 `maxGapSeconds`보다 오래됨), `IN_PROGRESS`(실행 중, 지금까지만 확인)다. `verified=true`는 `OK`일 때뿐이다. 서비스 상태는 `HEALTHY`, `UNHEALTHY`, `UNVERIFIED`, `PARTIAL`, `NOT_ASSESSED`다.
  - 누락 구간의 UTC는 시작 시각에 monotonic 경과를 더한 추정치다. 벽시계가 바뀐 창에서는 실제 벽시계와 다를 수 있고, 차이는 samples의 `wallMinusMonoNs`에 남는다.
- **신뢰 한계:** S01이 창 당시 외부 보존 영역에 남긴 진행 로그와 최종 원본을 대조하면 초기 표본의 사후 변경을 탐지할 수 있다. 그러나 로그와 원본을 모두 같은 보안 영역에서 사후 조작하는 경우까지 막는 서명 시스템은 아니다. 관측 호스트(PC5 자기 관측 포함)에서 표본·offset·UTC·기록을 모두 함께 고치면 이 도구는 탐지하지 못한다. 진행 로그 자체의 독립 보존과 시점 증거는 S01 운영 책임이다.
- **S01 카드 해시 대조 절차:** 이 마지막 한계는 아래 절차로만 줄인다.
  1. 창 동안 10분 기록이 한 줄 쓰일 때마다 S01 운영자는 그 줄의 SHA-256(줄 끝 개행 제외 UTF-8 bytes)과 구간 번호를 경계 뒤 60초 안에 S01 카드에 남긴다. 카드의 게시 시각이 그 기록의 시점 증거다. 관측 호스트 밖에서 계산하고 남긴다.
  2. 창이 끝나면 `verify-progress`를 실행하고 결과의 `recordSha256` 목록(구간 번호와 줄 해시)을 S01 카드의 목록과 하나씩 대조한다.
  3. 구간이 빠졌거나, 해시가 하나라도 다르거나, 카드 게시 시각이 그 구간 경계보다 60초 넘게 늦으면 그 창은 수용 근거가 아니다. 대조 결과(일치 수, 불일치 구간)를 수용 기록에 남긴다.
- `summarize --samples <samples.jsonl> --progress-log <S01-progress.jsonl>`은 header와 모든 표본의 type을 다시 검증하고 하나라도 어긋나면 거부한다(exit 2). 잘린 마지막 줄은 미완료(exit 3)다. samples 전체의 SHA-256이 요약의 `samplesSha256`이다. 종료 코드는 10분 기록 검증까지 거친 최종 판정이다.
- receipt는 `{kind: external-monotonic-v1, inventoryRevision, coveragePpm, redacted: true, selfObserved, selfObservedTargetAlias, independentExternalObservation, samplesSha256, observerHostAlias}` 모양이다.
- physical importer는 `--observer-samples <원본 samples.jsonl>`과 `--observer-progress-log <S01-progress.jsonl>`을 요구하고 원본에서 summary와 모든 10분 기록을 다시 계산한다. 기록 온전성이 `OK`가 아니거나 서비스 상태가 `HEALTHY`가 아니면 다른 criterion이 모두 통과해도 거부한다(`MEASURED_PASS` 불가). target registry에 이 기록용 criterion이 없으므로 이 경우를 `MEASURED_FAIL`로 쓰지 않는다. 다른 criterion이 이미 실패한 창은 그대로 `MEASURED_FAIL`이다. 두 상태는 envelope의 `externalObserverProgress`에 따로 남고, 같은 곳에 장비별 24시간 합계(`deviceTotals`), 구간·장비별 비정상 표본 수(`intervalAbnormalSamples`), 실패 구간과 이유, `unprovenOnTimeIntervals`, `windowReasons`, `recordSha256`도 남는다.
- importer는 report의 14개 계획 고장 case가 이 관측 창과 같은 시작·종료 시각에 묶여 있으므로, 다른 criterion이 모두 통과하고 관측 창이 `HEALTHY`여도 `MEASURED_PASS`를 내지 않고 거부한다(§1: 이 창에는 계획된 고장을 넣지 않는다). criterion이 실패한 report는 `MEASURED_FAIL`로 가져온다. 별도 창으로 나누기로 정했지만, importer가 그 창의 지정과 외부 관측 원본을 확인하기 전에는 이 거부를 풀지 않는다. receipt의 모든 필드와 `samplesSha256`, 자기 관측 표시, 5+4+1 target topology, report 시작·종료 시각, inventory revision, coverage가 원본과 다르거나 원본이 없거나 게시 불가 창이면 거부한다.
- importer는 `selfObserved=false`, `selfObservedTargetAlias=null`, `independentExternalObservation=true`인 원본과 receipt만 독립 외부 관측으로 수용한다. 손으로 독립 외부 값으로 바꾼 receipt도 원본이 자기 관측이면 거부한다.
- 저 coverage는 importer 입력 형식 오류가 아니라 기존 criterion대로 `MEASURED_FAIL`이다. reference-only dry-run은 physical samples 없이 `NOT_OBSERVED`를 유지한다.
- 관측·요약 exit: 0 게시 가능+coverage 기준 충족+모든 10분 기록 제때+모든 구간 `HEALTHY`+창 단위 이유 없음(장비별 비정상 1% 이하, 마지막 경계 뒤 60초 이상 연속 없음), 1 게시 가능이지만 coverage나 서비스 상태 미달, 2 입력 거부, 3 미완료·조기 종료·중단(Ctrl-C 포함)·10분 기록 누락, 4 완료했지만 게시 불가다. `verify-progress`는 0 완료 창의 모든 구간 제때+`HEALTHY`, 1 기록은 온전하지만 서비스 상태가 `HEALTHY`가 아님, 2 잘못된 입력, 3 구간 누락·조기 종료·`STALLED`, 5 실행 중(지금까지만 확인)이다. 중단된 관측은 어느 명령에서도 0이 아니다. 자기 관측의 exit 0은 자기 관측 창의 기준 충족만 뜻하며 독립 외부 관측이나 AC-11 수용이 아니다.

## 8. 하지 않는 것

- 기준을 낮추거나 gap을 메우지 않는다. 짧은 창을 24시간으로 부르지 않는다.
- 고장을 주입하지 않는다. 노드 서비스·인증서·DB를 바꾸지 않는다.
- 옵션 없이 자기 target을 허용하거나 자기 관측 receipt를 독립 외부 관측이라고 부르지 않는다.
- 실제 관측·운영 수용이 없는 상태에서 합성 예시나 fake-clock 시험을 실측 evidence로 제시하지 않는다.
