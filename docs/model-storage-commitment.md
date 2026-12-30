# 저장 파일 확정과 데이터셋 신고

모든 경로의 접두사는 `/v1/projects/{project_id}`이고 쓰기에는 Idempotency-Key가 필요하다. 같은 키에 다른 내용을 보내면 거절한다.

* canRequest로 POST `/datasets`에 name, sensitivity(synthetic, internal, restricted), 선택 description을 보내 datasetId를 받는다.
* POST `/datasets/{dataset_id}/versions`에 version, contentSha256, byteSize, recordCount, uri를 보낸다. datasetVersionId와 metadataSource=declared를 반환한다. 해시와 크기는 프로젝트의 inv://files 또는 inv://artifacts 저장 기록과 맞을 때만 storageMetadataMatched=true다. 행 수는 신고값이다. 외부 https 또는 s3 주소는 조회하지 않는다. 인증정보, 쿼리, 조각 식별자가 없는 주소만 허용한다.
* canApprove로 POST `/models/{model_id}/versions/{version}/storage-commitment`에 licensePolicy와 classification을 보낸다. 실행 계보와 저장소 실측을 확인하고 같은 판본의 파일을 끝까지 다시 읽는다. 확정은 한 번만 가능하다. 응답과 릴리스의 evidenceKind=stored-object-v1, provesNodeReadiness=false, executionVerified=false는 읽은 시점의 저장 파일만 확인했다는 뜻이다. 기기 설치나 실행, 평가기의 파일 사용은 확인하지 않는다. 보존 정책이 아니므로 이후에도 릴리스와 배포 시 다시 읽는다.

## inv.model_manifests 조회 위치

* model_commit.py의 get과 model_locality.py의 observe가 노드 형식을 요구한다. revalidate는 검증한 노드 본문의 해시를 대조한다. model_retry.py가 같은 observe를 쓴다.
* model_runtime.py의 manifest가 적재할 복제본을 고른다. model_registry_binding.py의 _current가 노드 배포용 등록을 대조한다. 양쪽 모두 노드 형식만 허용한다.
* model_view.py의 ModelCommitObservation과 ModelExecutionManifestObservation은 기존 노드 계약만 반환한다.
* stored_commitment.py의 observation은 저장소 전용 형식, 실측 ID, 객체 판본, 원본 실행과 본문 전체 해시를 대조한다. 저장소 확정은 노드 위치를 추가하지 않는다.
