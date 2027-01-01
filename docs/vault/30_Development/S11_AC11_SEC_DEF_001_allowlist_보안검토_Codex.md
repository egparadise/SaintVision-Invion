---
doc_id: "S11-AC11-SEC-DEF-001-ALLOWLIST-REVIEW-CODEX"
title: "AC-11 SEC-DEF-001 SECURITY DEFINER allowlist 보안 검토"
version: "1.3.0"
status: "review"
author: "Codex"
updated: "2027-01-02T02:07:08+09:00"
source_of_truth: "Git"
base_sha: "1d2d52890ca29f902f37fc8c403c34aea04cda5b"
reviewer: "Claude"
---

# 범위와 결정

Card 221의 exact-head hosted 관측은 `tools/definer-policy.json`과 live catalogue가
SECURITY DEFINER 함수 15개를 일치하게 보고했지만, AC-11 검토 allowlist는 12개만
고정해 `SEC-DEF-001=INVALID_RUN`을 냈다. 이 문서는 차이인 세 함수만 새로 보안
검토한다. 기존 12개는 기존 DB 함수 감사의 승인을 유지하며 정의나 권한을 바꾸지
않는다. 0060의 `inv.build_execution_admission_guard()`는 `SECURITY INVOKER`이고
`PUBLIC`과 `inv_kernel`의 EXECUTE를 모두 회수하므로 privileged-function 집합에
추가되지 않는다.

검토 결과 세 함수 모두 allowlist에 포함할 수 있다. 포함은 현재 definition hash와
execute grant를 승인한다는 뜻이지, 함수가 하는 비즈니스 결과나 운영 인수를 PASS로
간주한다는 뜻이 아니다. `tools/write_ac11_security_allowlist.py`가 이 문서에 연결된
review source와 definer policy·RLS baseline의 exact set이 일치할 때만 allowlist를
생성한다.

# 함수별 보안 검토

| 함수 | 고정 search path·동적 SQL | 호출 권한·owner 경계 | 입력 검증·tenant 경계 | 권한 상승 결론 |
|---|---|---|---|---|
| `public.model_version_measurement(text)` | `pg_catalog`; SQL은 schema-qualified 정적 SELECT 하나이며 동적 SQL 없음 | `PUBLIC` 회수, `inv_app`만 EXECUTE. 함수·kernel table owner는 runtime role이 아니고 `inv_app`/`inv_kernel`이 owner role 멤버가 아니어야 migration resume가 통과 | caller 입력은 measurement ID 하나. `current_setting('inv.tenant_id', true)`에서 tenant를 서버가 정하고 `(tenant_id, measurement_id)` exact 조회. `inv_app`은 kernel table 직접 권한이 없고 다른 tenant ID는 빈 결과 | tenant predicate를 우회하는 projection·writer 권한이 없으므로 승인 |
| `public.record_auth_denial(text,…,jsonb,text,text)` | `pg_catalog`; schema-qualified INSERT 하나, 동적 SQL 없음 | owner `inv_audit_writer`는 NOLOGIN/NOBYPASSRLS이고 migration은 direct/transitive membership의 첫 grant를 거부. `PUBLIC` 회수, `inv_app`만 EXECUTE, owner의 schema CREATE는 같은 transaction에서 회수 | event/actor type/action/reason은 non-null; table CHECK가 ID와 enum을 검증. caller는 detail·관계 식별자를 주지만 `tenant_id=NULL`, `outcome='deny'`, `occurred_at=clock_timestamp()`는 함수 상수이고 writer RLS WITH CHECK도 이를 재검증 | tenant 없는 인증 거부 한 행만 append 가능하고 SELECT/UPDATE/DELETE가 없어 승인 |
| `public.record_kernel_run_cancel(text,text,text,text,text)` | `pg_catalog`; 모든 relation·함수 이름이 schema-qualified, 동적 SQL·caller SQL 없음 | owner `inv_cancel_bridge_owner`는 NOLOGIN/NOINHERIT/NOBYPASSRLS·무멤버십을 migration이 강제. `PUBLIC`·`inv_app` 회수, `inv_kernel`만 EXECUTE. 직접 table grant는 필요한 column으로 제한 | tenant는 GUC에서 재도출. event ID·trace 형식을 검증하고 event 중복을 거부. kernel run이 같은 tenant/project에서 이미 cancelled인지, business mapping·active subject/user/project와 owner/maintainer/operator 권한, workspace/workload/project 결속을 재검증하고 public run을 `FOR UPDATE` | 변경 column은 cancel state/reason/time/version뿐이고 audit actor/action/outcome/target/detail은 서버 상수. cross-tenant·inactive mapping·terminal run·중복 event·partition/권한 실패는 transaction 전체 rollback이므로 승인 |

근거 시험은 `tests/integration/test_model_version_measurements_real_pg.py`,
`tests/test_audit_events_isolation.py`,
`tests/integration/test_kernel_cancel_bridge_real_pg.py`와 각각의 PG-free migration guard다.
정의 hash와 실제 EXECUTE role은 `tools/check_definer_functions.py`가 live catalogue에서
다시 대조한다.

# `inv_audit_reader` E3/E4/E5 disposition — Card 268에서 제거

Card 254는 0047의 실제 cross-tenant visibility를 거짓 양성으로 낮추지 않고
`accepted-with-expiry`로 임시 수용했다. Card 268은 0066까지 포함한 train 43 tree에서
다시 측정했다. 제품 `src/`·`services/`에는 reader 연결, `SET ROLE`, membership 발급,
감사 조회 route가 여전히 0건이다. 소비자가 없는 무조건 SELECT를 유지할 이유가 없으므로
만료를 연장하지 않고 0067에서 `SELECT`·schema `USAGE`와
`audit_events_audit_read USING (true)` policy를 제거한다.

역할은 cluster-scoped라 남기되 `NOLOGIN`, `NOINHERIT`, `NOBYPASSRLS`, member 양방향 0,
table privilege 0, reader policy 0을 정본 evaluator가 live report에서 재검산한다. 이 중
하나라도 되살아나면 calendar 예외 없이 `MEASURED_FAIL`이다. E1~E6 정의는 바뀌지 않는다.

## Card 254 재검토 — 0061 tree

`752245861eb0af1e3a4e714cb77c0948ce6f76b7`에서 다시 대조한 결과는 다음과 같다.

- `migrations/versions/0047_audit_events_isolation.py`만 role을 이름으로 참조한다. 이후
  migration은 role의 속성·membership·grant·policy를 바꾸지 않는다.
- 0047은 role을 `NOLOGIN`, `NOINHERIT`, `NOBYPASSRLS`로 재고정하고 direct member가
  하나라도 있으면 migration을 거부한다. `public.audit_events`에는 SELECT만 주며
  FORCE RLS와 `audit_events_audit_read USING (true)`를 유지한다. `inv_app` SELECT는 없다.
- 제품 `src/`·`services/`의 role 문자열 세 곳은 모델·서비스 경계 설명뿐이다. role로
  연결하거나 `SET ROLE` 하는 제품 경로와 운영 reader membership 발급 경로는 0건이다.
- role의 목적은 tenant를 해석하지 못한 인증 거부를 포함한 감사 조회다. SELECT를 지금
  회수하면 이 목적을 없애므로 grant 축소 migration은 만들지 않는다. 대신 다음 운영
  reader 경로가 생기기 전 다시 review하도록 한 달 단위로만 갱신한다.

이번 갱신은 문구에 의존하지 않는다. collector가 role을 직접 보유한 principal 목록
`granted_to`를 live catalogue에서 기록하고, evaluator는 login/inherit/bypass/member 양방향,
SELECT-only, FORCE RLS, exact policy가 모두 일치해야만 임시 disposition을 적용한다. 하나라도
달라지면 만료 전이라도 `MEASURED_FAIL`이다.

## Card 268 재측정 — 0066 tree

- `git grep`으로 확인한 role의 실행 가능 정의는 0047 DDL뿐이다. 제품 tree의 세 설명
  문구도 0067 경계에 맞춰 role 이름 의존을 제거했다.
- 0067은 `DROP POLICY`, `REVOKE SELECT`, `REVOKE USAGE`만 수행한다. downgrade도 같은
  세 연산을 반복하며 옛 cross-tenant 권한을 복원하지 않는다.
- migration graph·rehearsal runner·AC-11 evaluator는 0067 marker를 revision과 정확한 세
  연산에 결속한다. GRANT, table drop, 일부 연산 누락은 비가역 장벽으로 인정하지 않는다.
- reviewed source와 collector baseline에서 E3·E4·E5 disposition을 삭제한다. 따라서
  2026-11-30 만료 일정도 사라지고 별도 연장 일정은 없다.

## 0082·0083·0087에서 늘어난 함수 네 개 — Claude 확인, 2026-12-31

PostgreSQL 16.9의 새 DB를 0088까지 올린 뒤 카탈로그에서 정의, 소유자, 권한을 직접 읽었다.
네 함수의 정의 SHA-256은 `tools/definer-policy.json`과 같다. 네 함수 모두 `search_path`는
`pg_catalog, pg_temp`로 고정돼 있고 PUBLIC 실행 권한이 없다. 소유자 세 역할은 로그인,
superuser, BYPASSRLS, 상속, 역할 생성, DB 생성이 모두 꺼져 있고 다른 역할과 소속 관계가 없으며
표를 소유하지 않는다. 0081, 0084, 0088에는 정의자 함수가 없다.

| 함수 | 소유자 | 실행 | 필요한 이유와 확인한 경계 |
|---|---|---|---|
| `public.create_linked_project` | `inv_project_link_owner` | `inv_app` | 업무 프로젝트와 커널 프로젝트를 한 거래에서 만든다. `inv_app`은 커널 표에 쓸 수 없다. 세션의 테넌트와 사용자가 인자와 같고 계정 연결이 살아 있어야 하며 INSERT만 한다. 이미 있는 프로젝트의 소유나 승인 권한은 얻을 수 없다. |
| `public.consume_deployment_approval` | `inv_deployment_guard_owner` | 없음 (트리거) | 배포 행을 넣을 때 서로 다른 두 사람의 승인과 만료를 다시 보고 승인을 한 번만 쓰게 한다. 쓰기는 `inv.deployment_uses` INSERT 하나이고, 나머지 UPDATE 권한은 행 잠금용 열뿐이다. |
| `public.business_node_state` | `inv_business_fleet_owner` | `inv_app`, `inv_kernel` | 인증된 노드 관측을 업무 화면이 읽는다. 세션의 테넌트가 아니면 거절한다. 읽기만 하고, 전환 원장을 읽지 못하면 준비됨이 아니라 `ledger-unavailable`이다. |
| `public.link_observed_node` | `inv_business_fleet_owner` | `inv_kernel` | 위 상태가 `ready`인 노드만 업무 목록에 넣는다. 이미 있는 노드는 덮어쓰지 않고 `enrolling` 상태로만 넣는다. `inv_app`은 실행할 수 없다. |

다른 테넌트의 인자와 빈 테넌트 설정은 SQLSTATE 42501로 거절됐고, 위 표에 없는 역할의 실행도
42501로 거절됐다. 프로젝트와 사람 단위의 권한은 이 함수들이 아니라 호출하는 서비스가 판단한다.

## 0085에서 늘어난 함수 한 개 — Claude 확인, 2026-12-31

같은 방법으로 0085까지 넣은 새 DB를 0088까지 올려 읽었다. 정의 SHA-256은 정책과 같다.

| 함수 | 소유자 | 실행 | 필요한 이유와 확인한 경계 |
|---|---|---|---|
| `public.bind_stored_model` | `inv_stored_measurement_owner` | `inv_kernel` | 서버가 저장소에서 다시 읽어 잰 파일을 모델 버전에 묶는다. `inv_kernel`은 업무 표에 직접 쓸 수 없다. 세션의 테넌트, 같은 프로젝트, 완료된 업로드, 같은 해시와 크기, 배포 전 단계가 모두 맞아야 한다. 이미 묶인 버전은 다른 파일로 바뀌지 않는다. 쓰기는 `stored_model_measurements` INSERT와 `model_versions.stored_measurement_id`뿐이고 `models`의 UPDATE 권한은 행 잠금용 열 하나다. |

`search_path`는 `pg_catalog, pg_temp`이고 PUBLIC과 `inv_app`은 실행할 수 없다(42501). 소유자는 로그인,
superuser, BYPASSRLS, 상속이 꺼져 있고 소속 관계와 소유한 표가 없다. 함수는 해시가 업로드 기록과
같은지만 본다. 실제 바이트를 다시 읽는 책임은 이 함수를 부르는 서버 코드에 있다.

## 0086에서 늘어난 함수 한 개 — Claude 확인, 2026-12-31

0086까지 넣은 새 DB를 0088까지 올려 읽었다. 정의 SHA-256은 정책과 같다.

| 함수 | 소유자 | 실행 | 필요한 이유와 확인한 경계 |
|---|---|---|---|
| `public.model_execution_confirmed` | `inv_model_lineage_owner` | `inv_app` | 모델 버전을 만든 실행이 승인을 거쳐 실제로 끝났는지 참과 거짓으로만 답한다. `inv_app`은 커널의 승인, 실행, 결과 표를 읽을 수 없다. 세션의 테넌트 안에서 모델, 실행, 승인, 명령, 결과가 모두 이어지고 요청자가 아닌 서로 다른 사람의 승인 수가 찼을 때만 참이다. 테넌트가 비어 있으면 거짓이다. |

함수는 읽기 전용(STABLE)이고 소유자는 필요한 열의 SELECT만 가진다. `search_path`는
`pg_catalog, pg_temp`이고 PUBLIC, `inv_kernel`, `inv_audit_reader`는 실행할 수 없다(42501). 소유자는 로그인,
superuser, BYPASSRLS, 상속이 꺼져 있고 소속 관계와 소유한 표가 없다. 없는 버전과 다른
테넌트의 버전은 똑같이 거짓이라 존재 여부가 드러나지 않는다.

## 0089에서 늘어난 함수 한 개 — Claude 확인, 2026-12-31

새 DB를 0089까지 올려 읽었다. 정의 SHA-256은 정책과 같다.

| 함수 | 소유자 | 실행 | 필요한 이유와 확인한 경계 |
|---|---|---|---|
| `public.reduce_project_authority` | `inv_project_authority_owner` | 없음(트리거 전용) | 프로젝트 역할이 바뀌거나 빠질 때, 사용자가 중지되거나 로그인 연결이 바뀔 때, 업무 주체가 꺼질 때 커널의 프로젝트 권한을 같은 거래에서 줄인다. 업무 쪽 역할은 `inv.project_grants`를 고칠 수 없다. 기존 값과 AND로만 계산하므로 권한을 늘리지 않는다. 업무 프로젝트에 연결된 권한만 바꾼다. |

`search_path`는 `pg_catalog, pg_temp`이고 PUBLIC, `inv_app`, `inv_kernel`, `inv_audit_reader`는 직접 실행할 수
없다. 소유자는 로그인, superuser, BYPASSRLS, 상속이 꺼져 있고 소속 관계와 소유한 표가 없다. 가진 권한은
`business_projects`, `business_subjects`, `project_grants`의 필요한 열 SELECT와 `project_grants`의
`enabled`, `can_request`, `can_approve` UPDATE뿐이다. 세 표는 RLS가 강제되어 있고 이 소유자 전용
정책은 없다. PUBLIC 테넌트 정책을 그대로 받으므로 테넌트 설정이 비었거나 다르면 0행을 본다.
함수는 바뀐 행의 테넌트로 설정을 바꿔 처리하고 끝나면 이전 값으로 돌려놓는다.

# 생성·pin 절차

1. reviewer-owned source
   `docs/vault/30_Development/Evidence/s11-security-allowlist-reviewed-source-v1.json`을
   변경한다.
2. `python tools/write_ac11_security_allowlist.py`로 allowlist를 생성한다. policy 함수
   set 또는 collector baseline disposition set이 다르면 exit 2다.
3. 생성된 allowlist의 Git blob·canonical SHA-256을 집계기에 고정한다.
4. 이 allowlist가 들어간 commit을 security target의 `sourceDocument`로 repin하고,
   target registry blob을 집계기와 모든 importer에 같은 commit에서 회전한다.
5. exact-head hosted security lane에서 `SEC-DEF-001` canonical verdict가 더 이상
   `INVALID_RUN`이 아님을 확인한다. RLS는 빈 audit 표면 `NOT_OBSERVED`일 수 있으며 이를
   PASS로 올리지 않는다.

## 0091의 승인 방식과 사용 증명

0091_single_operator_approval의 기본 함수 정책에서 기존 24개 서명과 그 실행 역할을 유지한다. 기존 public.model_execution_confirmed(text)는 단독 방식일 때 해당 승인과 명령에 연결된 승인 결정 및 사용 증명을 확인한다. 두 사람 방식의 서로 다른 투표자 수 검사는 유지한다.

아래 역할은 기본 정책의 executeRoles 값이다. 별도 부여 없음은 일반 역할에 추가 실행권을 주지 않는 내부 호출 또는 트리거다. inv_kernel은 인증된 제어 요청에서 호출하는 역할이다. 전환 원장 전용 함수는 별도 정책으로 검사한다.

| 추가 서명 | 실행 역할 | 필요한 이유 |
| --- | --- | --- |
| `inv.consume_single(uuid, text, text, text)` | 별도 부여 없음 | 승인된 요청의 대상과 실제 사용 번호를 연결해 한 번만 소비한다. |
| `inv.consume_single_document(uuid, text, uuid, text, text)` | 별도 부여 없음 | 등록 문서의 목적·작업 번호·원문 해시를 대조한 뒤 소비한다. |
| `inv.decide_single_request(uuid, uuid, text, text, text, text, text, timestamp with time zone, text[])` | inv_kernel | 확인값과 재로그인 증거, 대기 시간과 현재 권한을 대조한 뒤 결정을 기록한다. |
| `inv.enforce_approval_mode()` | 별도 부여 없음 | 상태 변경 때 승인 방식과 그 방식의 결정·사용 조건을 적용한다. |
| `inv.finish_login_measurement(uuid, uuid, text, text, text, timestamp with time zone, text[])` | inv_kernel | 발급한 측정과 새 로그인 시각·인증 수단을 대조해 측정을 끝낸다. |
| `inv.grant_new_project_operator()` | 별도 부여 없음 | 0082의 전용 생성 역할이 프로젝트 최초 소유자의 요청 권한을 넣을 때만 실행하는 트리거다. 검색 경로는 `pg_catalog,pg_temp`로 고정한다. 같은 조직의 지정 운영자와 사람, 활성 계정과 소유자 자격, 승인 권한을 잠금 아래 대조한다. 단독 방식으로 부여한 승인에는 방식 번호를 기록하고 두 사람 방식으로 복귀할 때 회수한다. 기존 수동 권한은 유지한다. |
| `inv.issue_single_challenge(uuid, uuid, text, text, text)` | inv_kernel | 대기 시간이 지난 요청에 지정 운영자용 확인값을 연결한다. |
| `inv.lock_approval_mode(uuid)` | inv_kernel | 해당 조직의 방식 행을 공유 잠금하고 이력과 버전을 대조한다. |
| `inv.open_single_request(uuid, text, text)` | inv_kernel | 등록된 작업에 대해 지정 운영자의 승인 대기 요청을 만든다. |
| `inv.refuse_single_contribution()` | 별도 부여 없음 | 단독 방식에서 제공 폴더의 새 등록과 활성화를 막는다. |
| `inv.refuse_single_deployment()` | 별도 부여 없음 | 단독 방식으로 모델 배포에 표를 넣는 경로를 막는다. |
| `inv.refuse_single_vote()` | 별도 부여 없음 | 단독 요청을 두 사람 투표 경로에서 처리하지 못하게 한다. |
| `inv.register_single_document(uuid, text, uuid, bytea)` | 별도 부여 없음 | 조직·목적·작업 번호에 승인 대상 원문과 해시를 묶는다. |
| `inv.require_single_document_use()` | 별도 부여 없음 | 작업 행을 넣을 때 같은 거래에서 일치하는 문서를 소비했는지 확인한다. |
| `inv.require_single_document_work()` | 별도 부여 없음 | 소비된 문서에 실제 작업 행이 없으면 거래를 거절한다. |
| `inv.single_operator_permitted(uuid, text, text, text, text, uuid)` | 별도 부여 없음 | 현재 사용자와 조직·프로젝트 권한을 작업 종류별로 확인한다. |
| `inv.single_use_proof(uuid, text, text)` | inv_kernel | 대상에 해당하는 결정, 사용 번호와 원문 해시를 대조할 증거를 읽는다. |
| `inv.stamp_approval_mode()` | 별도 부여 없음 | 요청 생성 시 조직의 방식과 버전을 기록한다. |
| `inv.start_login_measurement(uuid, text, text, text)` | inv_kernel | 방식 전환 전 로그인 측정의 사용자·클라이언트와 일회성 확인값을 고정한다. |
| `inv.suggest_containment(uuid, uuid, text, text, text, text)` | inv_kernel | 제어 제안을 기록해 실제 제어 명령과 구분한다. |

v2 검토 원본의 서명을 정렬하고 `python tools/write_ac11_security_allowlist.py`로 생성한 뒤 `--check`로 대조한다. 함수 정책과 검사기의 Git blob, 허용 목록의 Git blob과 정규화 SHA-256, 서명 수를 같이 고정한다. 브라우저 검증과 RLS 예외는 바꾸지 않는다. 0090 영수증은 원본 커밋에 당시 검사기·함수 정책·허용 목록·표 목록이 함께 있을 때만 재판정한다.

0091의 이전 43개 서명으로 만든 영수증은 해당 소스의 함수 정책, 검사기, 허용 목록, RLS 표 목록이 모두 당시 고정값과 일치할 때만 재판정한다. 새 목록은 기존 43개와 생성 트리거를 합친 44개다.
