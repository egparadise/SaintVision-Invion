# 모델 배포 승인과 기록

0083은 배포를 기록한다. 이 요청으로 서버가 모델을 설치하거나 작업 실행 허가를 발행하지 않는다. 실행 승인 ID는 배포에 쓸 수 없다.

기본 경로는 `/v1/projects/{project_id}/models/{model_id}/versions/{version}`이다. 각 요청은 인증된 계정으로 보내며 POST에는 요청마다 새 `Idempotency-Key`를 사용한다. 응답을 잃으면 같은 계정과 키, 같은 내용을 재전송한다.

1. 요청 권한이 있는 사용자가 `POST .../deployment-approvals`에 `{"environment":"lab","contentSha256":"<64자리 소문자 SHA-256>"}`를 보낸다. 환경은 lab, staging, pilot 중 하나다. 서버가 등록한 버전의 해시와 대조한다.
2. 요청자 외의 서로 다른 승인자 두 명이 각자 `GET .../deployment-approvals/{approvalId}`에서 내용을 확인한다. 응답의 purpose, tenantId, projectId, modelId, modelVersionId, version, contentSha256, environment, recoveryEpoch, approvalId, expiresAt을 검토한다. 이 범위를 묶은 값이 approvalDigest다. voteCount는 현재까지 기록한 표 수다.
3. 각 승인자가 `POST .../deployment-approvals/{approvalId}/votes`에 `{"approvalDigest":"<검토한 응답의 approvalDigest>"}`를 보낸다. 다른 승인이나 다른 환경에서 받은 값은 사용할 수 없다. 요청과 투표는 커널의 전용 DB 연결로만 기록한다. 요청과 투표 행에는 주체와 DB 시각이 남는다.
4. 릴리스 상태인 버전에 승인 권한이 있는 사용자가 `POST .../deployments`로 `{"approvalId":"<승인 ID>","environment":"lab"}`를 보낸다. 요청 시점부터 5분 안에 기록을 끝내야 한다. 서버는 배포 기록과 같은 거래에서 현재 요청자·승인자 두 명·기록자의 계정과 프로젝트 권한, 세대, 내용, 환경 및 만료를 다시 검사한다. 성공하면 해당 승인으로 기록을 하나만 남긴다. 권한 회수, 만료, 재사용 또는 대상 불일치 시 배포는 기록되지 않는다.

두 표가 있어도 이미 소비됐거나 권한이 바뀐 승인은 쓸 수 없다. 만료되면 새로 요청한다. 과거 승인과 배포를 새 증거로 채우지 않는다.

## 릴리스의 실행 계보

모델 버전을 등록할 때 같은 프로젝트에서 작업을 시작해 얻은 `producedByRunId`를 지정한다. 릴리스할 때마다 서버가 커널 기록으로 실행 승인과 정족수, 승인 소비, 실행 시도, 성공한 결과의 확정을 대조한다. 실행 승인과 배포 승인은 각각 필요하다. 출처가 확인되지 않은 외부 모델은 릴리스를 보류한다. 계보 응답의 `missing`에 `approval`이 있으면 화면에서 해당 프로젝트의 성공한 실행과 승인 기록을 확인한다.

복구 전에 정상적으로 확정된 실행은 복구 뒤에도 인정한다. 복구 세대 UUID는 크기나 순서로 비교하지 않는다. 승인과 실행 권한의 세대가 같아야 하며, 승인 소비부터 결과 확정까지 같은 명령 ID로 이어져야 한다. 결과는 해당 실행 시도와 증거 ID까지 일치해야 한다. 서버는 결과를 확정할 때 당시의 복구 세대를 확인한다. 복원본에 확정 기록이 없으면 릴리스를 보류한다.
