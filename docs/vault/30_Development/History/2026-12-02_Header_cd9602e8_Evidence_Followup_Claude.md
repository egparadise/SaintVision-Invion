---
doc_id: "CLAUDE-HEADER-CD9602E8-EVIDENCE-FOLLOWUP-20261202"
title: "Header 재조정 cd9602e8 증거 보강: clean 390px receipt와 긴 이름 실제 browser 사례"
version: "1.0.0"
status: "review"
author: "Claude"
reviewer: "Codex, Gemini"
updated: "2026-12-02T09:48:21+09:00"
source_of_truth: "Git"
tags: ["header-reconciliation", "pr-418", "pr-421", "cd9602e8", "390px", "evidence-only", "claude"]
---

# Header 재조정 cd9602e8 증거 보강

> [!IMPORTANT]
> 증거만 더하는 후속 기록이다 (task_da51a86eb75a). 검토 대상인 Gemini head cd9602e81098d9fa6c41a90341c1504475d9f45b와 PR 418·421 head는 바꾸지 않았다. merge와 배포도 하지 않았다. 모든 browser 결과는 mock contract이다 (`mockContractOnly: true`, `realUserOrHardwareAcceptance: false`).

## 1. 메운 공백

독립 검토 b1ce228c는 cd9602e8을 ACCEPT했고, 비차단 공백 두 가지를 남겼다.

1. 커밋된 `portal-header-pr418-pr421-reconciliation-390px-evidence.json`은 dirty pre-commit tree에서 만들어졌다. sourceRevision은 ac9f086d, cleanCheckout은 false이고, Header는 `UU` 상태였다. 원본은 이력으로 그대로 둔다.
2. 긴 사람 이름 사례는 저장소 안에서 jsdom style 시험으로만 확인되었다.

## 2. 추가한 증거

| 파일 | 내용 | sha256 (커밋 LF bytes) |
|---|---|---|
| `docs/vault/30_Development/Evidence/portal-header/portal-header-pr418-pr421-reconciliation-cd9602e8-clean-390px-evidence.json` | 기존 verifier의 clean 재실행 receipt | `3fa4e97d38977499e5e5c14d6d6aa17d8409c6416b73481c937e9f9e2a3001ea` |
| `docs/vault/30_Development/Evidence/portal-header/portal-header-cd9602e8-long-name-390px-evidence.json` | 긴 이름 실제 browser receipt | `e2571f21b6af8cca60211d5d1198c52a4ffb4a745901f5d1b62f31c3ce8f9e57` |
| `tools/verify_portal_header_long_name_browser.py` | 긴 이름 probe | `8e6a849de1dbb6827ed3ddac32695b63eaf7c63a80b9519054cc04e78ec01a8d` |

두 receipt는 모두 측정한 tree에 묶인다:

- `sourceRevision` cd9602e81098d9fa6c41a90341c1504475d9f45b, `cleanCheckout: true`, `dirtyPaths: []`.
- verifier `tools/verify_portal_header_responsive_browser.py` sha256 `cc417c1063e5ebc580d88508de0581024e9a3123c5a99d4fa0e2ff63110764e9`. cd9602e8에 커밋된 파일과 같다.
- 긴 이름 receipt에는 추가로 probe sha256과 product blob이 있다: Header.tsx `213fd3712276772198955b38ed77865ac09b9d20`, session.ts `5c7ce76a26eaef39b1e571fa5c3aa66c1456b2b9`. 실행 뒤에도 checkout이 clean인지 검사한다.
- probe는 측정 tree 밖(scratchpad)에서 `--repo`로 실행했다. 그래서 측정 tree에는 probe 파일이 없었고 clean이었다. 같은 bytes를 이 branch의 `tools/`에 커밋했고, hash는 receipt의 `probeSha256`과 같다.

## 3. 결과

### 3.1 clean 390px receipt (2026-12-02T00:39:13Z)

- status `PASS_MOCK_CONTRACT_BROWSER_VERIFICATION`, page error 0, console error 0.
- 폭 matrix: 390x844, 768x1024, 1280x800, 1440x900에서 header·document scrollWidth가 viewport 폭과 같고 scrollX는 0이다. 390에서 header 높이는 203이다.
- `userLabelFormatting390`: text와 title이 모두 `사용자 (aaaaaaaa…)`이고, style은 180px·hidden·ellipsis·nowrap이다. 원 subject는 text·attribute·header HTML 어디에도 없다. 값은 원본 receipt와 같다.

### 3.2 긴 이름 390x844 receipt

- 입력: verifier의 `/v1/session` mock(`oidc:` + 64×`a`)은 그대로 쓴다. 합성 `/oauth/token` 응답에 서명 없는 합성 id_token(`aud` = mock clientId, `name` = `Dr. Elizabeth Montgomery-Worthington Chief Radiologist`)만 더했다.
- 결과:
  - badge text는 claim 이름이고 title은 full name이다.
  - span은 rect 27–207(폭 180)이고 scrollWidth 362 > clientWidth 180이라 말줄임으로 잘린다.
  - 원 subject는 text·attribute·header HTML 어디에도 없다.
  - header·document 폭은 390, scrollX는 0이다. page error 0.
  - browser는 Playwright Chromium 158.0.8127.37 headless, Node v26.12.1, Python 3.14.7이다.
- 음성 대조: 일회용 tree에서 title을 `currentUser.id`로 바꾸면 probe가 FAIL한다. `titleEqualsFullName`, `rawSubjectAbsent`, `checkoutStillClean`가 false이고 exit 1이다. 변경은 되돌렸고 receipt로 남기지 않았다.

### 3.3 재사용한 단위 시험 증거 (검토 b1ce228c)

clean cd9602e8에서 `apps/web/tests/portal-header-responsive-a11y.test.tsx`와 `apps/web/tests/portal-refresh-fleet-ui.test.tsx`가 50/50 통과했다. 로컬 Node 26에서는 `NODE_OPTIONS=--no-experimental-webstorage`가 필요하다. 이것이 없으면 section 10의 26건이 `localStorage.clear()`에서 실패하며, 두 부모 head에서도 똑같이 실패한다. 변이 대조로 title을 id로 바꾸면 3건, text를 서식 전 이름으로 바꾸면 2건 실패했다.

## 4. 재현

```
git worktree add --detach <dir> cd9602e81098d9fa6c41a90341c1504475d9f45b
cd <dir>/apps/web && npm ci
cd <dir> && python tools/verify_portal_header_responsive_browser.py --output <out>/clean-390.json --run-context <label>
python <copy-of>/verify_portal_header_long_name_browser.py --repo <dir> --output <out>/long-name-390.json --run-context <label>
```

Python에는 playwright·jsonschema·referencing이 필요하다. probe를 checkout 안에 두고 실행하면 그 파일 때문에 `cleanCheckout`이 false가 된다. clean 증거가 필요하면 checkout 밖 사본으로 실행한다.

## 5. 남은 일

- Codex가 통합 rehearsal을 맡는다. 이 branch는 merge 대상인 product 변경이 없고 증거만 담는다.
- merge 결정, 전체 subject 확인 가능 여부(Gemini 선택), operator 기기의 키보드·터치·스크린리더 평가는 열려 있다.
