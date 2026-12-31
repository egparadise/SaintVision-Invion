---
doc_id: "HISTORY-FIXED-STORAGE-NODE-20270101"
title: 서명 배치 표본 점검 Go 노드
version: 1.0.0
source_of_truth: Git
status: review
author: Codex
updated: 2027-01-01T05:16:00+09:00
---
# 서명 배치 표본 점검 Go 노드

2027-01-01 05:16 KST task_a82acdc5a96e · Codex / 검토 Codex 1 · egparadise/fixed-layout-contribution-node @ d772d07c · 서명 배치 표본 점검 Go 노드 착수

INDEX-PROGRESS-001 1.0.389 / WORKBOARD-CODEX-001 1.0.350 / GUIDE-001 1.1.0 / ADR-INDEX-001 1.37.0 / GOV-AGENT-001 1.1.3 / GOV-GIT-001 1.1.4

2027-01-01 05:32 KST · task_a82acdc5a96e · 서명 배치 Go 표본 점검 15a43fc2 + d666ae9c · Linux 53033791627 첫 실행 통과 · Codex 1 Go 승인, Codex 3 호스트 결합 시험 인계 · 운영 인수 전

## 구현과 검증

- 서명한 storage 선택 필드와 실제 읽기 전용 연결을 기동과 관측에서 대조한다. 현재 인증서의 DER SHA-256으로만 정책 파일을 고르고 표본 처리 전후에 다시 확인한다. 정책 오류는 표본 기능만 닫으며 버전 하한은 유지한다.
- 호스트는 신규 승인 시 현재 시각, 같은 컨테이너 재기동 시 원래 승인 시각을 검증한다. 노드 관측은 현재 시각을 유지한다. Codex 1의 재기동 지적을 반영해 승인받았다.
- Windows Go 1.27에서 Linux 대상 go test -c ./cmd/inv-node, Windows 대상 빌드, go test -count=1 -run ^TestStorage ./transport, git diff --check 모두 exit 0.
- python tools/check_docs.py, python tools/check_ontology.py, python tools/sync_obsidian.py --check 모두 exit 0. 동기화 검사 당시 관리 파일 2303개, 내보내기 대기 2303개, 충돌 0개. 공유본 쓰기는 하지 않았다.
- GitHub Linux 전용 검사 53033540882 (0c6f6ec2, attempt 1)에서 회귀는 통과했으나 임시 루트 권한으로 기동이 거절됐다. gh run watch --exit-status 결과 1. 시험용 tmpfs 기본 모드 1777을 신뢰 경로 상위 디렉터리와 같은 0755로 설정했다. 제품 검사는 유지했다.
- GitHub Linux 53033791627 (d666ae9c, attempt 1) gh run watch --exit-status 결과 0. 서명, 인자, 만료 후 재기동, 정책 오류와 링크, 실제 읽기 전용 연결과 쓰기 허용 전환, 폴더 교체, 유효한 표본 수집, 갱신 전 취소와 갱신 뒤 이전 버전 차단을 확인했다.
- 제품과 시험 15a43fc2 및 시험 환경 d666ae9c를 Codex 3에게 전달했다. 0c6f6ec2는 이 브랜치의 시험 전용이다. 다음은 Codex 3의 호스트 결합 확인이다. 실장비, 실제 루트 권한 및 운영 인수는 확인하지 않았다.
- Codex 1은 15a43fc2와 d666ae9c 두 커밋 모두 승인했다. Linux 결과 확인은 작성자가 실행 기록으로 별도 검증했다.
