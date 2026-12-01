---
doc_id: "HIST-PORTAL-HEADER-390PX-20261201-001"
title: "공용 Classic Portal Header 390px 가로 넘침 해소 및 키보드 도달성 검증 보고"
version: "1.2.0"
status: "proposed"
author: "Gemini"
updated: "2026-12-01T20:21:00+09:00"
source_of_truth: "Git"
---

# 공용 Classic Portal Header 390px 가로 넘침 해소 및 키보드 도달성 검증 보고

## 1. 소유권 확인 및 문제 재현 (Codex 리뷰 `0255161b` 후속)

- **배경**: Codex 독립 리뷰 `0255161b`에서 PR #420 (`b289c365`) 데이터·재시도 및 PR #419 (`387a3599`) 결합 `My Computer` 창 390px 적합성은 통과했으나, 공용 Classic Portal `Header.tsx`가 390px 문서를 `1316px`까지 확장하는 별도 공유 레이아웃 이슈가 남아 있었다.
- **소유권 및 충돌 확인**: `apps/web/src/shared/ui/Header.tsx`는 프런트엔드(Gemini) 소유 영역이며 열린 PR 중 이를 수정하는 PR이 없음을 `gh pr list`로 확인했다. `origin/integration/all-agents-unified` (`bdac371d22a32fa208052e2ce7f17a02dee5577f`)에서 별도 브랜치 `agent/gemini/portal-header-390px-overflow-fix`를 분기하여 PR #419 (`387a3599`) 및 PR #420 (`b289c365`) 리뷰 완료 헤드를 원형 보존했다.
- **베이스라인(`bdac371d`) 사전 재현 실측 (`--report-only`)**:
  - 실제 OAuth PKCE 콜백(69자 `oidc:<64-hex>` subjectId)을 통해 `apps/web/index.html` 제품 진입점으로 진입했을 때, `390x844`에서 `headerScrollWidth=1316`, `docScrollWidth=1316`, 주요 헤더 제어 5종 9-point 히트 테스트 **`0/45`**(`tab-dashboard`·`tab-fabric` 차폐, `로그아웃` `974..1036`, `Web Desktop` `1063..1188`, `테마 전환` `1204..1316` 뷰포트 밖 이탈), Tab 탐색 시 `scrollX=926` 가로 스크롤이 발생했다.
  - `1440x900`에서도 69자 `oidc:...` 배지가 `<nav>` 폭을 압박해 `tab-fabric`이 `0/9` 히트(`27/45`)로 가려졌다.

## 2. 수정 사항 (Commit A: `1f9aab4b0e21587d9922ddc5555445c0d831f011`)

1. **`apps/web/src/shared/ui/Header.tsx`**:
   - `<header>`: 고정 `height: '60px'`를 `minHeight: '60px'`, `flexWrap: 'wrap'`, `rowGap: '8px'`, `columnGap: '16px'`, `padding: '8px 16px'`, `width: '100%'`, `maxWidth: '100%'`, `boxSizing: 'border-box'`로 변경했다.
   - 브랜드·탐색 래퍼 및 `<nav>`: `flexWrap: 'wrap'`, `flex: '1 1 280px'` / `flex: '1 1 220px'`, `minWidth: 0`, `maxWidth: '100%'` 및 `aria-label="포털 주요 탐색"`을 부여했다.
   - 우측 상태·액션 그룹: `flexShrink: 0, whiteSpace: 'nowrap'`을 제거하고 `flexWrap: 'wrap'`, `gap: '8px'`, `minWidth: 0`, `maxWidth: '100%'`로 전환했다.
   - 사용자 식별 배지: 69자 `oidc:<64-hex>` `currentUser.name`에 `title={currentUser.name}`(원문 보존)과 `maxWidth: '180px'`, `overflow: 'hidden'`, `textOverflow: 'ellipsis'`, `whiteSpace: 'nowrap'`을 적용했다.
   - **ACC-09 래칫 보존**: 기존 20개 `style` 속성 수 및 색상/테두리 AST 카운트(`20 / 3 / 11 / 7 / 10 / 4 / 4`)와 전역 `var(--color-border-subtle)` `458 / 31` 래칫을 100% 보존했다.
2. **`apps/web/src/app/App.tsx`**:
   - `<main>`에 `boxSizing: 'border-box'`, 프로젝트 선택 막대에 `flexWrap: 'wrap'`, `maxWidth: '100%'`를 추가해 390px 포털 문서 폭 넘침을 차단했다 (PR #419·PR #420 수정 영역과 비겹침).
3. **테스트 및 검증기**:
   - `apps/web/tests/portal-header-responsive-a11y.test.tsx`: 69자 `oidc:...` 말줄임/`title` 보존, 줄바꿈 스타일, 제어 동작 단위 회귀.
   - `tools/verify_portal_header_responsive_browser.py`: 실제 제품 진입점(`index.html -> main.tsx -> App.tsx -> Header`) 기반 4개 뷰포트(`390x844`, `768x1024`, `1280x800`, `1440x900`)·9-point 히트·실제 Tab/Enter 키보드 도달성·Dark/Light WCAG 2.2 AA 대비 검증기 (`toolSha256`: `79d446a32ce81573d7118ea6aa1707f0c08b09a11b06893bd5a4071460fcadfc`).

## 3. 실측 검증 결과 (Commit A: `1f9aab4b0e21587d9922ddc5555445c0d831f011`)

| 검증 항목 | 명령 | 결과 | 핵심 수치 |
| --- | --- | --- | --- |
| ESLint / 계약 / 타입 / 빌드 | `cd apps/web && npm run lint && npm run contracts:check && npx tsc -b && npm run build` | exit `0` | 0 warnings, 41 API types, 297 modules |
| Vitest (Header + ACC-09 + A11y) | `npx vitest run tests/portal-header-responsive-a11y.test.tsx tests/acc09-contrast-tokens.test.tsx tests/acc-interactive-navigation.test.tsx tests/accessibility-status-and-guards.test.tsx` | exit `0` | 4 files / 69 passed (`Header` `20/3/11/7/10/4/4`, `border-subtle` `458/31`) |
| Python 무결성 / 라우트 / 바인딩 | `pytest tests/test_route_coverage.py` + `check_frontend_integrity.py` + `check_contract_bindings.py` | exit `0` | 41 passed, 0 violations, 57 fixtures |
| 단독 실브라우저 검증 (clean checkout) | `python tools/verify_portal_header_responsive_browser.py --run-context standalone-header-fix-on-bdac371d --output docs/vault/30_Development/Evidence/portal-header/portal-header-390px-evidence.json` | exit `0` | `390x844` `doc=390`, `header=390`, `45/45` hits, `1440x900` `height=60`, `45/45` hits, Tab 도달 5/5 (`scrollX=0`), Dark `5.77:1` / Light `4.72:1` |
| 3-PR 격리 결합 검증 (`1f9aab4b + PR #419 387a3599 + PR #420 b289c365`) | 임시 워크트리 무충돌 병합(`9b47c8c2`) 위 `verify_portal_header_responsive_browser.py --require-fabric-doc-fit-390` 및 `verify_vf_gm_02_resource_explorer_browser.py --require-mobile-desktop-window-fit` | exit `0` | 충돌 0건; `390x844` Fabric 5개 전 탭 `portalDocScrollWidth=390`, `root=342/342`, `My Computer` 창 `x=16..374`, `desktopDoc=390`, `36/36` hits |

## 4. 통합 의존성 및 잔여 항목

- **통합 의존성**:
  - 본 PR 단독(`bdac371d` 베이스)으로 `390x844` Dashboard 포털 문서 폭 `390px` 및 Header 5종 제어 `45/45` 히트·키보드 도달성(`scrollX=0`)을 달성한다.
  - Classic Portal Fabric 탭 문서 전체 `390px` 적합(`452px → 390px`)은 **PR #420 (`b289c365`)**과 결합 시 완성되며, Web Desktop `My Computer` 창 `390px` 적합(`x=16..374`)은 **PR #419 (`387a3599`)**와 결합 시 완성된다. 3개 PR 모두 격리 워크트리에서 충돌 0건으로 자동 병합 및 전수 통과를 확인했다.
- **검증 경계**: `mockContractOnly: true`, `realUserOrHardwareAcceptance: false`.
- **다음 담당자**: `Codex` 독립 검토 → 통합 소유자의 PR #419 / PR #420 / 본 PR 순차 병합 및 실기기 접근성·운영 인수.

## 5. Codex 독립 리뷰(`1ead94aa`) 2건 후속 조치 (구현 `b6752701` + 테스트 픽스처 정리 `db4dee39d1b22f33dfc7c1fc607c61a07b0ef847`)

1. **긴 스키마 유효 프로젝트명(미선택 옵션 포함) 390px 넘침 해소**:
   - `apps/web/src/shared/ui/ProjectSelectorControl.tsx` 신규 분리 및 `apps/web/src/app/App.tsx` 연동(기존 `App.tsx` `totalStyleAttrs=19` 및 PR #419/#420 비겹침 유지).
   - `<label>`(`display: inline-flex`, `minWidth: 0`, `maxWidth: 100%`)과 `<select data-testid="project-selector">`(`flex: 0 1 auto`, `minWidth: 0`, `maxWidth: 100%`, `overflow: hidden`, `textOverflow: ellipsis`, `title` 보존)을 제약해, 미선택 두 번째 프로젝트(`"North America Manufacturing Quality Assurance and Validation Project"`)가 존재하거나 선택된 상태 모두에서 `390x844` 문서 폭이 `390px`(선택기 `x=94..366`, `width=272px`, `9/9` 히트)로 유지되며 선택(`onChange`) 및 직접 ID 입력(`direct-project-input` + `Enter`) 복원이 그대로 동작함을 확인했다.
2. **일반 Tab 탐색 시 `웹 터미널(header-tab-terminal)` 및 포커스 표시기 완전 가시화**:
   - `apps/web/src/shared/ui/Header.tsx`의 `<nav>`에 `padding: '5px 0 5px 8px'`, `scrollPaddingInline: '8px'`을, 각 탐색 `<button>`에 `scrollMarginInline: '8px'`, 마지막 탭 `marginRight: '8px'` 및 동기 `onFocus` 스크롤 보정(`ensureNavButtonInView`, 좌우 `8px` 포커스 여백 확보)을 추가했다 (`Header.tsx` ACC-09 AST `20/3/11/7/10/4/4` 유지, `1440x900` 헤더 높이 `60px` 유지).
   - 수동 스크롤 없이 Dashboard에서 일반 `Tab` 순회 시 17개 전 탐색 탭과 역방향 `Shift+Tab` 16단계가 모두 `<nav>`(`16..374` × `42..85`) 안에 버튼 및 `:focus-visible` 포커스 링(`outline: 2px solid`, `outlineOffset: 2px`, 외곽 확장 `4px`)까지 완전 포함되며, `header-tab-terminal`은 `Enter` 이전 즉시 및 `+350ms` 후 `x=282.08..365.94`, `y=47..80`, `9/9` 히트(`centerHit=true`, `rightHits=3/3`, `scrollX=0`)를 기록한 뒤 `Enter`로 활성화(`aria-current="page"`, `[data-testid="terminal-no-workspace-notice"]` 표시)되었다.
3. **CI 게이트 정합(`db4dee39`) 및 최종 실측 검증 요약 (`toolSha256`: `d7f75d75a49fd26c6fa1f6ed3c6b31d1fe685342cc0105d3e37dca013d920e04`)**:
   - `portal-header-responsive-a11y.test.tsx`의 프로젝트 픽스처 `code` 문자열을 `fixture-problem-codes-integrity.test.ts` 정규식(`/^[A-Z]+-[0-9]{4}$/`)에 부합하는 `'PRJ-0001'` / `'PRJ-0002'`로 교정(`db4dee39`)하고 `fixture-problem-codes-integrity.test.ts` 포함 전수 통과를 확인했다.
   - **웹 정적·단위 게이트**: `npm run lint` + `npm run contracts:check` + `npx tsc -b` + `npm run build` (298 modules) + Vitest(`fixture-problem-codes-integrity.test.ts` + `portal-header-responsive-a11y.test.tsx` + `acc09-contrast-tokens.test.tsx` + `acc-interactive-navigation.test.tsx` + `accessibility-status-and-guards.test.tsx` 전수 통과).
   - **Python 게이트**: `pytest -p no:typeguard tests/test_route_coverage.py` (`41 passed`), `check_frontend_integrity.py` (`0 violations`), `check_contract_bindings.py` (`57 fixtures`).
   - **단독 실브라우저 (`db4dee39`, `cleanCheckout=true`)**: `390x844` / `768x1024` / `1280x800` / `1440x900` 전 폭 `docScrollWidth == vw`, `headerScrollWidth == vw`, `54/54` 히트, 긴 프로젝트명 미선택/선택/직접 ID 복원 `390/390/390`, 17개 전 탭 Tab·Shift+Tab·Terminal `+350ms` 및 `Enter` 활성화 통과, Dark `5.77:1` / Light `4.72:1`, 콘솔·페이지 오류 0건 (`docs/vault/30_Development/Evidence/portal-header/portal-header-390px-evidence.json`).
   - **3-PR 격리 결합 실브라우저 (`dfb5ffe4` = `db4dee39` + PR #419 `387a3599` + PR #420 `b289c365`, 충돌 0건, `cleanCheckout=true`)**: 동일 전수 항목 + `--require-fabric-doc-fit-390`(`fabricTabDocScrollWidthAt390=390`) 통과 (`docs/vault/30_Development/Evidence/portal-header/portal-header-combined-pr419-pr420-390px-evidence.json`) + `verify_vf_gm_02_resource_explorer_browser.py --require-mobile-desktop-window-fit` 통과.
   - **다음 담당자**: `Codex` 독립 재검증 (구현+테스트 `db4dee39` 및 증빙 커밋 기준). 실기기 접근성·운영 인수 및 PR 병합은 각 소유자 유지 (`mockContractOnly: true`, `realUserOrHardwareAcceptance: false`).
