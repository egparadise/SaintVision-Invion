# 운영 권한을 부여하고 회수하는 절차

설치 운영자만 신뢰할 수 있는 관리 단말에서 실행한다. `INV_PROVISION_DSN`은 이 명령에만 주입한다. 설치 DB의 superuser 또는 BYPASSRLS가 있고 두 권한 표를 관리하며 감사용 inv_app 역할로 전환할 수 있는 설치 계정이 필요하다. 실행 서버와 화면에 이 연결 정보를 넣지 않는다.

먼저 계정 등록 도구로 만든 내부 사용자 ID와 조직 UUID를 확인한다. 외부 로그인 주체, 비밀번호, 토큰은 인수와 사유에 적지 않는다. 아래 값은 모두 자리표시자다.

```text
python tools/provision_operator_grants.py --tenant <조직UUID> --user-id <내부사용자ID> --check
python tools/provision_operator_grants.py --tenant <조직UUID> --user-id <내부사용자ID> --grant can_contain --person-id <검증된사람UUID> --check
python tools/provision_operator_grants.py --tenant <조직UUID> --user-id <내부사용자ID> --grant can_contain --person-id <검증된사람UUID> --apply --confirm <확인값> --reason "<작업 사유>"
python tools/provision_operator_grants.py --tenant <조직UUID> --user-id <내부사용자ID> --revoke can_contain --check
python tools/provision_operator_grants.py --tenant <조직UUID> --user-id <내부사용자ID> --revoke can_contain --apply --confirm <확인값> --reason "<회수 사유>"
```

변경은 한 번에 한 권한만 지정한다. `before`와 `after`는 저장된 권한 플래그다. `active`, `operatorEnabled`, `personBound`는 변경 전 상태다. 비활성 계정도 회수할 수 있다. `confirm`이 비어 있으면 이미 요청한 상태다. 같은 적용 명령을 다시 실행해도 감사 행이 중복되지 않는다. `CHECK_AGAIN`이면 조회부터 다시 한다. 적용 후 조회로 확인한다. 실제 변경은 설치 계정, 대상 내부 사용자, 사유, 전후 권한과 경고를 같은 거래의 감사 기록에 남긴다.

첫 커널 권한에는 실명 확인 절차에서 확정한 사람별 고정 UUID가 필요하다. 같은 사람에게 계정마다 다른 번호를 만들지 않는다. 한번 연결하면 회수 후에도 바꿀 수 없다. 비활성 운영자 행에 예전 플래그가 남아 있으면 하나씩 회수한 뒤 필요한 것만 부여한다.

| 권한 | 용도 |
|---|---|
| can_contain | 전체 정지, 비우기 등 통제 요청 |
| can_resume | 해제와 재개 요청 |
| can_approve | 통제와 Git 승인 |
| can_git | Git 게시 요청 |
| users.manage | 사용자 상태 관리 |
| resources.manage | 자원과 저장 위치 관리 |
| releases.accept | 배포 인수 제안과 확인 |

경고는 변경 후 예상 인원이다. 최초 등록 중에는 순서대로 필요한 사람을 지정하고 다시 조회한다. 통제에는 요청자 외 두 명의 서로 다른 활성 승인자가 필요하다. Git은 해당 프로젝트의 요청 권한과 승인자 각각의 프로젝트 승인 권한도 따로 필요하다. 배포 인수는 제안자와 다른 한 명이 확인한다. 이 명령은 프로젝트 권한을 부여하지 않는다.

회수해도 대기 요청과 투표 이력은 사라지지 않는다. 통제와 Git은 실행을 허용하기 전에 요청자와 승인자의 현재 권한을 다시 확인한다. 만료 전 같은 권한을 다시 부여하면 남은 표가 다시 유효할 수 있으므로 필요하면 기존 요청이 만료될 때까지 기다린다. 이미 시작한 원격 게시는 회수로 취소되지 않는다. 배포 인수는 현재 확인자의 권한을 검사하며 이전 제안자의 표가 자동으로 무효화되지 않는다. 기존 인수 결정을 취소하려면 인수 철회 절차를 별도로 따른다.
