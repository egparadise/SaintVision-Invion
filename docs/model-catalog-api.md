# 모델과 평가 묶음 API

기본 경로는 `/v1/projects/{project_id}`입니다. 목록은 해당 프로젝트의 구성원이 조회할 수 있습니다. 생성에는 프로젝트 승인 권한과 `Idempotency-Key` 헤더가 필요합니다. 같은 요청을 같은 키로 재전송하면 최초 201 응답을 돌려줍니다. 같은 키로 내용을 바꾸거나 다른 키로 이름이 중복되는 모델 또는 이름과 버전이 중복되는 평가 묶음을 만들면 409를 반환합니다.

| 경로 | POST 요청 예시 | 201 응답 필드 |
| --- | --- | --- |
| `/models` | `{"name":"classifier","task":"ranking","description":"품질 분류"}` | modelId, projectId, name, task, description, createdAt |
| `/eval/suites` | `{"name":"quality","version":"1.0.0","cases":[{"key":"format","category":"structured_output","definition":{"expected":"ok"}}]}` | suiteId, projectId, name, version, description, caseCount, definitionSha256, createdAt |

두 경로의 GET 응답은 `{"items":[],"nextCursor":null}` 형식입니다. 항목은 생성 응답과 같습니다. limit은 기본 50, 최대 100입니다. 다음 페이지를 읽을 때 nextCursor를 after에 넣습니다. 모델 이름은 1~128자로 공백, @, /를 제외합니다. task와 description은 선택입니다. 평가 묶음은 description을 생략할 수 있습니다. cases는 1~1000개이고 key는 묶음 안에서 고유합니다. category는 structured_output, tool_selection, coding_task, policy_compliance, context_grounding 중 하나입니다. forbiddenBehaviour의 기본값은 false이고 weight의 기본값은 1입니다. 금지 항목은 weight가 1이어야 합니다.

## 모델 버전 등록

`POST /models/{modelId}/versions`에 다음과 같이 요청합니다.

```json
{"version":"1.0.0","contentSha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","byteSize":4096,"gitOperationId":"12345678-1234-4123-8123-123456789abc"}
```

응답 필드는 modelVersionId, modelId, version, stage, contentSha256, byteSize, uri, createdAt입니다. gitOperationId는 선택입니다. 릴리스에 필요한 출처를 남기려면 같은 프로젝트에서 두 사람이 승인한 push의 작업 ID를 선택합니다. 서버는 변경할 수 없는 발송 기록으로 승인 유효 기간 5분 안에 push를 요청했는지 확인합니다. 정상 발송 뒤 학습이나 결과 확인에 5분 이상 걸려도 등록할 수 있습니다. 등록 시점에도 저장소 등록, 요청자와 승인자의 권한, 승인 결정, 운영 세대와 제어 상태가 유효해야 합니다. 발송 기록이 없거나 중복되면 출처로 쓸 수 없습니다. 원시 code_commit은 직접 지정할 수 없습니다. 출처를 확인할 수 없으면 404를 반환합니다.
