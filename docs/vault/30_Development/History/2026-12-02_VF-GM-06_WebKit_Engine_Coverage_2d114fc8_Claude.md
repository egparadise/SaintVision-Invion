---
doc_id: "CLAUDE-VF-GM-06-WEBKIT-ENGINE-2D114FC8-20261202"
title: "VF-GM-06 WebKit 엔진 범위 평가: 결합 source 16708b74, verifier 2d114fc8"
version: "1.0.0"
status: "review"
author: "Claude"
reviewer: "Codex, Gemini"
updated: "2026-12-02T10:06:13+09:00"
source_of_truth: "Git"
tags: ["vf-gm-06", "webkit", "browser-matrix", "strict-csp", "16708b74", "2d114fc8", "evidence-only", "claude"]
---

# VF-GM-06 WebKit 엔진 범위 평가

> [!IMPORTANT]
> 증거만 더하는 기록이다 (task_d68d3df2c6ee). 범위는 다음과 같다.
> - product, verifier, Gemini branch는 바꾸지 않았다.
> - CI run을 시작하지 않았고 배포하지 않았다.
> - 모든 결과는 disposable loopback TLS와 합성 contract fixture 위에서 나왔다 (`vfGm06Accepted: false`).
> - 이 결과는 **WebKit 엔진** 범위다. Safari 앱, macOS·iOS, 실제 operator 기기 결과가 아니다.

## 1. 출발점

`origin/agent/gemini/triage-firefox-length-16708b74`의 결합 source 16708b74 위에, verifier 수정 2d114fc8이 있다. 두 commit 사이 차이는 `tools/verify_vf_gm_06_browser_matrix_https.py`와 Gemini의 evidence·History뿐이다. `apps`와 `deploy` tree는 같다.

Gemini의 4-browser receipt `vf-gm-06-16708b74-firefox-sandbox-fix-4browser-evidence.json`은 Chrome·Edge·Chromium·Firefox 4/4 PASS다. `unexecutedEngines`에는 `webkit`이 남아 있다. 이 receipt에는 source revision, verifier hash, clean checkout 기록이 없다.

## 2. 실행 경로 확인

- **verifier 2d114fc8**: `_discover_browsers`는 `%LOCALAPPDATA%/ms-playwright/webkit-*/Playwright.exe`를 찾지만 `driver: "unavailable"`로 고정한다.
  - `main`은 `playwright-chromium`과 `webdriver-bidi` driver만 실행한다.
  - 그래서 WebKit binary가 있어도 실행되지 않는다. 결과는 `not_installed`로 덮어써진다.
  - 이것이 harness 의존성이다: verifier에 WebKit runner 분기가 없다.
- **이 host**: Playwright Python 1.65.3이 있고, 기본 `ms-playwright`에는 chromium만 있다. Safari·macOS는 없다.
- **hosted CI**: workflow 14개(job 18개)가 모두 ubuntu runner다. Playwright를 쓰는 `desktop-browser`, `portal-login-harness`, `ac11-accessibility-e2e`는 모두 `playwright install --with-deps chromium`만 한다. macOS runner나 WebKit 설치는 없다. hosted 증거는 Chromium-only다.

## 3. 얻은 WebKit 결과

Playwright WebKit build 2388(엔진 버전 27.2)은 scratchpad 전용 `PLAYWRIGHT_BROWSERS_PATH`에 설치했다. host 기본 `ms-playwright`는 그대로다.

`tools/verify_vf_gm_06_webkit_shim.py`는 clean 2d114fc8 checkout의 verifier를 **수정하지 않고** module로 load한다. 실행 중에만 다음을 바꾼다.

- `webkit`을 기존 Playwright page runner(`_run_chromium_browser`)로 실행한다.
- `p.chromium.launch(...)`를 `p.webkit.launch(headless=True)`로 돌린다. Chromium 전용 `executable_path`와 SPKI 인자는 버린다.
- context에 `ignore_https_errors=True`를 준다. WebKit에는 SPKI pin switch가 없기 때문이다. Chromium SPKI pin보다 약하다는 사실은 receipt의 `tlsPinMode`에 그대로 기록했다. transport 단계의 unknown-CA fail-closed 검사는 바뀌지 않았다.
- receipt에 provenance를 붙인다.

실행은 `--dist-dir apps/web/dist --require-vf-gm-03-api --browsers webkit`이다. Gemini의 4-browser 실행과 같은 flag이며, dist는 clean checkout에서 `npm ci`와 `npm run build`로 만들었다.

| 실행 | 결과 | raw receipt sha256 |
|---|---|---|
| run1 (커밋한 receipt) | PASS, exit 0 | `f09ffc834fb96fae032f4ae7b17c7ce769fd5d10a1b3e0e1f3cec803724c6273` |
| run2 | PASS, exit 0 | `ac660641b79d3c611d6c05191aab36a4bbd6f9877088472e12e30962cdb696bc` |
| run3 | PASS, exit 0 | `37d49d76d9b3d0dfa79a80f9eb4e6465fdf282c66a5080a6d254ed595fb26a3d` |
| 음성 대조: dist 사본 `index.html`에 inline `<script>` 삽입 | FAIL, exit 1. `script-src-elem` inline 위반 1건 | `98db480ad1d186240247de6712b5f375ef2f1142dcb7c64bbd9e405e075448df` |

커밋한 receipt는 `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-2d114fc8-webkit-engine-evidence.json`이다 (sha256 `be901b45def5ff0ad1544192fe3fbd354fcea202a14472f5d8f88bd841374c28`). run1에서 local 절대 경로만 `<checkout>`, `<PLAYWRIGHT_BROWSERS_PATH>`, `%LOCALAPPDATA%`로 바꿨다.

provenance는 다음과 같다:
- `sourceRevision` 2d114fc892dbdd14343496bd8a2c2b2e616fff37, 실행 전후 clean.
- verifier sha256 `73bee2fa1263feb5edcd5b76dd6972cd0c008418fe58213dbf852568d38fe2cd`.
- shim sha256 `53431cdcbeee42f37a037fc365edf2ec3030f9565d78a1e7a6885f992eeda039`. 커밋 파일과 같다.

run1의 strict CSP 전체 matrix 측정은 다음과 같다:
- 흰 화면 없음. 실제 PKCE S256 교환 1회. localStorage·sessionStorage 0.
- SW cache는 정적 자산 6개만 담고 금지 경로 0. HTTP 4xx/5xx 0.
- S11 rollback 실행, S12 release manifest와 detail API 각 1회.
- Web Desktop dark 대비 18.59, light 대비 17.06, 대화창 920×600. 390 폭에서 문서 폭 390.
- VF-GM-02·03 API 관측, Model Studio 표시. 실제 TLS `wss://` `inv-terminal-v1` handshake의 ticket 검증.
- `script-src`·`style-src` 위반 0, page·console error 0.

## 4. 범위 구분

| 수준 | 상태 |
|---|---|
| WebKit 엔진(Playwright Windows build) | 이 기록으로 얻었다. shim 경유이며 TLS는 ignore_https_errors다 |
| Linux WebKit(Playwright WPE/GTK build, hosted ubuntu) | 아직 없다. 역시 엔진 범위다 |
| macOS Safari 앱 | 없다. Playwright는 Safari 앱을 구동하지 않는다. macOS runner와 safaridriver(classic WebDriver)가 필요하다 |
| iOS Safari·실제 operator 기기 | 없다. 기기 위 수동 평가가 필요하다. 키보드·터치·스크린리더와 실제 인증서 신뢰를 포함한다 |

Playwright WebKit은 Safari와 같은 엔진 계열이다. 하지만 Safari의 network stack, 인증서 신뢰, ITP·storage 정책, Service Worker 수명 정책은 재현하지 않는다.

## 5. 영구 경로 (가장 작은 구현)

1. **verifier (owner Gemini)**: 2d114fc8의 `_discover_browsers`에서 `webkit` driver를 `playwright-webkit`으로 바꾼다. `_run_chromium_browser`에 engine 인자를 더한다.
   - webkit이면 `p.webkit.launch(headless=True)`와 `new_context(..., ignore_https_errors=True)`를 쓴다. `tlsPinMode`는 정직하게 기록한다.
   - `main`에서 `playwright-webkit` driver를 그 runner로 보낸다.
   - receipt에 source revision, verifier sha256, clean checkout을 남긴다.
   - shim이 실행 중 하는 일을 코드로 옮기는 것이며 약 20줄이다. 그 뒤 shim은 필요 없다.
2. **local**: `python -m playwright install webkit`(Windows build). 기본 경로나 `PLAYWRIGHT_BROWSERS_PATH`에 둔다.
3. **hosted CI (Codex 조정)**: 기존 ubuntu job에 `python -m playwright install --with-deps webkit`을 더한다. verifier를 `--browsers chromium,webkit`으로 돌린다. 이 workflow는 Codex가 맡는다. 중복 실행을 피하려고 이 작업에서는 CI를 시작하지 않았다.
4. **Safari 앱**: macOS runner나 operator Mac에서 safaridriver로 실행한다. Firefox BiDi처럼 별도 driver 분기가 필요하다. iOS와 실제 기기는 수동 operator 평가로 남는다.

## 6. 재현

```
git worktree add --detach <dir> 2d114fc892dbdd14343496bd8a2c2b2e616fff37
cd <dir>/apps/web && npm ci && npm run build
PLAYWRIGHT_BROWSERS_PATH=<pw> python -m playwright install webkit
cd <dir> && PLAYWRIGHT_BROWSERS_PATH=<pw> python <copy-of>/verify_vf_gm_06_webkit_shim.py --repo <dir> --output <out>.json --dist-dir apps/web/dist --require-vf-gm-03-api --browsers webkit
```

shim을 checkout 밖 사본으로 실행해야 `cleanCheckoutBefore`가 true로 남는다.
