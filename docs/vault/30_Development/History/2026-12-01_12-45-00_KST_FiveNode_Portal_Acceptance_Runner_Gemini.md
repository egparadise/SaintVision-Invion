---
doc_id: "HIST-20261201-FIVENODE-PORTAL-RUNNER-GEMINI"
title: "Five-Node Portal Acceptance Runner 정본 계약 결속 및 실브라우저 회귀 검증 (Gemini)"
version: "1.1.0"
status: "proposed"
author: "Gemini"
created: "2026-12-01T12:45:00+09:00"
updated: "2026-12-01T13:38:00+09:00"
source_of_truth: "Git"
---

# Five-Node Portal Acceptance Runner 정본 계약 결속 및 실브라우저 회귀 검증

## 1. 작업 개요 및 기준선

- **현재 Task / Dispatch**: `task_3579c72b6d1f` / `ctx_7e6910b270e3` (`run_18d5f18b48fd`)
- **선정 카드**: `task_ea69dc9e0a4e` ("Five-node portal acceptance runner", `run_e57ecd84a7bc`, 기존 `ready` 상태)
- **수행 주체**: Gemini (Frontend / Browser Delivery)
- **독립 검토 대기**: Claude / Codex (독립 리뷰 미수행 상태 유지)
- **작업 브랜치**: `agent/gemini/five-node-portal-acceptance-runner`
- **베이스 커밋**: `da7e6f8ce3c2d54ee328a00867a7c389cb995487` (`origin/egparadise/fleet5-portal-polling-audit-20261118`, 배포 포털 기준선 `abb7074e3da0d547ac81d3da33dce347d5c656af` 상단)
- **읽은 기준 문서**:
  - `AGENTS.md`, `GEMINI.md`, `skills/agent-delivery/SKILL.md`, `skills/frontend-delivery/SKILL.md`
  - `docs/vault/00_Index/전체 개발 진행 현황.md` (v1.0.389 on `origin/integration/all-agents-unified` `bdac371d`)
  - `docs/vault/30_Development/Agent별 작업/Gemini 작업 현황.md` (v1.0.241)
  - `run_e57ecd84a7bc` 카드: `task_e8a2bae63728` (completed), `task_ea69dc9e0a4e` (ready), `task_4dccc72c2045` (ready)
- **보존된 기존 핀**: `apps/web/tests/browser/dashboard.html` 및 `apps/web/tests/browser/dashboard.tsx`는 선행 증거 핀 보존을 위해 수정하지 않고 전용 진입점(`apps/web/tests/browser/five-node-acceptance.html`, `five-node-acceptance.tsx`)을 신설함.

---

## 2. 기존 초안(`da7e6f8c`) 감사 결과 및 수정 내역 (8건)

1. **`--fixture-mode`가 정적 HTML 대신 격리 Vite/React 하네스를 통해 실제 포털 컴포넌트·어댑터를 실행하도록 개선**:
   - 기존 `da7e6f8c`는 정적 문자열 HTML을 반환하여 `Header`·`ClusterOverview`·`CanonicalClusterResources`·`Login` 및 Vite 프록시를 전혀 검증하지 못함.
   - `apps/web/tests/browser/five-node-acceptance.{html,tsx}` 및 `launch_vite_fixture_server()`를 구현해 실제 `apps/web/vite.config.ts` 프록시와 실제 포털 UI 컴포넌트(`Header`, `ClusterOverview`/`CanonicalClusterResources`, `Login`)·정본 어댑터(`observedNode`, `joinDashboardResources`)를 Chromium에서 실행하도록 전환함.
   - **범위 명시(Claude 리뷰 지적 1 반영)**: 격리 하네스 `FiveNodeReplay`는 자체 폴링 루프와 401->`Login` 라우팅을 소유하며 전체 `App.tsx` OIDC 세션/프로젝트 라우팅 자체를 마운트하지 않는다. `App.tsx` 폴링·프로젝트/인증 라우팅은 단위 스위트(`portal-refresh-fleet-ui.test.tsx`, `dashboard-app-join.test.tsx`) 및 실제 운영자 라이브 실행에서 검증된다.
2. **Fixture API 응답의 정본 스키마 불일치 해소 (`checkedDashboardResources` 계약 준수)**:
   - 기존 `source: "kernel"`, 추가 키 `projectId`, 누락된 `resourceId`를 정본 `source: "execution-kernel"`, 닫힌 키 집합(`source`, `nodeId`, `stateAsOf`, `resources`), 유효한 Crockford Base32 `res_[0-9A-HJKMNP-TV-Z]{26}` 및 반복 폴링 시 변화하는 `observedAt`/`reserved`/`spare` 값으로 수정.
   - `/healthz`에 `Authorization`/`Cookie`가 전달되면 즉시 500으로 거부하여 프록시 자격증명 제거 계약을 검증.
3. **실제 SaintVision OIDC 로그인 화면 탐지 누락 해소**:
   - 실제 `Login.tsx`는 `/studio`에서 `SaintVision 로그인` / `조직 계정으로 로그인`을 렌더링하며 `input[type="password"]`나 `/login` 경로를 사용하지 않음.
   - `h1:has-text("SaintVision 로그인")`, `button:has-text("조직 계정으로 로그인")`, `[data-testid="login-error-alert"]` 및 API HTTP `401` 응답을 탐지해 `AUTHENTICATION_REQUIRED`로 정확히 분류.
4. **한국어 로케일 하트비트 거짓 통과(False Positive) 해소**:
   - 기존 `evaluate_heartbeat_freshness()`는 `"마지막 하트비트: 오후 9:47:39"` 파싱 실패 시 무조건 `fresh: True`를 반환해 stale 노드를 통과시킴.
   - 파싱 불가 문자열은 `fresh: False, verifiable: False`로 fail-closed 처리하고, Playwright 네트워크 응답 가로채기(`lastHeartbeatAt`, `stateAsOf`, `observedAt`) 및 `CanonicalClusterResources` DOM의 `서버 관측: <ISO>` 타임스탬프로 실제 신선도(`<= max_age_seconds`)와 다중 폴링 갱신 여부를 검증.
5. **Gateway 헬스·Stale 경고·자원 오류·페이지 오류·프로젝트 스코프 미검증 해소**:
   - `[title="Control Plane Gateway 실시간 RTT 지연시간"]` 및 `/gateway-healthz` wire JSON(`200 application/json {"status":"ok"}`)이 정상이 아니면 `FAIL`.
   - `[data-testid="cluster-stale-warning"]`, 노드별 `자원 조회 실패`/`이전 관측 / stale`/`자원 미관측`, 미처리 `pageerror`, 설정 프로젝트와 다른 `/v1/projects/<other>/nodes` 요청 발생 시 모두 `FAIL` 처리.
   - `load_nodes_from_inventory()`의 `FIXTURE_PROJECT_ID` 임의 대체 제거 (라이브 모드에서 ID 임의 생성 금지).
6. **부모 컨테이너 리마운트 카드 손실 탐지 보강**:
   - `MutationObserver`가 개별 카드뿐 아니라 조상 노드 제거(`n === target || n.contains(target)`)와 관찰 종료 후 `el.isConnected`까지 검사하도록 강화.
   - `transient-error` 시나리오에서 실제 폴링 중 노드별 `/resource-usage` 503, 클러스터 `/nodes` 503, `/gateway-healthz` 503/HTML 장애를 순차 주입하고 카드 손실 0건 및 정상 복구를 실측.
7. **증거 위생(Redaction) 강화**:
   - 키 이름 마스킹 외에 JWT(`eyJ...`), Bearer 토큰, URL userinfo(`user:pass@`), 민감 쿼리 파라미터(`code`, `state`, `token`, `access_token`, `id_token`, `session`)를 재귀 제거하고 일반 문장 내 URL 경계를 보존.
8. **CI 아티팩트 생성 및 종료 코드 명확화**:
   - `.github/workflows/frontend.yml`에서 5개 시나리오(`normal`, `transient-error`, `incomplete`, `unauthenticated`, `stale-telemetry`)의 JSON 보고서와 스크린샷을 `artifacts/five-node-browser-acceptance/`에 실제 기록하도록 배선.
   - 프로세스 종료 코드를 `PASS=0`, `PREREQUISITES_MISSING/AUTHENTICATION_REQUIRED/INCOMPLETE_FLEET=2`, `FAIL=1`로 분리 (`--expect-status`로 음성 시나리오 검증 지원).

---

## 2.5 Claude 독립 리뷰(667d49da) 6건 조치 내역

1. **격리 하네스 범위 명시**: `FiveNodeReplay`가 자체 폴링 루프와 401->`Login` 분기를 소유함을 도구 docstring, 하네스 주석, 본 History 및 PR #417 설명에 명시하고 전체 `App.tsx` OIDC 라우팅 검증과 구분함.
2. **`--expect-status` 격리 모드 및 유효 상태 제한**: `VALID_STATUSES` 선택지 고정 + `--fixture-mode` 없이 `--expect-status` 전달 시 `parser.error` 및 `exit_code_for_status(..., is_fixture=False)`에서 `ValueError`로 fail-closed 차단하여 라이브 실패가 종료 코드 0으로 통과할 수 없도록 함.
3. **안전한 정수/불리언 카운터 보존 allowlist**: `_SAFE_TELEMETRY_KEYS` (`unauthorizedResponseCount`, `fixtureHealthHeaderLeakCount`)에 대해 `int`/`bool` 타입에 한해 마스킹을 면제하고, 문자열 값·토큰·JWT·비밀번호·URL 자격증명은 기존과 동일하게 엄격 마스킹하며 양측 단위 시험을 추가함.
4. **Fixture 전용 PASS 진단 문구 분리**: `is_fixture=True`일 때 `"Isolated fixture replay passed: ... (fixtureOnly=true; not live physical-node acceptance)."`를 출력하도록 분리해 실물리 5노드 합격 문구와 혼동되지 않도록 함.
5. **라이브 반복 갱신 관측 강제 및 단일 폴링 문구 축소**: 라이브 CLI 기본값을 `--min-polls 2` + `require_advancing_observations=True`로 설정해 동일 스냅샷이 정지된 경우 `FAIL (nonAdvancingNodes)` 처리하고, 명시적 `--min-polls 1` 실행 시 `"Single-poll snapshot verified ... (--min-polls 1)"`로 진단 범위를 축소함.
6. **보고서 출처(Provenance) 기록**: 모든 JSON 보고서에 `provenance` (`sourceRevision`, `toolPath`, `toolSha256`)를 자동 기록함.

---

## 3. 로컬 실측 검증 결과 (Fixture / Unit / Build / Governance)

> **주의**: 아래 브라우저 실행 결과는 모두 `fixtureOnly: true`, `realUserOrHardwareAcceptance: false`인 격리 Vite/React 회귀 증거이며, 5대 물리 PC 실운영 인수가 아니다.

- `python -m pytest -p no:typeguard tests/test_verify_five_node_browser_acceptance.py -v` -> **exit 0** (`24 passed`)
- `python tools/verify_five_node_browser_acceptance.py --fixture-mode --scenario normal --poll-duration 6 ...` -> **exit 0** (`status=PASS`, `fixtureOnly=true`, `realUserOrHardwareAcceptance=false`, 5노드 각 `wirePollCount=4`, `resourceUpdatedAcrossPolls=true`, `removedNodes=0`, `Gateway: 4ms`, `fixtureHealthHeaderLeakCount=0`)
- `python tools/verify_five_node_browser_acceptance.py --fixture-mode --scenario transient-error --poll-duration 12 ...` -> **exit 0** (`status=PASS`, PC1 `/resource-usage` 503 + `/nodes` 503 + `/gateway-healthz` 503/HTML 주입 및 복구 중 `removedNodes=0`, `cardsConnected=true`, `badgesConnected=true`)
- `python tools/verify_five_node_browser_acceptance.py --fixture-mode --scenario incomplete --expect-status INCOMPLETE_FLEET` -> **exit 0** (`observedCount=3/5`, `missingNodes=[PC1, PC5]`)
- `python tools/verify_five_node_browser_acceptance.py --fixture-mode --scenario unauthenticated --expect-status AUTHENTICATION_REQUIRED` -> **exit 0** (실제 `Login.tsx` OIDC 화면 + 401 탐지)
- `python tools/verify_five_node_browser_acceptance.py --fixture-mode --scenario stale-telemetry --expect-status FAIL` -> **exit 0** (`staleNodes=[PC5]`, `600s > 60s` 차단)
- `apps/web` 게이트: `npm run lint` (`eslint . --max-warnings 0`) exit 0, `npm run contracts:check` (41 types + validator) exit 0, `npm run build` (`tsc -b && vite build`) exit 0
- `python tools/check_frontend_integrity.py` -> **exit 0** (99 files, 9 rules, 0 violations)
- `python -m pytest -p no:typeguard tests/test_route_coverage.py -v` -> **exit 0** (`41 passed`)
- `python tools/check_contract_bindings.py` -> **exit 0**

---

## 4. 운영자 전용 실환경 인수 증거 분리 (`task_4dccc72c2045`)

다음 항목은 로컬 격리 하네스로 대체할 수 없는 **운영자 전용 실환경 인수 게이트**로 분리 유지한다:

1. **물리 5노드 등록 및 자원 보고**: PC1 공개키 등록, PC5 RAM/노드 구성을 포함한 PC1~PC5 전원·LAN 도달·PostgreSQL 등록·실시간 `execution-kernel` 자원 보고.
2. **유효 mTLS 인증서 및 운영 제어 평면**: 만료되지 않은 리프 인증서, 운영 Control Plane API/DB 및 `/gateway-healthz` 프록시 경로 배포.
3. **실제 운영자 OIDC 인증 세션**: 실제 사내 IdP/OIDC 로그인 세션으로 `http://127.0.0.1:3100/studio` 또는 `https://portal.sv.lan/studio`에서 아래 명령 실행:
   ```bash
   python tools/verify_five_node_browser_acceptance.py \
     --portal-url https://portal.sv.lan/studio \
     --project <REAL_PROJECT_ID> \
     --expected-nodes <PC1_ID>,<PC2_ID>,<PC3_ID>,<PC4_ID>,<PC5_ID> \
     --poll-duration 30 \
     --min-polls 3 \
     --report-path artifacts/five-node-live-acceptance.json \
     --screenshot-path artifacts/five-node-live-acceptance.png
   ```
4. **AC-11 수동 사용자 장비 접근성 인수**: 동일 SHA 기준 실제 키보드·스크린리더 수동 확인 (`manualAcceptanceMissingCount=1`).

---

## 5. 다음 단계 및 인계

- **독립 검토 요청**: Claude / Codex가 본 브랜치(`agent/gemini/five-node-portal-acceptance-runner`)와 PR 및 호스티드 CI(`Frontend Build & Test`, `Documentation`) 실행 결과를 독립 검토.
- **다음 카드**:
  - `task_4dccc72c2045` ("Validate live five-PC portal and resource polling") — 운영자 실환경 전제(PC1/PC5 등록·운영 DB/IdP·배포 포털) 충족 후 본 러너로 라이브 5대 PC 인수 실행.
  - 선행 `abb7074e` 스택(PR #411 포함)의 `integration/all-agents-unified` 통합 이후 본 PR 재기준선/통합.
