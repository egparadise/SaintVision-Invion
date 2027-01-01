# 정본 Control Plane 설정

`saintvision.server:create_app --factory`는 `inv.app.create_configured_app`를 호출한다. `/healthz`는 프로세스 생존, `/readyz`는 공개 키 신뢰 파일·비소유자 DB 역할·tenant·복구 epoch 접근을 확인한다. Workspace가 없으면 응답의 `workspaceAdmission`은 `not_configured`이며 실행 가능 판정으로 사용하지 않는다.

Compose는 자동 DB 초기화/마이그레이션/운영 로그인 생성을 수행하지 않는다. 먼저 운영 절차에 따라 schema와 tenant, 프로젝트 권한 및 복구 epoch를 준비해야 한다. 빈 PostgreSQL을 기동하는 것만으로 서버가 준비되지 않는다. 전체 스택 운영 인수는 별도다. 현재 migration은 pgvector 확장을 활성화하지 않는다. 모델 선택 이전 임의 벡터 차원을 고정하지 않는다.

필수 환경 변수:

- `INV_RUNTIME_DSN`: `inv_kernel` 권한을 가진 배포 전용 LOGIN. schema 소유자·superuser·BYPASSRLS 금지.
- `INV_BUSINESS_DSN`: 업무 서비스용 배포 전용 SQLAlchemy DSN. kernel DSN과 독립적이다. 업무 서비스 활성화 시 해당 서비스 권한이 필요하다.
- `INV_RECOVERY_EPOCH`: DB의 `inv.control_epoch`와 조정된 UUID.
- `INV_CONFIG_VOLUME`: 검증 도구로 사전에 준비한 전용 Linux 설정 volume. `/run/saintvision`에 읽기 전용으로 마운트하며 자동 생성하지 않는다.
- `POSTGRES_PASSWORD`, `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`: 배포별 비밀. Git·공유 문서·명령 출력에 넣지 않는다.

준비할 설정 디렉터리의 `api.json`의 최소 형식(아래 값은 형식 설명이며 운영 인증 자료가 아님):

```json
{
  "identity": {
    "tenant_id": "11111111-1111-4111-8111-111111111111",
    "issuer": "https://identity.example.invalid/realms/example",
    "audience": "sv-api",
    "client_ids": [
      "sv-portal"
    ],
    "jwks_file": "/run/saintvision/jwks.json"
  },
  "configurationReadiness": {
    "nodeMtlsCaBundle": "/run/saintvision/node-mtls-ca.pem",
    "objectStore": {
      "providerId": "s3-compatible-v1",
      "endpoint": "https://objects.example.invalid",
      "bucket": "saintvision-artifacts",
      "region": "us-east-1",
      "credentialFile": "/run/saintvision/object-store.json",
      "prefix": "production"
    }
  },
  "allowedOrigins": [
    "https://studio.example.invalid"
  ],
  "business": true,
  "userUploads": false,
  "approvalLogin": {
    "portalOrigin": "https://studio.example.invalid",
    "receiptKeyFile": "/run/saintvision/product-receipt.pem"
  },
  "workspace": {
    "workingRoot": "/var/lib/saintvision/working",
    "snapshotObjectRoot": "/var/lib/saintvision/objects",
    "restoreRoot": "/var/lib/saintvision/restore",
    "nodeId": "nod_00000000000000000000000000",
    "resources": {
      "cpu": "res_00000000000000000000000001",
      "memory": "res_00000000000000000000000002"
    },
    "profile": {
      "version": "training:renewable:2",
      "images": [
        "sha256:0000000000000000000000000000000000000000000000000000000000000000"
      ],
      "executables": [
        "/usr/local/bin/python3"
      ],
      "max_cpu_millis": 500,
      "max_memory_bytes": 67108864,
      "max_timeout_seconds": 3600,
      "allow_terminal": true,
      "renewable": true
    },
    "policyVersion": "example-policy:1",
    "signingKeyFile": "/run/saintvision/signer-key.pem",
    "tls": {
      "ca_file": "/run/saintvision/ca.pem",
      "certificate_file": "/run/saintvision/control-cert.pem",
      "key_file": "/run/saintvision/control-key.pem"
    },
    "gitRepositories": [],
    "destinations": []
  }
}
```

위 예시는 일반 서버에 기본 노드 한 대와 업무 API를 구성하는 형식이다. 예시 주소, 조직과 노드·자원 ID, 정책 버전, 영으로 채운 이미지 해시를 실제 승인값으로 바꾼다. 창설 전에는 실행하지 않는다. 창설 마감 후 기본 노드와 나머지 네 대의 destinations, 등록된 자원, TLS 신원과 시작 키를 다시 대조한다. worker.json의 renewal.profileVersions와 policyVersions에도 같은 버전을 넣는다. 실행 서명과 TLS, 영수증은 서로 다른 키를 쓰고 영수증에는 별도 Ed25519 개인 키를 쓴다.

기본 로그인 설정에서 aud는 단일 문자열 sv-api이고 일반 클라이언트는 sv-portal이다. 별도 재인증 클라이언트 sv-approval은 client_ids에 넣지 않는다. allowedOrigins와 approvalLogin.portalOrigin에는 같은 HTTPS 출처를 넣고 일반 로그인은 그 출처의 /callback, 승인 로그인은 /approval-callback만 각각 등록한다. 이 설정은 승인 방식을 전환하거나 포털을 공개하지 않는다.

빈 gitRepositories는 Git 반영을 허용하지 않는다. userUploads가 false이면 사용자 파일 올리기와 이에 의존하는 자료 등록은 사용할 수 없다. 파일을 쓰는 현장에서는 객체 저장소 TLS와 쓰기 증거를 준비하고 userUploads를 true로 바꿔 별도로 검증한다.


`jwks.json`은 관리자가 검증한 공개 RSA 키만 포함하는 로컬 신뢰 묶음이다. `{ "issuer": "동일 issuer", "expiresAt": 정수 Unix 시각, "keys": [RS256 공개 JWK] }` 형식이며 만료는 현재부터 7일 이내다. 실제 issuer/audience/client와 키 출처를 확인한 뒤 배포한다. 로그인 서버의 개인 키는 넣지 않는다. 네트워크에서 임의 키를 자동 신뢰하지 않는다.

`configurationReadiness.nodeMtlsCaBundle`이 참조하는 파일은 같은 입력 디렉터리에 두며 `tools/prepare_server_config.py`가 검증된 Linux config volume으로 복사한다. 운영 route는 경로 문자열 존재만 보지 않고 PEM을 읽어 `BasicConstraints.ca=true` 인증서가 하나 이상인지 확인한다. `objectStore`의 여섯 안쪽 키는 exact set이며 오타·미지 키·누락 키는 startup을 거부한다. endpoint는 자격증명 없는 root HTTP(S) URL, bucket·region·prefix는 canonical 값이어야 한다. `object-store.json`은 정확히 `accessKeyId`와 `secretAccessKey`만 가진 0600·single-link·bounded regular file이다. 값·경로·자격 내용은 응답에 나오지 않고, 실패하면 `INV_NODE_MTLS_CA_BUNDLE`, `INV_OBJECT_STORE_ENDPOINT`, `INV_OBJECT_STORE_BUCKET`, `INV_OBJECT_STORE_CREDENTIAL_FILE` 중 해당 호환 이름만 `unresolvedSettings`에 남는다. 과거 `objectStoreEndpoint`와 새 `objectStore` 블록을 동시에 지정하면 호환 fallback 없이 startup을 거부한다.

Workspace에 `snapshotObjectRoot`와 `restoreRoot`가 **둘 다** 구성된 경우에만 API가 `snapshotObjectRoot`의 `local-bounded-v1`을 read registry에 등록하며, 준비된 S3 provider가 있으면 함께 등록한다. Local output을 쓸 때 delivery worker의 `outputRoot`는 API의 `snapshotObjectRoot`와 같은 영속 디렉터리여야 한다. 둘이 다르면 같은 provider ID라도 bytes가 없어 복원이 503으로 닫힌다. 이는 dual-write가 아니다. 새 output의 writer는 실행 worker에 명시된 한 provider다. 저장 행의 `provider_id`는 registry의 read provider를 선택하고, mutation/delete는 주입된 writer가 row provider와 정확히 같을 때만 허용한다. 등록되지 않은 provider, writer와 다른 row, 또는 현재 설정과 prefix가 다른 locator는 fallback 없이 `STORE-0001`/503/retryable로 닫힌다. Workspace restore와 checkout도 이 registry 선택 후 provider→DB 재검증을 수행한다.

API와 delivery worker 컨테이너는 동일한 검증 완료 `api.json`을 읽도록 `INV_API_CONFIG`를 같은 컨테이너 경로로 지정하고, 그 파일과 `credentialFile`이 든 Linux config volume을 둘 다 read-only mount한다. worker의 `INV_WORKER_CONFIG`는 별도이며 Local 전환 호환용 `outputRoot`와 새 S3 `objectStore`를 동시에 활성화하면 startup을 거부한다. providerId·prefix·endpoint·자격 또는 Local root를 바꾸기 전에는 새 dispatch를 중지하고 기존 delivery·output ingestion·upload/collect를 drain한 뒤, 기존 row의 provider를 계속 읽을 수 있는 구성을 유지하거나 명시적 migration/복구를 완료한다. 그 확인 전에는 옛 provider 설정·volume·자격을 제거하지 않는다.

`modelRegistryPolicy`도 같은 `api.json`에서 API와 delivery worker가 각각 읽는다. worker에 따로 적는 곳은 없다. 값이 잘못되면 worker도 시작하지 않고, 값이 없으면 등록 모델 실행은 `MODEL-0008`로 거부되어 시작 전에 실패로 끝난다. 시작할 때 한 번만 읽으므로 정책을 바꾸면 API와 worker를 함께 다시 시작한다. 한쪽만 바뀐 동안에는 등록 모델 실행이 거부된다.

컨테이너 UID/GID `65532:65532`가 디렉터리를 탐색하고 파일을 읽을 수 있어야 한다. Linux 설정 파일은 일반 파일이고 group/other 쓰기 권한이 없어야 한다(예: 소유자 65532, 파일 0600, 디렉터리 0700). 이 서버의 Windows bind mount는 파일이0777로 노출되어 trusted_file 검사가 실제 거부했다. 아래 전용 Linux volume 준비 경로를 사용한다. 운영 키 파일에 일괄 chmod/chown을 적용하지 않는다.

환경을 안전하게 제공한 뒤 `docker compose -f docker-compose.prod.yml config --quiet`로 필수 설정을 검증한다. 실제 기동은 별도 운영 인수 단계다. 미설정 factory가 시작을 거부하거나 `/readyz`가 비정상이면 웹 서비스의 healthy 의존 조건을 충족하지 않는다. 기존 SQLite 개발 작업대의 로그인/예시 데이터를 운영 인증으로 옮기지 않는다.


## 후보 이미지와 Workspace 인수

`docker build -f deploy/Dockerfile.backend --build-arg INV_RELEASE_SOURCE_SHA="$(git rev-parse HEAD)" -t saintvision-backend-candidate:<source-sha> .`로 별도 후보 이미지를 만든다. 운영 컨테이너를 교체하기 전에 격리 PostgreSQL에 migration head를 적용하고 비소유자 로그인으로 `/readyz`와 권한별 `/v1/projects`를 검증한다.

추가 Docker 시험은 `tests/integration/test_server_container.py`다. 전용 폐기 클러스터의 `INV_TEST_ADMIN_DSN`, 후보 `INV_TEST_SERVER_IMAGE`, 후보 컨테이너에서 접근할 **그 시험 DB만의** `INV_CONTAINER_TEST_DB_HOST`(포트5432)를 명시해야 한다. 다른 클러스터 주소를 넣지 않는다. 시험별 난수 컨테이너/volume만 생성·제거한다. Linux volume UID65532/0600·읽기 전용 mount 경계 시험과 Windows bind mount 인수는 별개다.

Workspace 설정에는 `workingRoot`, `nodeId`, CPU·memory의 서로 다른 resource ID, digest로 고정한 sandbox profile, `policyVersion`, Ed25519 `signingKeyFile`, 명시적 TLS CA·client certificate·private key가 모두 필요하다. `workingRoot`는 Linux의 서비스 소유 개인 디렉터리여야 하며 쓰기 가능한 전용 영속 volume으로 준비한다. 시험의 tmpfs는 운영 영속 Workspace 대체물이 아니다. 서명 키와 TLS 개인 키는 소유자만 접근 가능해야 한다. 이 키들은 앞의 공개 identity trust 파일과 별도이며, 실제 운영 키는 인증된 전용 경로로 제공한다.

`workspaceAdmission: configured`는 설정을 읽었다는 뜻이다. `executionDispatcher: external-worker-required`이면 별도 dispatcher가 여전히 필요하다. 실제 Node의 mTLS, image/profile capability, 프로젝트 Node 소속, CPU·memory resource 등록, 승인·Lease·kill switch가 검증되기 전에는 실행 가능한 Node로 표시하지 않는다. 합성 profile/TLS와 메모리 resource ID를 쓰는 후보 기동 시험은 원격 작업 실행이나 영속 복구 시험이 아니다.


## 업무 API 활성화와 영속 volume 적용

실제 업무 factory는 `INV_BUSINESS_DSN`을 읽는다. `INV_DATABASE_URL`은 이 factory의 대체 변수가 아니다. DSN은 `postgresql+psycopg://` 형식으로 제공하고 runtime과 **같은 host/port/database 및 연결 옵션**을 사용한다. 로그인은 `inv_app` 구성원이면서 `inv_kernel` 구성원이 아닌 별도 비소유자 role이어야 한다. 같은 JWT라도 등록된 public.users의 subject만 업무 계정으로 인정한다. 자동 사용자 등록이나 토큰의 임의 역할 부여는 없다.

`api.json`에 `"business": true`를 추가하면 업무 API를 활성화한다. 프로젝트가 생성되어도 `kernelLinked=false`일 수 있으며, 운영자의 계정·프로젝트 연결 전에는 Run 생성을 거부한다. Workspace 생성과 실제 실행 가능 상태는 별개다.

PC3에서는 설정을 복사하기 전에 호스트에서 `sudo bash deploy/release/prepare-workspace-data.sh`를 실행한다. `workingRoot`는 `/var/lib/saintvision/working`, `restoreRoot`는 `/var/lib/saintvision/restore`, `snapshotObjectRoot`와 로컬 worker의 `outputRoot`는 `/var/lib/saintvision/objects`로 정한다. S3를 쓰면 worker의 `outputRoot`를 생략한다. 기존 /workspaces 볼륨이 있으면 빈 폴더로 전환하지 않는다. 쓰기를 동결하고 기존 자료를 백업한 뒤 같은 자료를 새 위치에 복원하고 파일별 일치를 확인한다. 이관 여부를 확인할 수 없으면 배포를 멈춘다. 갱신 키는 시작 서명 키와 다른 키여야 한다.

정상 운영 중 `docker inspect --type container --format '{{.Image}}' saintvision-postgres` 결과를 `INV_POSTGRES_IMAGE_ID`로 승인 기록에 보관한다. 명시적 stop 후에는 [PC3 복구 절차](release/README.md#pc3-data)에 따라 `recover-data`, DB와 저장소 준비 확인, `preflight`, `up` 순으로 실행한다. DB와 세 폴더의 동시점 백업 및 복원 규칙도 같은 절차를 따른다.

```powershell
docker compose -f docker-compose.prod.yml -f docker-compose.workspace.yml config --quiet
```

준비한 volume의 owner65532:65532/mode0700, 백업·복원 경로를 확인한 후 후보에 적용한다. 컨테이너 재시작 후 파일 보존은 기본 인수 조건이며, 실제 편집 API·Step/PTY·Node mount·분산 복구 인수는 추가로 필요하다.


## Windows에서 설정 volume 준비

`tools/prepare_server_config.py`는 api.json과 그 안에서 참조하는 공개 신뢰 키·Workspace 서명 키·TLS 파일만 새 Linux volume으로 옮긴다. 참조 경로는 `/run/saintvision/<파일명>` 형식이며 실제 파일은 입력 디렉터리 바로 아래에 둔다. 다른 파일이나 외부 경로는 복사하지 않는다. 후보 이미지의 **sha256 image ID**를 명시한다.

```powershell
python tools/prepare_server_config.py --directory <보호된-설정-디렉터리> --volume <새-API-volume-이름> --worker-volume <새-worker-volume-이름> --image sha256:<검증한-이미지-ID>
```

`worker.json`이 있으면 `--worker-volume`은 필수다. API 설정과 그 참조 파일은
`INV_CONFIG_VOLUME`으로 지정한 volume의 `/run/saintvision`에, `worker.json`과 Node TLS
자료는 `INV_WORKER_CONFIG_VOLUME`으로 지정한 별도 volume의
`/run/saintvision-worker`에 배치된다. 두 volume은 서로 다른 이름이어야 하며 둘 다
read-only로 mount된다. control-plane은 worker volume을 mount하지 않는다.

복사 바이트 hash·owner65532·0600·현재 identity 신뢰 묶음을 컨테이너에서 검증한다. 실패하면 이번에 만든 volume만 정리하고, 기존 volume·입력 파일은 보존한다. 성공 receipt의 volume 이름을 `INV_CONFIG_VOLUME`에 지정한다. 이 도구는 서버 기동·DB 수정·Workspace 실행을 하지 않는다. 설정 변경 시에도 새 volume을 검증한 후 전환하며, 기존 운영 volume을 덮어쓰지 않는다. Workspace 개인키의 실제 용도·mTLS 유효성은 후보 서버 기동/Node 연결 단계에서 별도로 검증된다.

업무 API의 인증 헤더 누락은 이제401/WWW-Authenticate: Bearer로 커널 및 실제 OIDC 거부와 일치한다. 인증된 사용자의 프로젝트 실행 권한 부족은403을 유지한다.


## Migration 권한 그룹 사전 검사

온라인 Alembic은 migration 실행 전에 기존 `inv_app`·`inv_kernel` 그룹을 검사한다. LOGIN/SUPERUSER/BYPASSRLS/CREATEDB/CREATEROLE/REPLICATION 중 하나라도 있으면 schema 쓰기 전에 거부한다. 그룹이 없으면 기존 초기 migration이 생성한다. 정상 그룹은 upgrade/replay를 허용한다.

거부된 그룹을 자동 ALTER하거나 세션을 끊지 않는다. 운영자가 실제 로그인 역할과 의존 관계를 확인하고 별도 승인 절차로 조정한다. 이 검사는 그 시점의 직접 role 속성을 확인하며 모든 ACL·membership·password 상태를 검증하는 전체 운영 감사가 아니다. 동시 관리자의 ALTER ROLE을 봉쇄하지 않는다. Offline SQL 생성은 실DB 권한 검사 증거가 아니므로 실제 적용 전 온라인 검증이 필요하다.

## 선택 로컬 모델과 표본 검사

기존 설치는 추가 옵션 없이 그대로 준비한다. 모델을 쓸 때는 서버의
`/var/lib/saintvision/models` 아래에 기여별 읽기 전용 디렉터리를 두고 API 사용자에게
읽기 권한을 준다. `prepare_server_config.py --model-verifier-file`에 비공개 JSON 파일을
지정한다. 최상위에는 `maxReadBytes`와 `roots`를 두며 각 항목은 Workspace의 `nodeId`,
등록한 `contributionId`, 양의 정수 `contributionVersion`, 위 디렉터리 아래의 절대
`path`를 갖는다. 파일 자체는 설정 볼륨에 복사하지 않는다. 이미 api.json에
`modelVerifier`가 있으면 추가 옵션을 생략한다. 선택 `--storage-sample`은 업무 API가
켜져 있을 때 Workspace의 세 TLS 경로를 그대로 사용한다.

새 API와 작업자 설정 볼륨을 준비하고 기존 두 볼륨과 모델 사용 여부를 보존한다.
`INV_CONFIG_VOLUME`, `INV_WORKER_CONFIG_VOLUME`, `INV_LOCAL_MODELS=1`을 동일한
배포 환경에 저장하고 pc3-services.sh의 기존 preflight와 up 절차를 따른다.
되돌릴 때는 이전 배포 기록과 함께 `INV_ROLLBACK_CONFIG_VOLUME`,
`INV_ROLLBACK_WORKER_CONFIG_VOLUME`, `INV_ROLLBACK_LOCAL_MODELS`(0 또는 1)를 모두
지정한다. 복귀 후 재생성용 배포 환경도 이전 값으로 유지한다. 인증서를 바꿀 때도
기존 볼륨을 수정하지 않고 새 볼륨을 준비한다.

실행에는 이미 커밋된 매니페스트와 최대 32 KiB의 CPU 모델 입력이 필요하다.
`POST /v1/projects/{project}/model-runs/prepare`에는 modelId, modelVersion, workload를
보낸다. 재시도는 두 모델 필드 대신 parentRunId를 보낸다. workload.targetNodeId 또는
최상위 nodeIds로 후보를 좁힐 수 있다. 고정 입력과 새 승인 요청을 확인하고 두 명이
각자 승인하면 요청자가 `POST /v1/projects/{project}/runs/{runId}/model-enqueue`에
approvalId를 보낸다. 각 POST에는 고유한 Idempotency-Key가 필요하다. 같은 요청의
전송 오류에만 키를 재사용한다. 예약은 300초이며 실패 후 반납된 실행에 한해 최초를
포함해 세 세대까지 허용한다. 가용성 조회는 예약을 보장하지 않는다.
