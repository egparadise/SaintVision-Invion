---
doc_id: "CONTRIBUTION-ENROLLMENT"
version: "0.1.0"
title: "제공 폴더 최초 승인과 설치"
status: "review"
author: "Codex"
updated: "2027-01-01"
source_of_truth: "docs/vault"
---

# 제공 폴더 최초 승인과 설치

2027-01-01 05:18 KST · Codex · 검토 Codex 1 예정 · egparadise/contribution-enrollment · d772d07c6459b2c1a87ecd3b5c9e5246122fa667.
INDEX-PROGRESS-001 1.0.389, WORKBOARD-CODEX-001 1.0.350, GUIDE-001 1.1.0, ADR-INDEX-001 1.37.0, GOV-AGENT-001 1.1.3, GOV-GIT-001 1.1.4, agent-delivery 1.1.0, core-reliability 1.0.0.

## 운영 순서

1. 첫 갱신 전의 제공 폴더 없는 노드를 연결하고 정상 관측을 확인한다. 등록자는 기존 resources.manage와 본인 계정으로 POST /v1/storage/contributions에 nodeId, declaredPath=/contribution, mode=read_only와 멱등 키를 보낸다. 서버가 발급한 pending ID를 사용한다. 호스트 경로를 미리 등록하면 ID를 알 수 없고 등록 경로는 불변이다. 노드마다 같은 등록 경로의 재사용은 철회 뒤에도 고유 제약으로 제한된다.
2. Linux 호스트에서 root가 관리하는 /srv/saintvision-contributions/<발급 ID> 하나를 준비한다. UID 1000에 읽기와 탐색만 허용하고 원본에 링크, 하위 마운트, 키, 설정을 두지 않는다. 경로 대조는 디렉터리 구성 요소와 장치·inode, 하위 마운트, 보호 디렉터리를 확인한다. 임의 파일 전수 검사는 하지 않는다. 표본은 해시와 크기를 독립 확인한 1 MiB 이하 일반 파일 하나로 정한다.
3. 기존 감독이 있으면 node_host_boot.py pause --worker-root OLD --supervision-only로 자동 재시작만 끈다. 새 전용 root 소유 0700 디렉터리 NEW를 준비한다. 명령은 고정 배치 패키지의 deploy/lan 또는 저장소 tools에서 같은 버전의 제어 서비스와 saintvision 패키지가 설치된 Python으로 실행한다. 운영자 연결은 INV_PROVISION_DSN을 사용한다. 아래 OLD, NEW, ID, HASH 등은 보호된 환경에서 치환할 자리다.
4. node_contribution_enrollment.py prepare --previous-root OLD --root NEW --contribution ID로 기존 작업, 갱신, 회원 변경 및 유휴를 확인하고 정지한다. 승인 동안 노드는 중지 상태다. 교체 컨테이너는 미기동 상태로 실측한다. NEW/proposal.json의 호스트·등록자·읽기 전용 경로·초기 채널과 기존 저널을 독립 대조한다. 출력 SHA256을 HASH로 쓴다. 사용 중인 관리 키와 등록 정보는 공개 저장소와 로그에 남기지 않는다.
5. 발행자는 분리된 장비에서 node_contribution_approval.py issue --proposal FILE --confirm HASH --key KEY --password PASSWORD_FILE --output issuer.json을 실행한다. 두 독립 승인자는 각자 같은 파일과 해시로 issue 대신 approve --person PERSON을 쓰고 각자의 암호화된 키와 비밀번호 파일로 vote1.json, vote2.json을 만든다. 기존 overlap-approvers의 독립 보관과 핀을 확인한다. 개인키는 옮기지 않고 결과 세 파일만 NEW 바로 아래 보호된 위치에 둔다.
6. node_contribution_enrollment.py install --root NEW --confirm HASH로 다시 대조하고 설치한다. 중단 시 같은 인자로 재실행한다. 설치 전 cancel --root NEW --confirm HASH로 취소한다. 제안 생성 전 정지했다면 cancel --root NEW --previous-root OLD --contribution ID를 쓴다. 설치 결정 후 새 기동이 실패해 새 컨테이너가 정지한 경우에만 rollback --root NEW --confirm HASH로 기존 서명 배치를 복원한다. 이전 노드가 돌아온 뒤 감독은 기존 절차로 재승인한다. 새 컨테이너가 실행 중이거나 저널이 달라지면 강제 복구하지 않는다.
7. 기동 뒤 기존 관측기가 현재 채널을 online으로 확인하면 check --root NEW --confirm HASH --project PROJECT --run RUN --path RELATIVE --size BYTES --sha256 EXPECTED --ca CA --cert CERT --key KEY를 실행한다. 확인은 임시 표본으로만 수행하며 위치나 기준을 쓰지 않는다. 등록자 토큰 INV_CONTRIBUTOR_TOKEN으로 같은 인자의 activate에 --api HTTPS_ORIGIN --api-ca API_CA를 추가하면 새 서명 표본을 다시 확인하고 기존 본인 활성화 API를 호출한다. 일반 활성화 API 자체는 변경하지 않았다. 명령 외 직접 호출까지 차단하는 기능은 없다.
8. 활성화 후 프로젝트 위치를 등록하고 provision_storage_baseline.py --register 뒤 같은 인자와 반환값으로 --verify를 실행한다. 기존 Run과 인증서, 등록 버전과 위치 버전이 필요하다. 화면에서 표본을 요청해 검증 결과를 확인한다. 기존 감독이 있었다면 새 루트의 unpause 후 request, admit, 서명, enable 순으로 기존 부팅 절차를 적용한다. 갱신·복구 인벤토리에도 새 workerRoot와 컨테이너를 반영한다.
9. 철회 시 신규 사용을 막고 실행 중인 작업과 참조 위치를 점검한다. 등록자 또는 기존 관리자가 DELETE /v1/storage/contributions/{ID}로 revoked를 확인한다. 감독과 서비스 중지, 같은 노드와 저널을 보존하는 storage 없는 새 서명 배치 발행, /contribution 마운트 및 --storage-policy 없는 교체, 기동·관측·접근 불가 확인 순이다. 원본 파일이나 저널 하한은 지우지 않는다. 철회한 등록은 재활성화하지 않는다.

## 검증과 인계

Windows 기본 Python 3.10에서 제어 서비스 직접 import는 StrEnum 부재로 실패했다. 로컬 pytest --noconftest의 승인·서명 배치·기존 승인 회귀는 72 통과, Linux 한정 2 제외로 exit 0이다. check_docs, check_ontology, sync_obsidian --check는 각각 exit 0이었다. 공유본 전체 내보내기는 하지 않았다.
GitHub 53033792288은 5f792dae 위 시험 구성에서 Linux 74개, 고정 호스트 파일 시험 1개, 실제 PostgreSQL·Go·등록자 API·표본 경로 1개 통과다. 첫 검토에서 제안 기록 전 취소와 감독 일시정지 표시 순서를 지적받아 보완했다. 실제 브라우저, 고정 Docker 교체 합본 및 현장 인수는 별도다.



2027-01-01 05:40 KST · [[2027-01-01-contribution-enrollment-errors]] · 42f0ce4b 위 5f792dae, 3a57f140, 87084449ba86d89177ff5fc228693b85666e702d 순으로 변경했다. Codex 1은 마지막 코드의 중지·비활성화와 표시 누락 거절을 확인하고 승인했다. Codex 3에게 합본용 커밋을 전달했다.

GitHub 53034530821은 3a57f140 위에서 승인·회귀 74개, 호스트 파일 1개, 명령 경로 1개가 통과했다. 실제 PostgreSQL과 Go 노드, 등록자 API를 사용하고 Docker 호스트와 활성화 전송 부분은 대체했다. 기존 정지 직후 원본이 없어진 상황의 취소, 교체 감지, 설치 기록 중단 후 재개, 잘못된 표본 거절, 활성화 재실행, 첫 기준과 화면 호출 API를 검증했다. Codex 3은 첫 갱신 전 실제 고정 배치 교체를, UI 담당은 실제 화면을 확인한다.



05:41 KST · 87084449의 Linux 시험은 별도 실행 53035006920으로 요청했다. 시험용 커밋 bdc63af7은 제품 트리에 해당 워크플로만 덧붙였다. 05:42 KST 결과 조회에서 74개 회귀, 고정 호스트 파일 1개, 호스트와 활성화 전송 대역을 사용한 통합 시험 1개가 모두 통과했다. 실제 고정 배치와 브라우저는 합본에서 확인한다. 로컬 py_compile, git diff --cached --check, pytest 72 통과·2 제외는 exit 0이다.
