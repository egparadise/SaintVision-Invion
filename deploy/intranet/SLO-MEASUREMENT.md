# 릴리스 SLO 측정 자료: 기록 위치, 수집기 입력 형식, 되돌리기

계획 기준은 취소 P95 10초 이하, 증거 기록 99.99% 이상, 모든 Run의 추적 완전성 99% 이상입니다.
판정은 5대 부하 시험에서 합니다. 운영에서 잰 값은 실제 측정 기간과 표본 수를 함께 적습니다.
이 문서는 `tools/collect_release_slo_denominators.py`가 읽을 자료를 어디서 어떻게 얻는지 정합니다. 새 테이블과 상시 수집 서비스는 없습니다.

## 1. 기록되는 것

### 게이트웨이 (`access-log/gateway-access.jsonl`, `/v1/` 요청 한 건에 한 줄)

| 필드 | 뜻 |
| --- | --- |
| `schema` | `portal-gateway-access:1` |
| `endedAtEpoch`, `requestSeconds` | 끝난 시각과 걸린 시간(ms 단위 문자열). **도착 시각 = 두 값의 차** |
| `requestId` | nginx가 만든 32자리 값. 유일한 요청 식별자 |
| `traceId`, `traceOrigin` | 제어 평면에 넘긴 추적 번호와 그 출처(`client` 또는 `gateway`) |
| `upstreamTraceId` | 제어 평면이 응답한 추적 번호. `traceId`와 다르면 전달이 끊긴 것 |
| `method`, `path` | 경로는 경로 단어와 제품 ID만 남김. 그 밖의 조각이 있으면 전체가 `redacted` |
| `status`, `upstreamStatus`, `upstreamSeconds`, `completion` | 결과. `completion`이 비어 있으면 중간에 끊긴 요청 |

토큰, 쿠키, 쿼리, 본문, 헤더, 클라이언트 주소, tenant는 남기지 않습니다. tenant는 3절처럼 DB에서 정합니다.

### DB (Alembic `0072_slo_reader`, 읽기 전용 뷰)

| 뷰 | 내용 |
| --- | --- |
| `inv.slo_runs` | Run별 상태, 생성 시각, `trace_id`, 증거 수와 첫 저장 시각 |
| `inv.slo_run_events` | Run 이벤트의 순서, 종류, 시각, 그 이벤트를 만든 요청의 `trace_id` (내용은 없음) |
| `inv.slo_executions` | 실행별 승인, 정지, 노드 시계, 결과 완료, 증거 저장 |
| `inv.slo_cancellations` | 취소별 접수 기록, 정지 수신 수, 마지막 정지, 자원 회수 |

`trace_id`가 NULL이면 백그라운드 작업이거나 이전 버전이 쓴 행입니다. 0이나 다른 값으로 바꾸지 마세요.
`node_clock_skew_seconds`가 NULL이면 시계를 잰 적이 없는 것이며 오차 0이 아닙니다.

## 2. 읽기 계정

뷰는 `session_user`에 묶여 있어 계정 하나가 tenant 하나만 읽습니다. `inv.tenant_id`를 다른 값으로 바꾸거나 `SET ROLE`을 해도 다른 tenant 행은 나오지 않습니다.
계정은 배포 코드가 만들지 않으며 운영자가 만듭니다. 비밀번호는 명령줄이나 저장소에 남기지 않습니다.

```sql
-- 이름은 inv_slo_ 뒤에 하이픈을 뺀 tenant UUID 32자리여야 합니다. 다른 이름은 0행입니다.
CREATE ROLE inv_slo_<tenant_hex> LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE CONNECTION LIMIT 2;
GRANT inv_slo_reader TO inv_slo_<tenant_hex>;
ALTER ROLE inv_slo_<tenant_hex> SET default_transaction_read_only = on;
ALTER ROLE inv_slo_<tenant_hex> SET statement_timeout = '30s';
```

제품이 쓰는 `inv_kernel`, `inv_app` 계정에는 이 역할을 주지 마세요. 내보낼 때는 한 트랜잭션에서 읽습니다.

```sql
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT set_config('inv.tenant_id', '<tenant UUID>', true);
SELECT clock_timestamp();                       -- ledger의 ingestedAt
SELECT * FROM inv.slo_cancellations WHERE cancel_recorded_at >= :start AND cancel_recorded_at < :end;
COMMIT;
```

## 3. 수집기 입력 (`release-slo-observations:2`)

수집기 `f5fc919e` 기준입니다. 모든 레코드에 `commit`, `tenantId`, `route`, `window`, `dataClass`, `deviceId`가 들어갑니다(`occurrence`는 `dataClass`, `deviceId`만). `deviceId`는 `slo_executions.node_id`입니다. 시각은 시간대가 붙은 ISO-8601입니다.
읽지 못한 장부는 빼야 `UNMEASURED`가 됩니다. 빈 `records`를 넣으면 전부 누락된 것으로 판정됩니다.

**tenant 정하기.** 게이트웨이 줄의 경로에 있는 `run_…`을 tenant별 읽기 계정의 `inv.slo_runs`에서 찾고, 나온 행의 `tenant_id`를 씁니다. 클라이언트가 보낸 값은 쓰지 않습니다. 찾지 못한 요청은 버리지 말고 "tenant 미확인"으로 건수를 따로 적습니다.

**취소 연결.** `POST …/runs/{run}/cancel` 줄을 같은 `run_id`의 `slo_cancellations`와 잇고 `traceId = trace_id`인지 확인합니다. 같은 키로 다시 보낸 취소는 200이어도 새 이벤트가 없으므로 새 취소로 세지 않습니다. 5xx와 끊긴 요청은 분모에 남깁니다.

| 장부 | 수집기 필드 | 출처 |
| --- | --- | --- |
| `occurrence` | `kind`, `target` | 게이트웨이 로그 (취소의 `requestId`, `acceptedAt` = 도착 시각) |
| `device` | `status`=`observed`, `observedAt` | 장비별 관측. 이 DB에서 얻으려면 `slo_executions.node_id`와 `node_heartbeat_at`. NULL이면 관측하지 못한 장비 |
| `cancellation` | `requestId` | 게이트웨이 `requestId` |
| | `actualStopAt` | `last_node_finished_at`을 4절처럼 DB 시계로 바꾼 값. 실행 전에 취소되면(`execution_count = 0`) `aborted_before_execution_at` |
| | `resourcesReleasedAt` | `resources_released_at` |
| | `clockSources` | `gateway`, `node:<node_id>`, `database` 중 쓴 것 |
| | `clockMaxErrorSeconds`, `clockObservedAt` | 4절 |
| | `status` | 정지나 회수가 NULL이면 `completed`로 쓰지 말고 필드를 비워 누락으로 셈 |
| `evidence` | `eventId` | `slo_executions.command_id` 중 `stop_recorded_at`이 있는 것 전부. 결과가 실패여도 뺄 수 없음 |
| | `evidenceId`, `storedAt` | `evidence_id`, `evidence_stored_at` (NULL이면 누락) |
| `trace` | `traceId` | `slo_runs.trace_id` |
| | `segment`, `spanId`, `startedAt`, `endedAt` | 아래 표 |

| 추적 구간 | 시작~끝 | `spanId`에 넣을 기록 식별자 |
| --- | --- | --- |
| `gateway` | 도착~끝 | `requestId` |
| `run` | `created_at` (한 시점) | `run_id` |
| `execution` | `claimed_at`~`stop_recorded_at` | `command_id` |
| `evidence` | `evidence_stored_at` (한 시점) | `evidence_id` |

실제 W3C span은 저장하지 않습니다. 위 값은 기록 식별자이지 span 번호가 아니므로 보고서에도 그렇게 적습니다.
`slo_runs.trace_id`가 NULL인 Run은 `traceId`가 없어 수집기의 `targets.traces`에 넣을 수 없습니다. 분모에서 빼면 완전성이 부풀려지므로 건수를 따로 세어 누락으로 더해야 합니다.

**수집기 담당자가 정할 점**

1. 등록 문서는 시험 전에 `acceptedAt`까지 적은 대상 목록을 요구하지만, 게이트웨이 도착 시각은 요청 뒤에야 나옵니다. 실제 자료를 쓰려면 "대상 규칙을 먼저 등록하고 목록은 게이트웨이 로그에서 만든다"는 방식이 필요합니다.
2. 수집기는 장부마다 다른 `sourceId`, `collectorId`, `sourceFile`을 요구합니다. 취소, 증거, 추적 장부는 모두 같은 DB에서 나오므로 파일을 나눠도 서로 독립은 아닙니다. 독립된 것은 게이트웨이 로그와 DB 둘입니다.
3. 클라이언트가 같은 추적 번호를 여러 요청에 쓸 수 있습니다. 수집기는 중복 `traceId`를 거절하므로 이때는 Run 단위로 나눌 규칙이 필요합니다.
4. 배치 전에 취소된 Run에는 노드가 없지만 수집기는 `deviceId`를 요구합니다. 이런 취소를 빼면 분모가 줄어들므로 넣는 방법을 정해야 합니다.

## 4. 시계

세 시계(게이트웨이 G, 노드 N, DB D)를 DB 기준으로 맞춥니다.

- 노드: `N − D`는 `[skew, skew + (heartbeat_at − probe_started_at)]` 안에 있습니다. DB 기준 정지 시각은 `node_finished_at − skew − 왕복시간`부터 `node_finished_at − skew`까지입니다. 관측 뒤 흐른 시간만큼의 표류는 별도로 더합니다.
- 게이트웨이: 취소 이벤트의 `cancel_recorded_at`은 그 요청의 도착과 끝 사이에 있습니다. 따라서 `G − D`는 `[도착 − cancel_recorded_at, 끝 − cancel_recorded_at]` 안에 있고, 여러 요청의 구간을 겹치면 좁아집니다. 겹치는 부분이 없으면 측정 중 시계가 바뀐 것이므로 그 구간은 판정하지 않습니다.
- `clockMaxErrorSeconds`는 쓴 구간 폭의 절반을 더하고 게이트웨이 표시 단위 0.001초를 더한 값입니다. `clockObservedAt`은 자료를 내보낸 시각입니다.
- `node_heartbeat_at`이 NULL이면 오차를 알 수 없으므로 `clockMaxErrorSeconds`를 채우지 않습니다.

## 5. 로그 보관과 회전

로그는 컨테이너 밖 `${PORTAL_STATE_DIR}/access-log`(0700)에 있어 컨테이너를 바꿔도 남습니다.

```bash
bash deploy/intranet/portal/portal-rotate-access-log.sh
```

파일 이름을 바꾸고 nginx에 다시 열라고 알린 뒤, 더 늘지 않으면 SHA-256을 붙여 읽기 전용으로 둡니다. 신호가 실패하면 원래 이름으로 돌립니다. 보관본은 스스로 지우지 않으므로 **디스크 사용량을 운영자가 확인**해야 합니다. 한 줄은 약 0.5KB입니다.
디스크가 가득 차면 요청은 정상 처리되지만 줄이 빠지거나 중간에서 잘립니다. nginx 오류 로그에 `write() … was incomplete` 또는 `No space left on device`가 남습니다. JSON으로 읽히지 않는 줄이 있거나 이 오류가 난 시간대는 분모가 불완전하므로 판정에 쓰지 않습니다.

## 6. 되돌리기

아래 순서로 필요한 만큼만 되돌립니다. 1과 2는 서로 상관없이 할 수 있습니다.

1. **게이트웨이 로그 끄기**: `PORTAL_ACCESS_LOG=off`로 `portal-up.sh`를 다시 실행합니다. 이미 모은 파일은 남습니다.
2. **앱만 이전 버전으로**: DB는 그대로 둡니다. 이전 앱이 쓴 행의 `trace_id`는 NULL이고 요청은 정상 동작합니다. 새 앱도 이전 스키마(0067)에서 동작합니다.
3. **읽기 권한만 회수**: `REVOKE inv_slo_reader FROM inv_slo_<tenant_hex>;` 뒤 계정을 지웁니다.
4. **DB 되돌리기**: `alembic downgrade 0067_audit_reader_revoke`. 뷰, 정책, 권한, 트리거가 없어집니다. 새 열은 비어 있을 때만 지우고, 값이 있거나 소유자가 행을 볼 수 없으면 남깁니다. 남은 열은 이전 버전이 무시하며 다시 올리면 그대로 이어 씁니다. `inv_slo_reader` 역할은 서버 전체에 걸친 것이라 권한 없이 남습니다.

DB를 올리거나 되돌릴 때 `inv.runs`, `inv.outbox`, `inv.node_stop_receipts`에 짧은 배타 잠금이 걸리고 기존 행을 한 번 검사합니다. 요청이 적은 시간에 하세요.

## 7. 증명하지 못하는 것

- 게이트웨이를 거치지 않고 제어 평면을 직접 부른 요청은 게이트웨이 분모에 없습니다. `slo_cancellations`에는 있고 로그에는 없는 취소로 드러납니다.
- 노드 밖에서 거절되거나 DB 트랜잭션이 취소된 작업은 증거 의무가 있었는지 남지 않습니다.
- 구간별 span과 부모 관계는 없습니다. Run 단위 연결만 확인합니다.
- `public.evidence_envelopes`는 이 뷰에 없습니다. 업무용 증거까지 판정하려면 별도 읽기 권한이 필요합니다.
- 기존 표준 출력 로그(`privacy`)는 바꾸지 않았습니다. 쿼리는 없지만 경로는 그대로 남습니다.
