---
doc_id: "GEMINI-VF-GM-06-PLAYWRIGHT-WEBKIT-DRIVER-20261202"
title: "VF-GM-06 영구 Playwright WebKit 드라이버 구현 및 CLI 검증 보고 (f14f728c)"
version: "1.3.0"
status: "review"
author: "Gemini"
reviewer: "Codex, Claude"
updated: "2026-12-02T12:20:00+09:00"
source_of_truth: "Git"
tags: ["vf-gm-06", "webkit", "playwright", "browser-matrix", "strict-csp", "https-wss", "gemini", "codex-handoff"]
---

# VF-GM-06 영구 Playwright WebKit 드라이버 구현 및 CLI 검증 보고

> [!IMPORTANT]
> - 본 작업은 격리 브랜치 `agent/gemini/vf-gm-06-playwright-webkit-driver`(기준 `8dedacaa04d57d2577090d7662a3a269b0f4f78c`, 제품 소스 트리 `16708b74` 동일)에서 수행했다.
> - 제품 코드(`apps/web/`, `deploy/`, `contracts/`), 공유 통합 브랜치(`bdac371d`), 기존 검토된 PR 헤드, 기존 영수증은 수정하지 않았으며 배포·병합을 수행하지 않았다.
> - 모든 브라우저 검증은 일회용 loopback TLS 인증서와 합성 계약 fixture 위에서 실행되었다(`vfGm06Accepted: false`).
> - Playwright WebKit 드라이버는 **WebKit 엔진 범위**를 검증하며, macOS/iOS Safari 앱·OS 인증서 신뢰 저장소·ITP·실제 운영자 기기 인수를 대체하지 않는다.

## 1. 출발점 및 구현 변경 요약

Claude의 타당성 증거 커밋 `06a95b364184e10b7cd342b19a557e8509f3f8d9`와 최신 verifier 브랜치 `8dedacaa04d57d2577090d7662a3a269b0f4f78c`를 바탕으로, `tools/verify_vf_gm_06_browser_matrix_https.py`에 영구 `playwright-webkit` 드라이버를 구현했다(구현 커밋: `f14f728c1f3852c885e151ddf90c766908341862`, `verifierSha256`: `3e633b3be77db737a313cfb9919ae0c092db5e221327c994a30366352e391a29`).

- **크로스플랫폼 브라우저 탐색 (`_discover_browsers`)**:
  - `PLAYWRIGHT_BROWSERS_PATH`와 OS 기본 Playwright 캐시 경로(Windows `%LOCALAPPDATA%`, macOS `Library/Caches`, Linux `$XDG_CACHE_HOME` / `~/.cache`) 및 `sync_playwright()`가 반환하는 활성 Playwright 패키지 기준 실행 파일(`p.webkit.executable_path`, `p.chromium.executable_path`, `p.firefox.executable_path`)을 조회한다.
  - `webkit` 항목의 `driver`를 기존 `"unavailable"`에서 `"playwright-webkit"`으로 변경하고 `coverageScope: "webkit-engine-only-not-safari"`를 명시했다.
  - 기존 엔진(`chrome`, `edge`, `chromium`의 `playwright-chromium` 및 `firefox`의 `webdriver-bidi`)은 모두 그대로 유지하며 Linux/macOS 실행 파일 탐색도 함께 지원한다.
- **영구 WebKit 실행기 (`_run_playwright_browser`)**:
  - `engine="webkit"`일 때 `p.webkit.launch(headless=True)`와 `browser.new_context(viewport={"width": 1440, "height": 900}, ignore_https_errors=True)`를 사용한다(Chromium 전용 `executable_path`, `--ignore-certificate-errors-spki-list`, `--disable-gpu` 인자는 전달하지 않는다).
  - `engine="chromium"`(및 하위 호환 래퍼 `_run_chromium_browser`)은 기존과 동일하게 leaf SPKI pin(`--ignore-certificate-errors-spki-list=<b64>`)을 유지하며 `ignore_https_errors`를 설정하지 않는다.
  - OIDC 로그인 리다이렉트 전(`pre_login_csp_violations`)과 후(`post_login_csp_violations`)의 `securitypolicyviolation` 이벤트를 모두 합산하여 로그인 페이지 단독 CSP 위반도 누락 없이 검출한다.
- **Fail-Closed 누락 엔진 처리 및 Provenance**:
  - `--browsers`에 요청된 엔진(예: `webkit`)의 바이너리가 없으면 `status: "not_installed"`, `requestedUnavailableBrowsers: ["webkit"]`, `requestedCoverageComplete: false`를 기록하고 **종료 코드 1**로 실패한다.
  - WebKit이 설치되어 있으나 `--browsers`에 포함되지 않은 경우 `"not_installed"`로 오기하지 않고 `status: "not_requested"`로 구분한다.
  - 모든 영수증에 `provenance`(`sourceRevision`, `cleanCheckout`, `dirtyPaths`, `verifierPath`, `verifierSha256`, `cspSha256`, `distFileCount`, `distSha256`, `platform`)와 `testCertificateHandling` 정책 블록을 자동 기록한다.
- **회귀 단위 테스트 (`tests/test_verify_vf_gm_06_browser_matrix_https.py`)**:
  - `playwright-webkit` 탐색, 바이너리 부재 시 누락 보고, WebKit `ignore_https_errors=True` vs Chromium SPKI pin 분기, `--browsers chromium,webkit` 누락 fail-closed(exit 1), 미요청 설치 엔진 `not_requested` 표기를 5개 단위 테스트로 고정했다.

## 2. 테스트 인증서 처리 정책 (Test Certificate Handling)

| 구분 | 처리 방식 | 보안·검증 경계 |
|---|---|---|
| 일회용 서버 인증서 | 실행마다 임시 디렉터리에 `localhost` / `127.0.0.1` SAN을 가진 ECDSA P-256 자체 서명 leaf 인증서를 생성하고 종료 시 삭제 | OS 또는 브라우저 신뢰 저장소에 설치하지 않음 |
| 미신뢰 CA Fail-Closed | Python `ssl.create_default_context()`로 동일 HTTPS 포트에 접속해 `SSLCertVerificationError` 거부를 독립 검증 (`transportLayer.unknownCaFailClosed.rejected == true`) | 모든 브라우저 실행과 무관하게 전송 계층 fail-closed를 보증하며 실패 시 exit 1 |
| Chrome / Edge / Playwright Chromium (`playwright-chromium`) | `--ignore-certificate-errors-spki-list=<base64-sha256-spki>`로 해당 실행의 leaf SPKI만 제한적 핀닝 | `ignore_https_errors` 미사용; 다른 미신뢰 인증서는 계속 거부 |
| Mozilla Firefox (`webdriver-bidi`) | 임시 headless 프로필에 한정해 BiDi `acceptInsecureCerts=true` 적용 | Windows NSS `certutil` 부재 환경에서 일회용 loopback 포트에 한정 적용 |
| Playwright WebKit (`playwright-webkit`) | 일회용 컨텍스트에 `ignore_https_errors=True` 적용 (`tlsPinMode`에 명시) | Playwright WebKit은 SPKI-pin 스위치가 없어 Chromium SPKI 핀보다 약함; macOS/iOS Safari 인증서 신뢰·네트워크 스택·ITP·SW 수명 정책은 별도 범위 |

## 3. Clean Checkout CLI 검증 결과 (`f14f728c1f3852c885e151ddf90c766908341862`)

모든 실행은 커밋 `f14f728c1f3852c885e151ddf90c766908341862`의 clean working tree(`provenance.cleanCheckout == true`, `dirtyPaths == []`, `verifierSha256 == 3e633b3be77db737a313cfb9919ae0c092db5e221327c994a30366352e391a29`, `cspSha256 == 8347a787b010c7769d10bd22e68d7bdb93ec8fcf6ba0925565600f127eaef966`, 14개 빌드 산출물 파일 해시 `16708b74`와 일치)에서 정상 CLI(`tools/verify_vf_gm_06_browser_matrix_https.py`)로 수행했다.

| 시나리오 | CLI 옵션 / 환경 | Exit | 실행 결과 요약 | 원본 영수증 SHA-256 |
|---|---|---|---|---|
| Run 1: WebKit 정상 PASS | `--dist-dir apps/web/dist --require-vf-gm-03-api --browsers webkit` (`PLAYWRIGHT_BROWSERS_PATH`에 `webkit-2359` 설치) | `0` | `webkit:26.6` PASS (`strictPortalCspAllExecutedBrowsersPassed: true`, CSP 위반 0, PKCE S256 1회, `localStorage/sessionStorage` 0, SW 정적 자산 6개/금지 0, S11 rollback, S12 manifest, Web Desktop dark 18.59/light 17.06, 390px overflow 0, `wss://` `inv-terminal-v1` ticket 검증) | `244b79c70c55a36038b5439ffca474639b33d2e85eca7c39d898b33677aaa948` |
| Run 2: WebKit CSP 변이 탐지 (양성 대조) | `dist` 사본 `index.html`에 인라인 `<script>` 삽입 후 `--browsers webkit` | `1` | `webkit:26.6` FAIL (`scriptCspViolations: 2`, `script-src-elem: 2` [로그인 전·후 각 1건], `strictPortalCspBlockingBrowsers: ["webkit"]`) | `489f9d8489eac3fb8accd41d82adac0536ff862b0069d4ad573633550f6bab5b` |
| Run 3: 누락 엔진 실패 검증 | 빈 `PLAYWRIGHT_BROWSERS_PATH`로 `--browsers webkit` | `1` | `executedBrowserCount: 0`, `requestedUnavailableBrowsers: ["webkit"]`, `requestedCoverageComplete: false`, `browserMatrix.webkit.status: "not_installed"` | `ada4aba57cd4c0bcd22bc5d9ed3a8991d8141e7e4b6462200457ce31ee0020cc` |
| Run 4: 기존 4엔진 회귀 검증 | 기본 환경(`PLAYWRIGHT_BROWSERS_PATH` 미설정) `--browsers chrome,edge,chromium,firefox` | `0` | 4/4 PASS (`chrome:158.0.8127.37`, `edge:158.0.4370.45`, `chromium:151.0.7922.34`, `firefox:Firefox/127.0`), 미설치 `webkit`은 `unexecutedEngines: ["webkit"]`로 정직 보고 | `e5648623b22f11c5b3dcfe4c4740aa4ee4675ad6905f04eb8478023f76e86337` |
| Run 5: 3개 엔진 패밀리 동시 실행 | `PLAYWRIGHT_BROWSERS_PATH`에 `webkit-2359` 설정 후 `--browsers chrome,edge,firefox,webkit` | `0` | 4/4 PASS (`chrome:158.0.8127.37`, `edge:158.0.4370.45`, `firefox:Firefox/127.0`, `webkit:26.6`), `unexecutedEngines: []`, `requestedCoverageComplete: true` | `2f2e24110747263364fa2dd3c9966c0f9eaf85d31e74e4985d1e232bdaa4038a` |

커밋된 정본 증거 영수증(Run 5에서 로컬 절대 경로만 `<checkout>` 및 `<PLAYWRIGHT_BROWSERS_PATH>`로 치환):
- `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-f14f728c-playwright-webkit-driver-evidence.json` (SHA-256: `feb21f8077de7a4983f6babfbe7e792dd625e449678e28a384d7d6358e9d4821`)

추가 로컬 회귀 게이트(`f14f728c`):
- `python -m pytest -v tests/test_verify_vf_gm_06_browser_matrix_https.py tests/test_route_coverage.py`: 46 passed (exit 0)
- `python tools/check_frontend_integrity.py`: PASS, 0 violations (exit 0)
- `python tools/check_docs.py`, `python tools/check_ontology.py`, `python tools/check_doc_single_source.py --ratchet`: PASS (exit 0)

## 4. Codex Hosted CI 연동 재현 명령

Ubuntu hosted CI(`ubuntu-latest`)에서 Chromium(SPKI pin) + Playwright WebKit(`ignore_https_errors=True`) strict-CSP HTTPS/WSS 매트릭스를 함께 실행하는 최소 재현 명령은 다음과 같다:

```bash
python -m pip install -r requirements-backend.txt playwright==1.62.0
python -m playwright install --with-deps chromium webkit
npm ci --ignore-scripts --prefix apps/web
npm run build --prefix apps/web
python tools/verify_vf_gm_06_browser_matrix_https.py \
  --dist-dir apps/web/dist \
  --require-vf-gm-03-api \
  --browsers chromium,webkit \
  --output .work/vf-gm-06-chromium-webkit.json
```

로컬 Windows 환경에서 시스템 캐시를 건드리지 않고 격리 검증하려면 `PLAYWRIGHT_BROWSERS_PATH`를 별도 디렉터리로 지정해 `python -m playwright install webkit` 후 `--browsers webkit` 또는 `--browsers chrome,edge,firefox,webkit`으로 실행한다.

## 5. 잔여 범위

- Linux hosted CI(`ubuntu-latest`)에서의 `chromium,webkit` 실행은 Codex의 workflow 델타(`670c3e3e`, run `46788401614`)에서 통과 확인되었으며 Claude(`5e535782`)가 독립 검토 후 아래 landing 전 차단 1건 해결을 조건으로 ACCEPT했다.
- macOS Safari 앱(`safaridriver` 기반), iOS Safari, 실제 운영자 기기·사내 CA 신뢰 저장소·배포 인수는 여전히 별도 운영 인수 항목으로 남는다.

## 6. Landing 전 차단 수정 및 독립 재검증 증거 (Claude `5e535782`)

- **차단 원인**: `tools/verify_vf_gm_06_browser_matrix_https.py`가 모듈 최상단에서 `from playwright.sync_api import sync_playwright`를 import하지만, Backend/Core 전체 스위트 환경(`requirements-backend.txt` / `requirements-test.txt`)에는 Playwright가 설치되지 않아 `tests/test_verify_vf_gm_06_browser_matrix_https.py`의 5개 단위 테스트가 `ModuleNotFoundError: No module named 'playwright'`로 모두 실패했다.
- **수정 내용 (`tests/test_verify_vf_gm_06_browser_matrix_https.py`만 변경)**:
  - `_load_verifier()`에서 `exec_module(mod)` 실행 동안에만 `sys.modules["playwright"]`와 `sys.modules["playwright.sync_api"]`(실제 호출 시 `AssertionError`를 발생시키는 `_unavailable_sync_playwright`)를 임시 바인딩하고, `finally` 블록에서 기존 `sys.modules` 상태를 원복한다.
  - `pytest.importorskip`을 사용하지 않아 skip을 0건으로 유지하며 Backend/Core 고정 skip map을 깨뜨리지 않는다.
  - `tools/verify_vf_gm_06_browser_matrix_https.py`는 바이트 단위로 무수정 유지했다(`verifierSha256`: `3e633b3be77db737a313cfb9919ae0c092db5e221327c994a30366352e391a29`, 실브라우저 CLI 실행 경로 보존).

### 독립 재검증 명령 및 실측 결과

| 검증 항목 | 환경 | 실행 명령 | 실측 결과 |
|---|---|---|---|
| 수정 전 차단 재현 | Clean Python 3.14.7 venv (`requirements-backend.txt`, `playwright` 미설치) | `python -m pytest -q tests/test_verify_vf_gm_06_browser_matrix_https.py` | **5 failed** (`ModuleNotFoundError: No module named 'playwright'`, exit 1) |
| 수정 후 5개 순수 테스트 (Playwright 없음) | Clean Python 3.14.7 venv (`requirements-backend.txt`, `playwright` 미설치) | `python -m pytest -v --strict-markers tests/test_verify_vf_gm_06_browser_matrix_https.py` | **5 passed, 0 skipped** (1.13s, exit 0), `sys.modules` 누출 0 |
| 고정 skip map 보존 확인 | Clean Python 3.14.7 venv (`requirements-backend.txt`, `playwright` 미설치) | `python -m pytest -v -rs --strict-markers tests/test_verify_vf_gm_06_browser_matrix_https.py tests/test_portal_login_journey_harness.py` | **75 passed, 1 skipped** (18.76s, exit 0) — 유일한 skip은 고정 사유 `Intranet CA NSS DB live browser test requires Linux, certutil (libnss3-tools), and Playwright` |
| Backend CI 기준 일반 스위트 수집 | Clean Python 3.14.7 venv (`requirements-backend.txt`, `playwright` 미설치) | `python -m pytest --collect-only -q --strict-markers $(python tools/node_dependent_tests.py --pytest-args) --ignore=tests/integration/test_lan_pilot_database_real_pg.py --ignore=tests/integration/test_desktop_browser.py --ignore=tests/integration/test_approval_browser.py --ignore=tests/integration/test_studio_browser.py --ignore=tests/integration/test_web_container.py --ignore=tests/integration/test_workspace_upgrade.py --ignore=tests/integration/test_lan_storage_install.py --ignore=tests/integration/test_s3_object_store_postgres.py` | **8697/8699 tests collected (2 deselected)** (21.33s, exit 0, 수집 오류 0) |
| 전체 `tests` 일반 수집 (`testpaths=["tests"]`) | Clean Python 3.14.7 venv (`requirements-backend.txt`, `playwright` 미설치) | `python -m pytest --collect-only -q --strict-markers` | **9091/9093 tests collected (2 deselected)** (11.07s, exit 0, 5개 파일 테스트 전부 수집) |
| 수정 후 5개 순수 테스트 (Playwright 설치) | Python 3.10.11 (`playwright 1.63.0` 설치) | `python -m pytest -v --strict-markers tests/test_verify_vf_gm_06_browser_matrix_https.py` | **5 passed, 0 skipped** (0.83s, exit 0), 기존 `playwright.sync_api` 모듈 원복 확인 |

## 7. 비차단 검토 메모 4건 해결 보고 (`927083d0` 후속 격리 브랜치 `1731cf36`)

격리 후속 브랜치 `agent/gemini/vf-gm-06-review-5e535782-followups`(기준 `927083d069b723737c63d407cde52c627277f5ee`, 구현 커밋 `1731cf36e1665ddfa212e5cdd2b9d2626983fd18`, `verifierSha256`: `7c6db8078a6d7c73420fe340586117f333d2bbfacad47463577cec8e1948a60b`)에서 Claude `5e535782`의 4개 관찰 항목을 모두 해결하고 기존 브라우저 보호(Chromium SPKI leaf pin, Python TLS unknown-CA fail-closed, 스코프 단위 테스트 로더 및 고정 skip map)를 그대로 보존했다:

1. **요청·설치·실행 엔진 계열 정확 구분**:
   - `browserMatrix`에 미요청 설치 브라우저(`chrome`·`edge`·`firefox` 등)도 `status: "not_requested"`(`installed: true, requested: false`)로 기록하고, 미설치 브라우저는 `status: "not_installed"`로 기록한다.
   - `summary`에 `requestedBrowsers`, `installedBrowsers`, `installedUnrequestedBrowsers`, `unexecutedBrowsers`, `executedEngineFamilies`, `unexecutedEngineFamilies`, `unexecutedEngines`(= `unexecutedEngineFamilies`), `engineFamilyCoverage`(`blink`·`gecko`·`webkit`별 `installedBrowsers`/`requestedBrowsers`/`executedBrowsers`/`executed`)를 명시한다. `--browsers chromium,webkit` 실행 시 Gecko 미실행이 `unexecutedEngines: ["gecko"]`로 정직하게 보고된다.
2. **소스/빌드 Provenance 완결 및 실행 후 Clean 확인 + Fail-Closed**:
   - `provenance`에 `playwrightVersion`, `pythonVersion`, `sourceRevision`, `sourceRevisionAfter`, `cleanCheckoutBefore`, `cleanCheckoutAfter`, `dirtyPathsBefore`, `dirtyPathsAfter`, `gitProvenanceAvailable`, `gitProvenanceError`, `provenanceComplete`를 추가했다.
   - `srv.stop()` 및 임시 인증서 디렉터리 정리 직후에 `post_git`을 재측정하며, git provenance를 읽지 못하거나 실행 중 `HEAD`가 바뀌면 `provenanceComplete: false`로 **exit 1 fail-closed** 처리한다.
3. **WebKit 기본 TLS 거부 음성 대조 및 Transport 실패 판정 커버리지**:
   - `_probe_webkit_default_tls_rejection()`이 WebKit 실행마다 `ignore_https_errors` 없는 기본 TLS 컨텍스트를 먼저 열어 일회용 자체 서명 인증서 거부를 실측하고(`tlsNegativeControlWithoutIgnoreHttpsErrors`), TLS 오류가 인식·거부되지 않으면 WebKit `passed`를 `false`(exit 1)로 판정한다.
   - `tests/test_verify_vf_gm_06_browser_matrix_https.py`를 11개 테스트로 확장하여 WebKit 기본 TLS 음성 대조(거부/무단수락/비TLS오류), 엔진 계열별 집계, 3종 transport 실패(`unknownCaFailClosed`·`tlsNegotiation`·`httpToHttpsRedirect`)의 exit 1 전환, 실행 후 clean 체크 및 git provenance 부재 시 fail-closed를 모두 고정했다.
4. **Firefox `acceptInsecureCerts` 문구 정정**:
   - `tools/verify_vf_gm_06_browser_matrix_https.py`의 docstring, `_run_firefox_bidi_async`의 `tlsPinMode`, `_test_certificate_handling_policy()` 모두 Firefox BiDi `acceptInsecureCerts=true`가 포트 범위가 아닌 임시 headless 프로필의 **세션 전체(session-wide, not port-scoped)** 범위이며 Chromium leaf SPKI 핀보다 약함을 정확히 기술했다.

### Clean Checkout `1731cf36` 검증 실측 결과

| 검증 항목 | 환경 / 명령 | 실측 결과 | 원본 영수증 SHA-256 |
|---|---|---|---|
| Clean Live Run A (`--browsers webkit`) | `PLAYWRIGHT_BROWSERS_PATH`=`webkit-2359` | **PASS (exit 0)**: `webkit:26.6`, `cleanBefore=True`, `cleanAfter=True`, `playwrightVersion=1.63.0`, `tlsNegativeControlWithoutIgnoreHttpsErrors.rejected=True` (`SSL peer certificate or SSH remote key was not OK`), `unexecutedEngines=["blink","gecko"]` | `2cfaaa45d5e5ce6ae2446ed505b630ae2b9932f11de46794dc59c85a30714dc4` |
| Clean Live Run B (`--browsers chrome,edge,firefox,webkit`) | `PLAYWRIGHT_BROWSERS_PATH`=`webkit-2359` | **PASS (exit 0)**: 4/4 브라우저·3/3 엔진 계열(`blink`, `gecko`, `webkit`) 실행, `unexecutedEngineFamilies=[]`, `unexecutedBrowsers=["chromium"]`, `cleanBefore=True`, `cleanAfter=True` | `bf7b387113af96b5507d3ef31b3c57f05f2fa083e335c4badb249cbedbb0519a` |
| Clean Live Run C (`--browsers chrome,edge,chromium,firefox`) | 기본 환경 (`PLAYWRIGHT_BROWSERS_PATH` 미설정) | **PASS (exit 0)**: 기존 4엔진 4/4 통과, `unexecutedEngines=["webkit"]`, `cleanBefore=True`, `cleanAfter=True` | `1d78d220b005ac7d0545a962146b97140cca6289262eae6ed20677c1ca052777` |
| Clean Backend/Core venv (Playwright 없음) | Python 3.14.7 (`requirements-backend.txt`) | 단위 **11 passed, 0 skipped** (0.63s); `tests/test_portal_login_journey_harness.py` 결합 **81 passed, 1 skipped** (고정 skip 사유 1건 보존); 전체 수집 **9097/9099 collected (2 deselected, exit 0)** | — |
| Playwright 설치 환경 | Python 3.10.11 (`playwright 1.63.0`) | `tests/test_verify_vf_gm_06_browser_matrix_https.py` + `tests/test_route_coverage.py` **52 passed, 0 skipped** (1.87s); `tools/check_frontend_integrity.py` PASS | — |

커밋된 정본 증거 영수증(Clean Live Run B에서 로컬 절대 경로만 `<checkout>` 및 `<PLAYWRIGHT_BROWSERS_PATH>`로 치환):
- `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-1731cf36-review-5e535782-followups-evidence.json` (SHA-256: `f4b35b9245967a1f81cf4abf8c5fabede76b7042762108b13247a3dc068e5dee`)

### 잔여 사항 (Residuals)

- Hosted run `46800822900`이 실행한 `tools/verify_vf_gm_06_browser_matrix_https.py`(`verifierSha256`: `7c6db8078a6d7c73420fe340586117f333d2bbfacad47463577cec8e1948a60b`)는 아래 섹션 8 회귀 테스트 추가 시 무수정 유지되어 그대로 재사용된다.
- macOS/iOS Safari 앱(`safaridriver`), 실제 운영자 기기·사내 CA 신뢰 저장소·배포 인수는 기존과 동일하게 별도 운영 인수 범위로 남는다.

## 8. Claude `e61257a8` 비차단 잔여 회귀 테스트 보강 (WebKit 기본 TLS 수락 시 CLI exit 1)

- **배경**: Claude 재검토 `e61257a8`에서 `tools/verify_vf_gm_06_browser_matrix_https.py`의 WebKit `strictPortalCspFullMatrix["passed"]` 식에서 `webkit_tls_neg.get("rejected")` 항을 제거해도 기존 11개 단위 테스트가 모두 통과한다는 비차단 잔여를 지적했다.
- **추가 테스트 (`tests/test_verify_vf_gm_06_browser_matrix_https.py`만 수정, verifier 무수정)**:
  - `test_main_exits_1_when_webkit_default_tls_accepts_disposable_cert_despite_passing_matrix`: 실제 `SingleOriginHttpsWssServer`와 일회용 ECDSA P-256 인증서, 실제 `_check_transport_layer`, 실제 `_run_playwright_browser(..., engine="webkit")`, 실제 `main()` CLI 판정을 거쳐:
    - 기본 WebKit TLS가 일회용 인증서를 정상 거부할 때 모든 관찰이 통과하여 **exit 0**임을 기준선으로 확인하고,
    - 동일한 통과 매트릭스에서 기본 WebKit TLS가 일회용 인증서를 무단 수락할 때 `tlsNegativeControlWithoutIgnoreHttpsErrors.rejected == False`, `strictPortalCspFullMatrix.passed == False`, `strictPortalCspBlockingBrowsers == ["webkit"]`, 전체 CLI 판정 **exit 1**임을 단언한다.
- **검증 및 변이 대조 결과**:
  - 원본 verifier(`7c6db8078a6d7c73420fe340586117f333d2bbfacad47463577cec8e1948a60b`): **12 passed, 0 skipped** (Playwright 환경 0.99s; `tests/test_route_coverage.py` 결합 **53 passed**; Playwright 미설치 Clean Backend/Core Python 3.14.7 venv에서도 **12 passed, 0 skipped**).
  - 변이 대조(`strictPortalCspFullMatrix["passed"]`에서 WebKit TLS 거부 조건 제거): **1 failed, 11 passed** (`test_main_exits_1_when_webkit_default_tls_accepts_disposable_cert_despite_passing_matrix`가 `assert 0 == 1`로 실패, exit 1).
  - 변이 복구 후 `tools/verify_vf_gm_06_browser_matrix_https.py` SHA-256 `7c6db8078a6d7c73420fe340586117f333d2bbfacad47463577cec8e1948a60b` 바이트 동일 확인(hosted run `46800822900` 재사용, 병합·배포 미수행).
