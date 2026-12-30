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
| `inv.slo_runs` | Run별 상태, 생성 시각, `trace_id`, 증거 수, 첫 증거의 번호와 저장 시각, 샤드 부모 여부 |
| `inv.slo_run_events` | Run 이벤트의 순서, 종류, 시각, 그 이벤트를 만든 요청의 `trace_id` (내용은 없음) |
| `inv.slo_executions` | 승인된 실행 전부(정지 기록이나 증거가 없어도 나옴): Run 상태, 정지, 노드 시계, 결과 완료, 증거 저장 |
| `inv.slo_cancellations` | 취소별 단계, 정지 수신 수, 확인된 정지와 회수 시각, 시계 오차 |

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

## 3. 측정 규칙과 수집기 입력

**역할.** 제품(뷰와 로그)은 사실만 내보냅니다. 상태 이름을 붙이고 빈 행을 미확인으로 바꾸는 일은 연결부가 합니다. 수집기 장부의 형식은 수집기 문서를 따릅니다.
**빈 값.** 뷰의 NULL은 언제나 "모른다"입니다. 0도 "해당 없음"도 아닙니다. NULL이 있는 행도 분모에 남깁니다.
읽지 못한 장부는 장부째 빼야 `UNMEASURED`가 됩니다. 빈 `records`를 넣으면 전부 누락으로 판정됩니다.

### 3.1 취소가 끝난 시각 (`slo_cancellations`가 계산하고 시험으로 고정)

취소의 범위는 그 Run 하나입니다. 샤드 부모 Run이면 **모든 구성원 Run**까지입니다. 부모는 실행이나 자원을 직접 갖지 않아 부모만 보면 아무 일도 없던 것처럼 보입니다.

| `cancel_stage` | 뜻 | `stop_confirmed_at` | `release_confirmed_at` |
| --- | --- | --- | --- |
| `executing` | 승인된 실행이 있음 | 모든 노드의 모든 실행 중 마지막 정지. 각각 **그 노드의 시계**로 DB 시각으로 바꾼 뒤 비교. 하나라도 정지 시각이나 시계를 모르면 NULL | 범위 안의 자원이 모두 회수된 시각. 하나라도 남았으면 NULL |
| `reserved` | 자원만 잡았고, 실행이 승인된 적 없다는 회수 기록이 있음 | 취소 기록 시각(회수 기록이 더 늦으면 그 시각) | 위와 같음 |
| `unreserved` | 예약 전. 실행, 자원, 시도 횟수가 모두 0 | 취소 기록 시각 | 취소 기록 시각 |
| `unknown` | 위 어디에도 들지 않음 (구성원이 보이지 않는 샤드 부모, 회수 기록 없는 예약 등) | NULL | NULL |

- `stop_confirmed_at`과 `release_confirmed_at`은 취소 기록보다 앞서지 않습니다. 취소 전에 이미 끝난 작업은 취소 기록 시각으로 올립니다. 시간이 길어질 수는 있어도 짧아지지는 않습니다.
- 정지 시각이 그 정지를 알린 기록보다 늦으면 시계 관측이 틀린 것이므로 모르는 것으로 봅니다.
- `unreserved`는 거의 0초라서 많이 섞이면 P95가 좋아 보입니다. **빼지 말고**, 단계별 건수와 `executing`만의 P95를 함께 보고합니다.

### 3.2 필드와 빈 값

| 뷰의 필드 | NULL의 뜻 | 연결부가 할 일 |
| --- | --- | --- |
| `slo_cancellations.stop_confirmed_at` | 정지를 확인하지 못함 | `timeout`. 분모 유지 |
| `slo_cancellations.release_confirmed_at` | 회수를 확인하지 못함 | `timeout`. 분모 유지 |
| `slo_cancellations.stop_clock_error_seconds` | 정지 시각의 오차를 모름 (`stop_confirmed_at`도 NULL) | `timeout`. 분모 유지 |
| `slo_cancellations.last_stop_node_id` | 실행이 없었거나 마지막 정지 노드를 모름 | 장비를 지어내지 않음. 3.4의 규칙 |
| `last_node_finished_at`, `last_stop_at_database`, `resources_released_at`, `aborted_before_execution_at` | 진단용 원래 값이 없음 | 판정에 쓰지 않음 |
| `slo_cancellations`에 행이 없음 | 취소가 DB에 기록되지 않음 (5xx, 끊긴 요청) | `failed`. 분모 유지 |
| `slo_executions.stop_recorded_at` | 정지 기록을 받지 못함 | 증거 분모에 그대로 둠 |
| `slo_executions.evidence_id`, `evidence_stored_at` | 증거를 찾지 못함. `run_state`가 `failed`인데 NULL이면 유실이거나 0073 이전 실패 | `run_state`가 `failed`나 `cancelled`면 `failed`, 그 밖은 `timeout`. 분모 유지 |
| `slo_executions.evidence_decision` | 결정 증거가 아님 | 값이 있으면 실행 성공이나 실패로 세지 않음 (3.4) |
| `slo_executions.node_clock_skew_seconds`, `node_heartbeat_at`, `node_probe_started_at` | 시계를 잰 적 없음 | 오차 0으로 쓰지 않음 |
| `slo_runs.trace_id` | 이전 버전이 썼거나 요청 없이 생긴 Run | 추적 대상으로 넣고 모든 구간을 `failed` |
| `slo_runs.first_evidence_id`, `first_evidence_at` | 저장된 증거 없음 | `evidence` 구간을 `timeout` |

### 3.3 상태 붙이기

수집기는 빈 `status`를 입력 오류로 거절합니다. 항상 아래 값 중 하나를 넣습니다. `failed`와 `timeout`은 둘 다 달성으로 세지 않습니다.

| 장부 | 달성 | `failed` | `timeout` |
| --- | --- | --- | --- |
| `cancellation` | `completed`: 두 확인 시각과 오차가 모두 있음 | 응답이 5xx이거나 끊김, 또는 DB 기록이 없음 | 기록은 있으나 확인 시각이 NULL |
| `evidence` | `stored`: `evidence_id`와 `evidence_stored_at`이 모두 있음 | Run이 `failed` 또는 `cancelled`이고 증거 없음 | 그 밖에 증거 없음 |
| `trace` | `complete`: 그 구간의 시작과 끝이 있고 추적 번호가 같음 | 추적 번호가 없거나, 다르거나, 다른 Run과 겹침 | 구간 기록이 없음 |

응답이 끊겼거나 5xx여도 DB 기록과 두 확인 시각이 있으면 취소는 실제로 끝난 것입니다. 이때도 사용자는 답을 받지 못했으므로 `failed`로 둡니다.
같은 키로 다시 보낸 취소는 200이어도 새 이벤트가 없습니다. 새 취소로 세지 않고 재전송 건수로 적습니다.

### 3.4 분모와 연결

- **취소**: 게이트웨이의 `POST …/runs/{run}/cancel` 줄 전부에서 재전송, 4xx로 거절된 요청을 뺀 것. 뺀 건수는 종류별로 적습니다. 같은 `run_id`의 `slo_cancellations`와 잇고 `traceId = trace_id`인지 확인합니다. 샤드 부모를 취소하면 구성원 Run에도 이벤트가 생기지만 요청은 하나이므로 경로에 있는 Run의 행만 씁니다.
- **증거**: **증거 창**(아래)에 `claimed_at`이 든 `slo_executions.command_id` **전부**. 여기에 `is_shard_parent`인 Run마다 합산 증거 한 건(`eventId` = `run_id`, 증거 = `first_evidence_id`)을 더합니다. 정지 기록이 없거나, 실패했거나, 취소된 것도 빼지 않습니다.
- **추적**: 측정 창에 생긴 `slo_runs` 전부. `trace_id`가 NULL이면 `traceId`에 `untraced:<run_id>`를, 여러 Run이 같은 번호를 쓰면 `shared:<run_id>`를 넣어 각각 남깁니다. 이 값은 추적 번호가 아니라 자리 표시입니다.
- **tenant**: 경로의 `run_…`을 tenant별 읽기 계정의 `slo_runs`에서 찾아 나온 `tenant_id`를 씁니다. 클라이언트가 보낸 값은 쓰지 않습니다. 찾지 못한 요청은 "tenant 미확인"으로 분모에 남깁니다.
- **장비**: `deviceId`는 `slo_executions.node_id`, 취소는 `last_stop_node_id`입니다. NULL이면 부하 계획에서 그 요청을 맡긴 장비를 쓰고, 노드가 관측된 것이 아니라 계획값임을 보고서에 적습니다.

#### 증거 창과 취소 창을 나눕니다

| 창 | 하는 일 | 증거 | 취소 |
| --- | --- | --- | --- |
| 증거 창 | 취소 시험을 하지 않음 | **99.99%를 판정** | 판정하지 않음. 뜻밖의 취소는 건수로 적음 |
| 취소 창 | 취소 시험 | 판정하지 않음. `run_state`별 건수만 냄 | **P95 10초를 판정** |

- 두 창은 겹치지 않으며 시험 전에 각각 등록합니다. 결과를 본 뒤 창을 옮기거나 나누지 않습니다.
- 한 창에서 시작한 실행이 모두 끝나거나 그 창의 마감이 지난 뒤에 다음 창을 엽니다. 증거 창의 실행을 취소 시험이 건드리지 않게 하려는 것입니다.
- 증거 창에서 승인된 실행은 모두 분모에 둡니다. 실패했거나, 뜻밖에 취소됐거나, 정지 기록이 없는 실행도 빼지 않습니다.
- 성공한 실행만 센 비율은 "참고값"이라고 적어 따로 냅니다. 판정에 쓰지 않습니다.
- 추적 완전성은 "모든 Run"이 기준이므로 두 창에서 모두 셉니다.

**이유.** 사용자의 취소에는 증거를 쓰지 않습니다. 취소 시험을 섞으면 일부러 취소한 실행이 모두 누락으로 잡혀 기록이 실제로 유실됐는지 알 수 없습니다. 그렇다고 결과를 본 뒤 성공한 실행만 분모로 삼으면 기준을 낮추는 것과 같습니다. 그래서 분모는 그대로 두고 시험 시간을 나눕니다.

#### 실패, 거절, 실행 전 종료의 증거 (`0073_failure_evidence`부터)

무엇에 증거가 남고 무엇에 남지 않는지, 각 값의 뜻은 `docs/vault/30_Development/Codex 실제 실행 결과 조회 계약.md`의 "성공하지 못한 Run의 증거"에 있습니다. 측정에서는 아래처럼 셉니다.

| `slo_executions` | 뜻 | 증거 장부 | 실행 결과 집계 |
| --- | --- | --- | --- |
| `evidence_id` 있음, `evidence_decision` NULL | 실행의 결과 증거 | `stored` | `run_state`대로 성공 또는 실패 |
| `evidence_decision`이 `before-execution.`으로 시작 | 노드에 보내기 전에 끝남. 그 결정의 증거가 있음 | `stored`. 분모에 그대로 두고 **건수를 따로 적음** | 성공에도 실패에도 넣지 않음 |
| `evidence_id` NULL, `run_state`가 `failed`나 `cancelled` | 실행의 결과 증거가 없음. 시작된 실행을 kill switch나 노드 비우기로 닫은 것도 여기 | `failed` | 넣지 않음. 건수를 적음 |

- `run_state`가 `failed`여도 `evidence_decision`이 있으면(`before-execution.start-authority-lost`) 실행 실패로 세지 않습니다.
- 시작된 실행을 닫은 결정의 증거는 Run에만 붙고 실행에는 잇지 않습니다. 그 실행의 결과를 모르기 때문이며, 누락으로 드러나는 것이 맞습니다. `slo_runs.evidence_count`와 `first_evidence_id`에는 보입니다.
- 실행 하나에 증거는 하나뿐입니다. DB가 `(tenant_id, command_id)` 중복을 막습니다.
- 추적 번호는 `slo_runs.trace_id`만 씁니다. 증거 봉투의 `traceId`가 0 32개면 추적이 없다는 뜻이고, 이런 Run의 `trace_id`는 NULL입니다. 0 32개를 장부의 `traceId`에 넣지 않습니다.
- 증거 창은 0073과 새 앱을 배포한 뒤에 엽니다. 두 버전이 함께 도는 동안의 실행은 판정에 쓰지 않습니다.

### 3.5 추적 구간

| 구간 | 시작~끝 (모두 DB 시계) | `spanId`에 넣을 기록 식별자 |
| --- | --- | --- |
| `gateway` | 4절에서 바꾼 도착~끝 | `requestId` |
| `run` | `slo_runs.created_at` (한 시점) | `run_id` |
| `execution` | `claimed_at`~`stop_recorded_at` | `command_id` |
| `evidence` | `evidence_stored_at` (한 시점) | `evidence_id` |

실제 W3C span은 저장하지 않습니다. 위 값은 기록 식별자이므로 보고서에도 그렇게 적습니다.

### 3.6 수집기와 남은 차이

1. 등록 문서는 시험 전에 `acceptedAt`까지 적은 대상 목록을 요구하지만 도착 시각은 요청 뒤에야 나옵니다. "대상 규칙을 먼저 등록하고 목록은 게이트웨이 로그에서 만든다"는 방식이 필요합니다.
2. 수집기는 장부마다 다른 `sourceId`, `collectorId`, `sourceFile`을 요구합니다. 취소, 증거, 추적 장부는 같은 DB에서 나오므로 파일을 나눠도 서로 독립은 아닙니다. 독립된 것은 게이트웨이 로그와 DB 둘입니다.

## 4. 시계

한 장부 안의 시각은 모두 **DB 시계**로 맞춥니다. 게이트웨이 시각과 DB 시각을 그대로 비교하면 몇 ms 차이로 정상 Run이 `clockSkew`가 됩니다.

- **게이트웨이 → DB**: 요청이 만든 DB 기록의 시각(`t`)은 그 요청의 도착과 끝 사이에 있습니다. 걸린 시간을 `r`(`requestSeconds`)이라 하면 DB 시계로 도착은 `t − r − 0.001초`보다 이르지 않고 끝은 `t + r + 0.001초`보다 늦지 않습니다. 이 두 값을 도착과 끝으로 씁니다. 게이트웨이와 DB의 시계 차이를 몰라도 됩니다.
  - 취소의 `acceptedAt` = `cancel_recorded_at − r − 0.001초`
  - 추적의 `startedAt`(대상과 `gateway` 구간) = `slo_runs.created_at − r − 0.001초`
  - DB 기록이 없는 요청은 바꿀 수 없으므로 게이트웨이 시각을 그대로 적고 `failed`로 둡니다. 시간 계산에는 쓰지 않습니다.
- **노드 → DB**: `N − D`는 `[skew, skew + (heartbeat_at − probe_started_at)]` 안에 있습니다. 뷰는 가장 늦을 수 있는 시각인 `node_finished_at − skew`를 씁니다.
- **취소의 `clockMaxErrorSeconds`** = `stop_clock_error_seconds + 0.001`. 앞의 값은 왕복시간에 관측 뒤 흐른 시간의 500ppm을 더한 것이며, 여러 실행이면 가장 큰 값입니다. `clockSources`는 `database`와, `executing`이면 `node:<node_id>`입니다.
- **시계가 중간에 바뀌었는지**: 요청마다 `G − D`는 `[도착 − t, 끝 − t]` 안에 있습니다. 측정 창의 모든 요청에서 겹치는 부분이 없으면 시계가 바뀐 것이므로 그 창은 판정하지 않습니다. 위 환산은 이 문제를 스스로 드러내지 못하므로 따로 확인해야 합니다.
- 노드 시계가 관측과 정지 사이에 갑자기 바뀐 경우는 500ppm으로 덮이지 않습니다. 정지가 자기 기록보다 늦어지는 방향만 뷰가 걸러냅니다.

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
2. **앱만 이전 버전으로**: DB는 그대로 둡니다. 이전 앱이 쓴 행의 `trace_id`는 NULL이고 요청은 정상 동작합니다. 실패 증거를 쓰는 앱(0073)은 `inv.evidence.command_id`가 있어야 하므로 이전 스키마에서는 실행을 끝맺지 못합니다. **올릴 때는 DB 먼저, 되돌릴 때는 앱 먼저**입니다.
3. **읽기 권한만 회수**: `REVOKE inv_slo_reader FROM inv_slo_<tenant_hex>;` 뒤 계정을 지웁니다.
4. **실패 증거만 되돌리기**: 앱을 먼저 이전 버전으로 바꾼 뒤 `alembic downgrade 0072_slo_reader`. 저장된 증거는 지우지 않습니다. `command_id`나 `decision`에 값이 있으면 두 열도 남기며 다시 올리면 이어 씁니다. 이전 앱에서 실패한 실행에는 증거가 남지 않습니다.
   - **0073 초안을 이미 적용한 DB**: 0073은 배포 전에 여러 번 고쳤고, 같은 번호는 다시 적용되지 않습니다. `inv.evidence`에 `decision` 열이 없으면 초안이 적용된 DB입니다. 새 앱을 배포하지 말고 보고하세요. 시험용 DB는 새로 만들고, 보존할 DB는 별도 후속 마이그레이션으로 맞춥니다.
   - **0073 적용이 멈추는 경우**: 남아 있던 `command_id`가 겹치거나 없는 명령을 가리키면 적용이 실패하고 0072 상태로 돌아갑니다. 새 앱을 배포하지 말고 아래로 건수를 확인해 보고하세요. 행을 지우거나 값을 비워서 통과시키지 않습니다. 어느 증거가 맞는지는 원본을 보존한 채 따로 판정합니다.

     ```sql
     SELECT tenant_id, command_id, count(*) FROM inv.evidence
      WHERE command_id IS NOT NULL GROUP BY 1, 2 HAVING count(*) > 1;
     SELECT count(*) FROM inv.evidence v WHERE command_id IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM inv.tool_claims c WHERE (c.tenant_id, c.command_id) = (v.tenant_id, v.command_id));
     ```
5. **DB 되돌리기**: 역시 앱을 먼저 되돌립니다. `alembic downgrade 0067_audit_reader_revoke`. 뷰, 정책, 권한, 트리거가 없어집니다. 새 열은 비어 있을 때만 지우고, 값이 있거나 소유자가 행을 볼 수 없으면 남깁니다. 남은 열은 이전 버전이 무시하며 다시 올리면 그대로 이어 씁니다. `inv_slo_reader` 역할은 서버 전체에 걸친 것이라 권한 없이 남습니다.

DB를 올리거나 되돌릴 때 `inv.runs`, `inv.outbox`, `inv.node_stop_receipts`에 짧은 배타 잠금이 걸리고 기존 행을 한 번 검사합니다. 요청이 적은 시간에 하세요.

## 7. 증명하지 못하는 것

- 게이트웨이를 거치지 않고 제어 평면을 직접 부른 요청은 게이트웨이 분모에 없습니다. `slo_cancellations`에는 있고 로그에는 없는 취소로 드러납니다.
- 노드 밖에서 거절되거나 DB 트랜잭션이 취소된 작업은 증거 의무가 있었는지 남지 않습니다.
- 구간별 span과 부모 관계는 없습니다. Run 단위 연결만 확인합니다.
- `slo_executions`는 `inv.result_completions`나 `inv.evidence.command_id`로 이어진 증거만 잇습니다. 다른 경로로 저장된 증거(저장소 점검, 빌드)는 `slo_runs.evidence_count`에만 보입니다. 이때 증거 비율은 실제보다 낮게 나옵니다.
- `public.evidence_envelopes`는 이 뷰에 없습니다. 업무용 증거까지 판정하려면 별도 읽기 권한이 필요합니다.
- 기존 표준 출력 로그(`privacy`)는 바꾸지 않았습니다. 쿼리는 없지만 경로는 그대로 남습니다.
