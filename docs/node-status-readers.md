# 업무 목록의 노드 상태를 읽는 곳

0087은 노드의 첫 인증된 관측을 받아 업무 목록에 연결합니다. 이때 `public.nodes.status`는 `enrolling`으로 남고 연결 기록(`inv.business_node_links`)이 등록을 대신합니다. 그래서 이 값을 `active`와 바로 비교하면 정상 노드를 거절합니다.

판정은 두 함수가 하고 근거는 하나(`public.business_node_state`)입니다. 커널과 도구는 `inv.business_auth.catalogued`, 업무 서버는 `saintvision.services.authenticated_nodes`를 씁니다. 연결된 노드는 같은 조직, 현재 복구 번호, 관측한 인증서와 채널, 15초 안의 하트비트가 모두 맞고 격리, 비우기, 제외, 인증서 교체 뒤 미확인 상태가 아닐 때만 통과합니다.

| 쓰는 곳 | 읽는 방법 | 연결된 노드 |
|---|---|---|
| 제공 폴더 점검 `storage_commit.py` | `catalogued` | 고침 |
| 모델 기록 `model_commit.py` | `catalogued` | 고침 |
| 모델 위치 확인과 모델을 쓰는 배치 `model_locality.py` | `catalogued` | 고침 |
| 준비 상태 도구 `operational_readiness.py` | `catalogued` | 고침 |
| 장비 목록과 상세, 자원 풀, 폴더 등록, 제공량 (업무 서버) | `authenticated_nodes` | 원래 맞음 |
| 같은 서비스의 커널 없는 실행 | `status = 'active'` | 해당 없음. 제품 서버는 이 길로 가지 않음 |
| 실행 준비 상태(start-readiness), 일반 배치와 임대 | `inv.nodes`의 상태와 하트비트 | 원래 맞음. 업무 목록 상태를 읽지 않음 |
| 노드 자격 증명, 프로젝트 실행 준비 도구 | `retired`만 거절 | 원래 맞음 |
| 노드 연결 확인 도구 `link_business_node.py` | 사람에게 보여 주기만 함 | 해당 없음 |
| 경보 도구 `alarm_check.py` | `inv.nodes` | 원래 맞음 |
| 화면 | 업무 서버가 준 상태. 준비된 노드는 `active`, 아니면 `draining`, `retired`, `lost` | 원래 맞음. `enrolling`은 제품 서버에서 화면으로 오지 않음 |

새로 읽는 곳이 생기면 `tests/test_node_inventory_readers.py`가 실패합니다.

## 동시 실행 표시의 한계

노드 화면의 동시 실행 한도와 내 프로젝트가 사용 중인 자리를 함께 보면 같은 조직의 다른 작업 수를 짐작할 수 있습니다. 같은 조직 안에서 이 정도의 추정이 가능한 점은 허용합니다. 서버 응답에는 다른 프로젝트의 작업 수나 종류를 직접 넣지 않습니다.
