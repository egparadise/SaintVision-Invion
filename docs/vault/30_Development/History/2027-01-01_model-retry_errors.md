---
doc_id: "HISTORY-MODEL-RETRY-ERRORS-20270101"
title: "로컬 모델 재시도 오류와 해결"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2027-01-01T05:49:00+09:00"
source_of_truth: "Git"
---

# 로컬 모델 재시도 오류와 해결

## 최초 실패와 조치

Windows 기본 Python 3.10에서는 StrEnum이 없어 pytest 수집이 exit 2였다. 기존 3.14 환경에서
수집과 단위 검사를 통과했다. 별도 3.14 환경에는 rdflib이 없어 check_ontology가 exit 1이었고
설치된 7.1.4 환경으로 실행해 exit 0을 확인했다. 선택 설정 시험의 첫 실행은 작업자 출력 루트가
빠져 한 건 실패했다. 로컬 출력 제공자를 명시해 두 건 통과했다.

GitHub 53035457859에서 복제본 둘을 둔 경우에만 MODEL-0001이 발생했다.
예약 전 전체 위치와 예약 후 선택한 한 노드의 위치를 비교했기 때문이다.
735f06a5에서 관측 시 노드별로 검증한 바이트를 담아 두고 선택된 노드의 위치와 해시만
다시 대조한다. 관측 유효 시간과 세대 제한은 유지했다.
