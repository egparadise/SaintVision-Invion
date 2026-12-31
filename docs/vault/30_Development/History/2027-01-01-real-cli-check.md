---
doc_id: "HISTORY-REAL-CLI-20270101"
title: 실제 도구의 로그아웃 상태 확인
version: 1.0.0
status: review
author: Codex
updated: 2027-01-01T06:10:00+09:00
source_of_truth: Git
---
# 실제 도구의 로그아웃 상태 확인

2027-01-01 06:10 KST task_4254894ec753 · Codex / 검토 Codex 1 · agent/codex/real-cli-check @ b8983462 · 외부 도구 네 종의 오프라인 검증 착수

INDEX-PROGRESS-001 1.0.389 / WORKBOARD-CODEX-001 1.0.350 / GUIDE-001 1.1.0 / ADR-INDEX-001 1.37.0 / GOV-AGENT-001 1.1.3 / GOV-GIT-001 1.1.4

2027-01-01 06:18 KST · task_4254894ec753 · 외부 도구 네 건 필수화 b1dffb32 · GitHub 53039684743 네 건 통과, Codex 1 승인, Codex 3에 통합 인계 · 전체 Backend 확인 전

## 확인 결과

- Backend 3.12에서 별도 권한 없는 사용자와 빈 홈, 차단된 네트워크를 사용한다. Claude Code 2.1.358과 Codex CLI 0.180.0은 버전과 로그아웃 상태, Gemini CLI 0.74.1과 Antigravity IDE 1.23.2는 버전만 확인했다. 로그인, 프롬프트, 외부 AI 호출은 하지 않았다.
- tools/check_real_cli.sh의 해시 네 개를 Claude 배포 manifest의 linux-x64 checksum, OpenAI 및 Google GitHub 릴리스 자산의 digest, Google antigravity-debian amd64 Packages의 SHA256과 각각 대조해 일치했다. 원본 주소와 해시는 해당 스크립트에 고정했다. 일회용 GitHub Linux 실행에서도 압축 해제 전에 네 파일의 sha256sum --check가 각각 0이었다.
- 53039230922 및 진단 53039351880은 Antigravity 버전 검사에서 exit 1이었다. 배포판 1.23.2와 내부 편집기 1.107.0을 구분하여 패키지와 product.json 및 실제 --version 출력을 대조했다. 제품 명령과 기존 시험은 변경하지 않았다.
- 53039501947 및 정책 적용 53039684743은 각각 첫 시도 gh run watch --exit-status 결과 0이었다. JUnit 4건 전부 통과했고 네 정규식과 일대일로 대응했다. 다른 정책 값과 모의 예외 두 건은 동일하다. limitations[2]의 기존 실제 옵션 미확인 문구는 별도 정정이 필요하다.
- Windows에서 python -m pytest --noconftest -q tests/test_collect_release_verdict.py는 임시 워크플로가 정책에 없어 최초 exit 1이었다. 시험용 워크플로를 통합 범위에서 제외한 뒤 135건 통과, exit 0이었다. bash -n 및 git diff --check도 exit 0이었다.
- python tools/check_docs.py, python tools/check_ontology.py 및 python tools/sync_obsidian.py --check는 exit 0이었다. 2304개 내보내기 대기, 충돌 0개로 공유본은 변경하지 않았다.
- Codex 1이 승인한 e66b2883의 세 파일과 b1dffb32의 동일성을 git diff --exit-code로 대조했다. 다음 담당 Codex 3은 통합용 커밋 한 개만 반영하고 전체 Backend를 확인한다. 로그인 이후 기능, 나머지 옵션, 실장비와 운영 인수는 확인하지 않았다.

- 2027-01-01 06:19 KST · task_8f89ffc88744 · Codex / 검토 Codex 1 · agent/codex/real-cli-check @ 12df5fed · 실제 CLI 확인 범위 문구 정정 착수
- 2027-01-01 06:20 KST · task_8f89ffc88744 · 2e963130에서 CLI별 확인 범위 정정 · Codex 1 승인, Codex 3에 통합 인계
- Windows에서 12df5fed 대비 JSON 동등성 검사로 limitations[2]만 변경됨을 확인했다. 원문과 일치하는 별도 시험이나 문서는 없었다. python -m pytest --noconftest -q tests/test_collect_release_verdict.py 135건과 git diff --check, 문서·온톨로지·동기화 검사 모두 exit 0이었다. 공유본 쓰기는 하지 않았다. 실제 실행 근거는 53039501947 및 53039684743이고 이번에는 문구만 수정했다. Codex 3은 b1dffb32 다음에 2e963130을 반영한다.
