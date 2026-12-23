---
doc_id: "HIST-20261202-VFGM05-GEMINI"
title: "VF-GM-05 Terminal/IDE/PowerShell/Bash Session UX (Reconnect/Expiry/Permission) Evidence"
version: "1.2.0"
status: "proposed"
author: "Gemini"
created: "2026-12-02T00:45:00+09:00"
updated: "2026-12-02T02:46:00+09:00"
source_of_truth: "Git"
---

# VF-GM-05 Terminal/IDE/PowerShell/Bash Session UX Evidence

## 1. 작업 개요 및 기준선
- **카드 / 담당**: `VF-GM-05` ("Terminal/IDE/PowerShell/Bash session UX") · Owner: `Gemini` · Reviewer: `Codex`
- **선행 의존성 확인**:
  - `VF-GM-01` (PR #419 `387a3599`, Codex 검토 종결)
  - 커널 PTY API (`services/control-plane/src/inv/app.py` `POST /v1/workspaces/{workspace_id}/terminal-tickets`, `WS /v1/workspaces/{workspace_id}/terminals/{session_id}`, `inv-terminal-v1`, `TerminalService`) — `integration/all-agents-unified` @ `bdac371d` 착지 완료
- **로드맵 합격 증거 기준**: `reconnect/expiry/permission E2E` (`ROADMAP-VIRTUAL-COMPUTER-001@1.0.0`)
- **통합 베이스**: `origin/integration/all-agents-unified` @ `bdac371d22a32fa208052e2ce7f17a02dee5577f`
- **작업 브랜치**: `agent/gemini/vf-gm-05-terminal-ide-session-ux`
- **구현 커밋 (Commit A / 초기)**: `0fadc965c28f601016a1553d9294cb75f66707a3` (PR 초기 증거 헤드 `983741491d7e7a14dfc59b2a9fe91dea04da4f3b`)
- **리뷰 `302fbc97` 보완 구현 커밋**: `5140e19615be913d4846a04bce61d3a5f2fd910d` + `1d5ff65ed09af6b59cbaf42225d2e63001033278` (증거 헤드 `98fe4a53ee15cae350a9c6e0c92020076fbd41e4`)
- **리뷰 `36e6b0b1` 출력 스키마 검증 보완 구현 커밋**: `514d5e1396205d4c1e612e98993ce6904e982e16` (최종 구현 헤드)
- **보존된 선행 리뷰 PR 헤드 (무변경 확인)**:
  - PR #419 (`VF-GM-01`): `387a359995e86176ffaf7e4fdc2b90914906b414`
  - PR #420 (`VF-GM-02`): `b289c365c2e230d7fc88be56ad0b7a45abb40561`
  - PR #421 (Portal Header): `3eaa058013344cd60e3345c9110c07f49e374280`
  - PR #422 (`VF-GM-03`): `30569cab1dde6aeaab4eec7e8679de580a8d85d9`
  - PR #423 (`VF-GM-04`): `e60d3d7e8cf47966882f35fd43554242b2e9286e`

## 2. 구현 변경 요약 (선행 5개 PR과 0-충돌 범위 분리)
- `apps/web/src/shared/realtime/ws-terminal.ts`:
  - 커널 `TerminalBrowserOutput` (`outputMode: "redacted-complete-lines"`, `cursor`, `sequence`, `sessionId`, `text`) 수신·커서 동기화 및 선택적 `protocolMode: "canonical"` `TerminalFrameInput` (`sequence`, `cursor`, `operation`, `dataBase64`, `rows`, `columns`, `nonce`) 전송 지원(기존 `ws-terminal.test.ts` 기본 `'legacy'` 호환성 100% 유지).
  - WebSocket 종료 코드(`4403` 인증/만료, `4429` 슬롯 포화, `1011` 내부 오류, `1000` 정상 종료, 비정상 종료) 분류 및 `onCloseDetail` 콜백 추가.
- `apps/web/src/shared/api/terminalTicket.ts`:
  - `ApiError`/`ProblemDetails` 기반 `classifyTerminalProblem`(`AUTH-0070`, `AUTH-0030`, `AUTH-0011`, `RES-0007`, `LEASE-0003`, `VAL-0002`, `503`) 및 64-hex 자격증명 자동 마스킹, 선택적 `AbortSignal` 지원, `isCanonicalCommandUuid` 헬퍼 추가.
- `apps/web/src/features/terminal/TerminalSessionStatusPanel.tsx`:
  - 일회용 티켓 `expiresAt` 진실 시각 및 실시간 잔여 초 카운트다운, 만료 경보(`terminal-ticket-expired-alert`, `role="alert"`) + 재접속 버튼, WebSocket 종료 코드 진단 경보(`terminal-close-diagnostic`), `inv-terminal-v1` `cursor`/`sequence`/`outputMode` 텔레메트리 표출(색상 리터럴 0건, `var(--color-border-subtle)` 0건).
- `apps/web/src/features/terminal/WebTerminal.tsx`:
  - 라이브 티켓 TTL 감시·만료 전환, `AbortController` + 단조 `attemptSeqRef` 기반 지연/중복 재접속 가드, `403`(`AUTH-0030`/`AUTH-0070`/`AUTH-0011`) 실패 시 이전 `sessionId` fail-closed 소거, 390px 반응형 래핑 보강(ACC-09 exact counts `28/10/18/7/17/9/9` 보존).
- `apps/web/src/features/desktop/TerminalSessionView.tsx`:
  - 비동기 로드된 `nodes`/`defaultWorkspaceId`에 대한 세션 탭·워크스페이스 ID 동기화 결함 수정, `terminal-command-id-input` 문자 단위 UUID 타이핑 시 부분 문자열 조기 `POST /terminal-tickets` 방지(완성 UUID 또는 Enter/Run 선택 시 즉시 발급), 390px 반응형 보강(ACC-09 exact counts `34/15/19/4/19/9/9` 보존).
- `apps/web/tests/vf-gm-05-terminal-ide-session-ux.test.tsx`: 4개 단위/회귀 테스트.
- `tools/verify_vf_gm_05_terminal_session_browser.py`: 실제 제품 진입점(`index.html -> main.tsx -> App.tsx -> DesktopShell -> TerminalSessionView + WebTerminal`) + `page.route_web_socket` 기반 Chromium 검증기(11개 Draft 2020-12 JSON Schema 실시간 검증, verifier SHA-256 `d7710c6c7211f8182ac6e44458b6a1c4a22a62d48c478f7d1740dec888ecd0d6`).

## 3. 검증 결과 및 레이아웃 의존성 (실측)
- **로컬 게이트**:
  - Vitest (`vf-gm-05-terminal-ide-session-ux.test.tsx`, `terminal-session-dom.test.tsx`, `terminal-ticket-contract.test.ts`, `ws-terminal.test.ts`, `s05-s06-defect-fixes.test.tsx`, `accessibility-status-and-guards.test.tsx`, `acc09-contrast-tokens.test.tsx`, `fixture-problem-codes-integrity.test.ts`): **8 files, 102 passed (exit 0)** (ACC-09 `458/31`, `TerminalSessionView` `34/15/19/4/19/9/9`, `WebTerminal` `28/10/18/7/17/9/9` 유지)
  - `eslint . --max-warnings 0`, `contracts:check` (41 types), `tsc -b`, `vite build`: **PASS (exit 0)**
  - `pytest tests/test_route_coverage.py` (41/41), `check_frontend_integrity.py` (95 files, 0 violations), `check_contract_bindings.py`: **PASS (exit 0)**
- **실제 Chromium + WebSocket 제품 진입점 검증 (`mockContractOnly: true`, `realUserOrHardwareAcceptance: false`)**:
  - **Standalone Clean Receipt (`0fadc965`)**: `docs/vault/30_Development/Evidence/vf-gm-05/vf-gm-05-terminal-session-evidence.json`
    - `cleanCheckout: true`, 11개 Draft 2020-12 스키마(`TerminalTicketInput`, `TerminalTicketResult`, `TerminalTicketAuthFrame`, `TerminalFrameInput`, `TerminalBrowserOutput`, `ProblemDetails` 등) 검증 통과, `ticketPostCalls: 7`, `wsConnections: 4`, `redeemedTicketCount: 4`, `receivedCommands: ["Get-Location"]`, `serverClosed4403Count: 1`, Dark `minRatio: 5.78` / Light `minRatio: 4.57` (`failures: []`), `rootOverflowPx: 0` / `terminalOverflowPx: 0`, `pageErrors: []`, `unexpectedConsoleErrors: []`.
  - **6-PR Combined 390px Receipt (`f64fac84`, `PR #419 387a3599 + PR #420 b289c365 + PR #421 3eaa0580 + PR #422 30569cab + PR #423 e60d3d7e + VF-GM-05 0fadc965`)**: `docs/vault/30_Development/Evidence/vf-gm-05/vf-gm-05-combined-pr419-pr420-pr421-pr422-pr423-390px-evidence.json`
    - 6개 PR 병합 충돌 0건, `--require-mobile-desktop-window-fit` 통과 (`390x844`에서 `docScrollWidth: 390`, `windowRect: 16..374`, `rootRect: 17..373`, `terminalRect: 33..357`, `rootOverflowPx: 0`, `terminalOverflowPx: 0`).
- **정확한 레이아웃 의존성**:
  - Standalone PR(`bdac371d` 베이스)은 내부 `TerminalSessionView`/`WebTerminal` 오버플로 0px이지만 `bdac371d` `DesktopShell` 외부 창 프레임이 `x=160..518`에 위치한다. `390x844` 전체 모바일 창 적합(`docScrollWidth: 390`, `windowRect: 16..374`)은 PR #419 (`387a3599`, `DesktopShell` `fitDesktopWindowToViewport`) 및 PR #421 (`3eaa0580`, `Header` 390px 수정)에 의존한다.

## 4. 독립 리뷰 `302fbc97` 지적 4건 보완 및 재검증 (`5140e196` → `1d5ff65e`)
1. **도착 시점 이미 만료된 티켓 차단 (`WebTerminal.tsx`)**:
   - `issueTerminalTicket` 응답의 `expiresAt <= Date.now()`(또는 비정상 타임스탬프)를 WebSocket 연결 시작 전에 즉시 차단(WebSocket 시도 0건, 상태 `(disconnected)`, `terminal-ticket-expired-alert` `role="alert"` 및 새 티켓 재접속 버튼 표출). `startLiveTicketTtlWatch`의 과거 픽스처 우회 분기를 제거하고, 기존 DOM 테스트(`terminal-session-dom.test.tsx`)의 과거 타임스탬프는 제어된 시계(`vi.useFakeTimers({ toFake: ['Date'] })`, `2026-09-21T12:00:00Z`)로 보존.
2. **서버 확인 출력 이전 조기 `(connected)` 차단 (`ws-terminal.ts`, `WebTerminal.tsx`)**:
   - `WsTerminalClient` canonical 모드(`inv-terminal-v1`)에서 `expectedSessionId`를 수용하고, `onopen`에서 `{ ticket }` 전송 직후 `'connecting'`을 유지. 서버가 발급된 `sessionId`에 대한 최초 유효 `TerminalBrowserOutput`(빈 텍스트 `text: ""` 확인 프레임 포함)을 반환할 때만 `'connected'`로 전환하며, 미확인 상태(`connecting`) 동안 명령 입력창(`terminal-command-input`)을 `disabled` 및 전송 차단으로 유지.
3. **비동기 노드/워크스페이스 바인딩·선택 전환·비활성 기본값 차단 (`types.ts`, `App.tsx`, `DesktopShell.tsx`, `TerminalSessionView.tsx`, `TerminalSessionBindingNotice.tsx`)**:
   - `WorkspaceItem.toolName`을 보존하고 `DesktopShell`이 `workspaces` 목록 전체를 `TerminalSessionView`에 전달(PR #419~#423과 0-충돌). `nodes[0]`/`workspaces[0]` 무조건 폴백과 빈 탭 일괄 역채우기를 제거하고, 표시된 적격 노드와 해당 노드에 바인딩된 `status: "ready"` 워크스페이스(`toolName` 기반 쉘 유도 포함)로만 탭을 해석·재평가. 일치하는 적격 노드/준비 워크스페이스가 없거나 모든 노드가 비활성(`draining`/관측 전용)일 때는 `terminal-binding-unavailable`(`role="alert"`)를 표출하고 `POST /terminal-tickets` 0건 유지. 양방향 비동기 로드 순서(`nodes` 우선 / `workspaces` 우선) 및 사용자 탭·노드 선택 전환 검증 완료.
4. **Enter 및 모든 커밋/발급 경로 UUID 계약 검증 (`terminalTicket.ts`, `WebTerminal.tsx`, `TerminalSessionView.tsx`, `TerminalSessionBindingNotice.tsx`)**:
   - `isAuthorizedCommandId`, `issueTerminalTicket`, `TerminalSessionView` 입력 `onChange`·`Enter`·`terminal-run-select` 전 경로에 RFC 4122 UUID 검증 및 자리표시자 거부 적용. 35자 절단 UUID 또는 비형식 문자열에서 Enter 시 `POST /terminal-tickets` 0건 및 `terminal-command-validation-error`(`role="alert"`) 표출, 36자 유효 UUID 완성 시 오류 해제 및 단건 발급 확인.

### 재검증 실측 (`1d5ff65ed09af6b59cbaf42225d2e63001033278`, verifier SHA-256 `090efc1d53af077bf58222ea51ea6ffd7daabfbd40cc29857da4030e9f9256ab`)
- **로컬 게이트**:
  - Vitest (`desktop-layout.test.tsx`, `vf-gm-05-terminal-ide-session-ux.test.tsx`, `terminal-session-dom.test.tsx`, `terminal-ticket-contract.test.ts`, `ws-terminal.test.ts`, `s05-s06-defect-fixes.test.tsx`, `accessibility-status-and-guards.test.tsx`, `acc09-contrast-tokens.test.tsx`, `fixture-problem-codes-integrity.test.ts` 포함 102/103 파일 1,217건 통과; 나머지 1개 `app-node-certificate-freshness.test.tsx`는 Windows Node 25 `--localstorage-file` 환경 제약이며 GitHub CI Node 22에서 통과)
  - `tsc -b`, `eslint --max-warnings 0`, `npm run build`, `contracts:check` (41 types), `pytest tests/test_route_coverage.py` (41/41), `check_frontend_integrity.py` (96 files, 0 violations), `check_contract_bindings.py`, `git diff --check`: **전부 PASS (exit 0)**
- **Standalone Clean Receipt (`1d5ff65e`)**: `docs/vault/30_Development/Evidence/vf-gm-05/vf-gm-05-terminal-session-evidence.json`
  - `cleanCheckout: true`, `finding1ExpiredOnArrivalZeroWs: true` (`ticketPostCalls: 8`, `wsConnections: 4`, 첫 만료 티켓 `...3331` WS 시도 0건), `finding2ConfirmingOutputHoldMs: 812`, `finding3AsyncBindingAndSelection` 3종(노드 우선→Linux BASH→선택 전환 Windows PowerShell, 워크스페이스 우선→Linux BASH, 전 노드 draining→0 POST) 전부 `passed: true`, `finding4EnterUuidValidationBlockedCount: 2`, Dark `minRatio: 5.78` / Light `minRatio: 4.57` (`failures: []`), `pageErrors: []`, `unexpectedConsoleErrors: []`.
- **6-PR Combined Clean Receipt (`25ba7e36`, `PR #419 387a3599 + PR #420 b289c365 + PR #421 3eaa0580 + PR #422 30569cab + PR #423 e60d3d7e + VF-GM-05 1d5ff65e`)**: `docs/vault/30_Development/Evidence/vf-gm-05/vf-gm-05-combined-pr419-pr420-pr421-pr422-pr423-390px-evidence.json`
  - 6개 PR 병합 충돌 0건, `cleanCheckout: true`, `finding2ConfirmingOutputHoldMs: 797`, `--require-mobile-desktop-window-fit` 통과 (`390x844`에서 `docScrollWidth: 390`, `windowRect: 16..374`, `rootRect: 17..373`, `terminalRect: 33..357`, `rootOverflowPx: 0`, `terminalOverflowPx: 0`).

## 5. 독립 리뷰 `36e6b0b1` 잔여 지적(Finding 2 출력 계약 검증 + 프로덕션 단건 POST) 보완 (`514d5e13`)
- **완전한 `TerminalBrowserOutput` 스키마·세션 신원 검증 (`terminalTicket.ts`, `ws-terminal.ts`)**:
  - `apps/web/src/shared/api/terminalTicket.ts`에 `nodeCertificateObservation.ts`와 동일한 정본 `Ajv2020` + `ajv-formats` + `contracts/v1alpha1/core.schema.json` (`$defs.TerminalBrowserOutput`) 기반 `isValidTerminalBrowserOutput(value, expectedSessionId)`를 추가(CSP 안전 구조 동치 폴백 포함).
  - `sequence`(`0..4096`), `cursor`(`0..65536`), `text` 코드포인트 최대 길이(`131072`), `additionalProperties: false`, 필수 키 5종, `outputMode: "redacted-complete-lines"`, UUID `sessionId` 및 현재 발급된 `expectedSessionId` 일치 여부를 연결 확정·입력 활성화·텔레메트리·커서·출력 반영 전에 모두 검증.
- **경계 단위 테스트 (`vf-gm-05-terminal-ide-session-ux.test.tsx` `REVIEW-36e6b0b1-F2-BOUNDARY`)**:
  - 경계 허용(`sequence: 4096`, `cursor: 65536`, `text.length: 131072`) 및 경계 거부(`sequence: 4097/-1/1.5`, `cursor: 65537/-1`, `text.length: 131073`, `extra` 속성, 필수 필드 누락, 잘못된 `outputMode`, 비UUID/타 `sessionId`)와 거부 후 정상 확인 프레임 수신 시 `(connected)` 전환·입력 활성화·확정 이후 비정상 프레임 무시 검증.
- **프로덕션 번들(`vite build` + `vite preview`) 제품 진입점 검증 (`514d5e13`, verifier SHA-256 `e430bd2eba67b717e648c62b3d2de09ef4db68660b6ede35fc585610eae91f30`)**:
  - **로컬 게이트**: `tsc -b`, `eslint --max-warnings 0`, `contracts:check` (41 types), Vitest 9개 핵심 스위트(123 tests, `REVIEW-36e6b0b1-F2-BOUNDARY`, `desktop-layout`, `acc09` 46/46 포함), `check_frontend_integrity.py`, `check_contract_bindings.py`, `pytest tests/test_route_coverage.py` (41/41), `git diff --check` 전부 PASS (exit 0).
  - **Standalone Clean Receipt (`514d5e13`, `bundleMode: "production-preview"`)**: `docs/vault/30_Development/Evidence/vf-gm-05/vf-gm-05-terminal-session-evidence.json`
    - `cleanCheckout: true`, `finding2InvalidFramesRejectedBeforeConfirm: 5` (`sequence: 4097`, `cursor: 65537`, `text.length: 131073`, `extra: true`, 타 `sessionId` 모두 거부 및 812ms `connecting`/입력 비활성 유지 후 유효 빈 확인 프레임으로 `(connected)` 및 입력 활성화), 프로덕션 번들 양방향 비동기 로드 모두 정확히 단건 Linux POST(`nodesFirst` `[linux, win]`, `workspacesFirst` `[linux]`), `finding1`/`finding3`/`finding4` 전부 보존, Dark `5.78` / Light `4.57`, `pageErrors: []`, `unexpectedConsoleErrors: []`.
  - **6-PR Combined Clean Receipt (`3c4f81bb`, `PR #419 387a3599 + PR #420 b289c365 + PR #421 3eaa0580 + PR #422 30569cab + PR #423 e60d3d7e + VF-GM-05 514d5e13`, `bundleMode: "production-preview"`)**: `docs/vault/30_Development/Evidence/vf-gm-05/vf-gm-05-combined-pr419-pr420-pr421-pr422-pr423-390px-evidence.json`
    - 6개 PR 병합 충돌 0건, `cleanCheckout: true`, `finding2InvalidFramesRejectedBeforeConfirm: 5`, `finding2ConfirmingOutputHoldMs: 811`, 프로덕션 단건 POST 일치, `--require-mobile-desktop-window-fit` 통과 (`390x844` `docScrollWidth: 390`, `windowRect: 16..374`, `rootOverflowPx: 0`, `terminalOverflowPx: 0`).

## 6. 정직성 경계 및 잔여 실운영 인수 항목
- 본 증거는 `mockContractOnly: true`, `realUserOrHardwareAcceptance: false`인 합성 계약 검증입니다.
- **잔여 실운영 인수 항목**:
  1. 실제 내부망 제어 평면·mTLS Node PTY(Windows PowerShell / Linux Bash)·PostgreSQL `inv.terminal_tickets` / `inv.terminal_connections` / `inv.terminal_frame_audit` 상에서의 실시간 재접속·30초 만료·권한 회수 및 Monaco IDE 원격 체크아웃 편집 실서버 E2E 인수.
  2. Codex 독립 재검토 완료 및 PR #419~#424 통합 결정.
