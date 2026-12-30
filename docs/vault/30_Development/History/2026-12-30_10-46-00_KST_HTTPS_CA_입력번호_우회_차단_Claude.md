---
doc_id: "HISTORY-HTTPS-CA-EVIDENCE-20261230"
title: "HTTPS CA 입력 번호의 게시본 확인 우회 차단"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-12-30T10:46:00+09:00"
source_of_truth: "Git"
base_sha: "d3108025606f93cb303402676ca2da45286eab3c"
---

# HTTPS CA 입력 번호의 게시본 확인 우회 차단

branch `agent/claude/intranet-pki-crl-public` · 앞선 검토 커밋을 하나로 합침

[[2026-12-30_10-03-16_KST_HTTPS_CA_폐기기록_되돌림_방지_Claude]]의 변경을 Kimi가 재검토해 이전 지적
다섯 건은 해소로, 새 지적 두 건은 보류로 판정했다. 둘 다 맞았고 아래와 같이 고쳤다.

| 지적 | 고친 내용 |
|---|---|
| `--last-crl-number`에 옛 번호를 넣으면 게시본 확인을 건너뛰어 폐기가 되돌려짐(높음) | 번호를 넣어도 게시본을 항상 읽는다. 입력 번호는 마지막 서명 번호와 정확히 같아야 한다. |
| CA의 BasicConstraints, KeyUsage, NameConstraints의 critical을 검사하지 않음(중간) | 셋 중 하나라도 critical이 아니면 루트와 중간 CA의 서명, 설치, 발급을 거절한다. |

함께 바뀐 동작:

- 게시 주소가 이 CA의 서명이 없는 파일을 주면 접속 불가로 넘기지 않고 멈춘다.
- 한 서버가 응답하지 않으면, 응답한 서버의 CRL이 마지막 서명 CRL과 같을 때만 진행한다.
- 게시본으로 확인할 수 없으면 번호와 `--published-crl` 사본을 모두 요구한다. 발급 CRL 사본은 2일 이내여야 한다.
- 루트도 같은 두 증거가 필요하다. 루트를 만든 직후 첫 서명만 예외다.

남은 한계: 두 증거와 CA 디렉터리가 모두 같은 옛 상태이고 게시 서버가 모두 꺼져 있으면 알 수 없다. 최신이 아닌
서버만 응답하는 경우 중, 그 CRL이 되돌린 디렉터리와 우연히 같은 상태이면 찾지 못한다.

시험 결과는 커밋 뒤 작업 보고서에 적는다. 운영 CA와 신뢰 저장소는 건드리지 않았다.
