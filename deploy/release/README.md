# 역할별 최종 제품 배포

파일 업로드를 켜기 전에 [쓰기 권한 증거 갱신과 정리 작업](../intranet/user-file-uploads.md)을 설치한다.

이 자산은 합성 배포 경로다. 실제 PC·운영 DB·노드 mTLS·로그인 14판을 자동 변경하지 않는다.

## 소유권과 기동 순서

1. 로그인 이전 전에는 PC3 기존 HTTPS 관문이 `cp.sv.lan:443`을 소유하고 PC2/PC3 기존 IdP가 로그인 경로를 소유한다. 새 portal virtual host는 아직 공개하지 않는다.
2. PC5 로그인 공개 전에는 PC5 로그인 관문이 `idp.sv.lan:443`과 내부 9443을 소유하고 PC3 관문은 `cp.sv.lan:443`만 공개한다. Node mTLS listener와 인증서는 바꾸지 않는다.
3. PC5 로그인 공개와 실제 새 로그인·보호 API 성공 뒤에만 PC3 기존 관문에서 `portal.sv.lan:443` virtual host를 연다. PC5에는 Compose web이나 별도 443 portal을 띄우지 않는다.
4. PC3 관문 프로세스 하나만 두 hostname을 구별한다. 모르는 Host는 444로 거절한다. CP, default, portal 인증서 경로는 각각 템플릿 변수로 주입한다.
5. PC5는 로그인·관측만 유지한다. portal만 다른 호스트로 옮길 수 있도록 portal 설정과 CP 설정을 분리하고, PC5 이전 시에는 CP로의 HTTPS upstream과 CA 검증을 사용한다.

[PC3 관찰 서비스 설치·교체·중지와 경보 점검](pc3-observer.md)을 함께 적용한다.

## PC3 backend와 기존 볼륨 보호

`pc3-services.sh`는 web을 제외하고 `postgres minio control-plane worker observer`만 다룬다. 모든 호출은 `INV_RELEASE_COMPOSE_PROJECT`를 명시해 디렉터리 이름에 의존하지 않는다. `config`와 `ps`는 읽기 전용이다.

`docker-compose.prod.yml`의 `postgres_data`와 `minio_data`는 external volume이며 실제 이름은 다음 필수 환경 변수로만 받는다. 저장소에 운영 볼륨 이름을 넣지 않는다.

- `INV_POSTGRES_VOLUME`
- `INV_MINIO_VOLUME`
- `INV_CONFIG_VOLUME`
- `INV_WORKER_CONFIG_VOLUME`

기존 저장소 서버를 교체하지 않는다. 운영자는 변경 전에 보호된 셸에서 다음 두 결과를 대조한다. 출력은 비공개 작업 기록에만 보관한다.

```bash
docker inspect --type container --format '{{.Image}}' saintvision-minio
docker image inspect --format '{{.Id}} {{json .RepoDigests}}' "$(docker inspect --type container --format '{{.Image}}' saintvision-minio)"
```

현재 서버의 RepoDigests 중 승인된 `저장소@sha256:소문자16진수64자리`를 `INV_MINIO_IMAGE`에 지정한다. current.env와 previous.env에 같은 값을 넣는다. 태그, 로컬 이미지 ID만 있는 경우, 확인할 수 없는 볼륨은 중단 사유다. 서버 이미지 변경은 별도 백업과 승인이 필요하다. 구성 검사만 하는 `config`와 실제 대조를 하는 `preflight`를 구분한다. Compose를 직접 기동하면 이 대조가 실행되지 않으므로 아래 스크립트로만 배포한다.

감사용 mc는 서버와 별개로 `docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629`를 미리 적재한다. `preflight`는 두 이미지의 로컬 존재와 서버 ID를 검사한다. 누락 시 설치를 중단한다. 업로드를 켜기 전에는 [내부 TLS 절차](../intranet/storage/upload-tls.md)에 따라 감사 명령이 현재 서버에서 실제로 성공하는지도 확인한다.

`up`과 `rollback`은 Compose 기동 전에 두 볼륨의 존재, 실행 중인 기존 PostgreSQL·MinIO 컨테이너의 volume binding, `saintvision` DB와 `inv` 스키마를 확인한다. 다른 폴더 실행, 볼륨 부재·불일치, 빈 DB, 다른 DB는 아무 서비스도 띄우지 않고 거절한다. 별도 호스트 DB나 컨테이너를 추정해 새 PostgreSQL을 띄우지 않는다.

`up`, `rollback`, `stop`은 다음 승인 입력이 필요하다.

- `INV_RELEASE_EXECUTE=1`
- `INV_RELEASE_SOURCE_SHA`와 `INV_RELEASE_APPROVED_SHA`가 같은 전체 소문자 SHA
- `role-release-backup:1` JSON `INV_RELEASE_BACKUP_RECEIPT`: `status=completed`, 승인 SHA, `database=saintvision`, 두 기존 볼륨 이름이 모두 일치

```bash
bash deploy/release/pc3-services.sh config
bash deploy/release/pc3-services.sh preflight
bash deploy/release/pc3-services.sh ps
bash deploy/release/pc3-services.sh up
```

이미지 rebuild와 pull은 `--no-build --pull=never`로 차단한다. migration, DB 생성, volume 생성·삭제는 실행하지 않는다. migration은 별도 백업 확인과 명시적 `INV_MIGRATION_DSN`이 있는 운영자 명령으로만 실행한다.

## PC5 읽기 전용 preflight와 로그인 14판 CRL

```powershell
powershell -File deploy/release/pc5-preflight.ps1 -MinFreeMiB 3328
```

가용 메모리, IdP·IdP gateway·외부 observer 서비스, TCP 80/443/9443 listener, 로그인 14판의 root/issuing CRL과 CRL bundle HTTP 상태를 JSON으로 보고한다. 서비스 미설치도 예외 없이 `Missing`과 `ready=false`로 보고한다. 서비스·방화벽·파일을 바꾸지 않는다.

TCP 80은 `Caddyfile.crl`의 `/crl/sv-https-root-g2.crl`, `/crl/sv-https-issuing-g2.crl`, `/crl/sv-https-crls-g2.pem` 경로다. HTTP 가용성만으로 폐기 검증을 대신하지 않는다. 로그인 14판 소유자는 승인된 `crls.py verify` 절차와 PC2 백업 CDP 대조를 별도로 실행하고, 실제 listener와 인증서 체인 파일을 release manifest와 대조해야 한다.

## 관문 적용과 두 복귀 경로

- `nginx/nginx.conf`, `default-gateway.conf.template`, `portal-gateway.conf.template`이 실제 배포 파일이다. `log_format privacy`는 query와 Referer를 남기지 않고 `/v1/`만 `gateway_access` JSON을 남긴다.
- portal은 TLS 1.2/1.3, HSTS, hostname별 CSP를 사용한다. `/assets`와 `/auth-config.js`에도 보안 헤더를 반복해 Nginx `add_header` 상속 덮어쓰기를 방지한다.
- HTTPS upstream은 `proxy_ssl_verify on`과 CA bundle을 사용한다. SSE는 24h, terminal WebSocket은 3600s이며 `/v1/`에 `traceparent`를 전달한다.
- `tools/role_gateway_apply.py apply`는 candidate와 CP·Node mTLS digest를 검사하고 실패 시 portal만 원복한다. 성공 후에는 같은 backup으로 `tools/role_gateway_apply.py rollback`을 실행해 화면만 되돌린다. 자산은 복사 완료 후 directory swap으로 교체한다.
- 이전 설정 볼륨을 지정한 previous.env에서 `INV_RELEASE_ROLLBACK_MANIFEST`를 설정하고 `pc3-services.sh preflight`, `pc3-services.sh rollback` 순서로 실행한다. 기본값은 다섯 서비스다. 관찰 서비스가 없던 종전 네 서비스 판으로 복귀할 때만 이전 manifest와 함께 두 명령 모두 `INV_RELEASE_LEGACY_FOUR=1`을 지정한다. 이때 관찰 볼륨과 인증서 검사를 건너뛰고 관찰 중지 경고를 출력한다. 되돌리기는 observer를 중지하며, 정상 관측을 확인하기 전에는 배정을 열지 않는다. 복귀 후 두 변수를 해제한다. 관찰 서비스 포함 다섯 개(종전 배포는 네 개) 서비스의 이전 이미지 ID가 로컬에 있고 저장소 서버 ID가 현재와 같아야 한다. 임시 Compose 파일로 ID를 직접 지정하고 기동 후 해당 컨테이너의 실제 ID를 대조한다. 태그는 바뀌지 않으므로 이후 일반 up은 다시 현재 태그를 사용한다. 대조 실패 시 배정 개방을 중단한다. pull·build·migration·DB 복원은 하지 않는다.
- DB 새 쓰기 이후에는 image 복귀와 DB 복원을 분리한다. DB 복원은 별도 승인과 복구 절차 없이는 실행하지 않는다.

## 실행 중 release 식별

`tools/role_release_manifest.py inspect --manifest <manifest>`는 container ID·Compose project·image ID·config file SHA-256과 DB의 `public.alembic_version`, `inv.control_epoch`를 읽기 전용으로 대조한다. DB 접속은 `INV_RELEASE_INSPECTION_DSN`으로 받고 읽기 전용 트랜잭션을 사용한다. container environment, DSN, 토큰, 비밀 파일 내용은 출력하지 않는다.

## 합성 검증

`role-release-smoke.yml`은 실제 Compose 렌더링, disposable PostgreSQL, HTTPS uvicorn upstream, 실제 Nginx 설정·포털 파일, RS256 서명 토큰, live gateway apply/rollback, 실제 `docker inspect`와 DB revision/epoch 대조를 실행한다. direct SQL heartbeat는 시험 fixture로만 `databaseHeartbeatFixturePersisted`에 표시하고 인증된 Node heartbeat로 승격하지 않는다. 결과는 항상 합성 `UNMEASURED`이며 운영 인수가 아니다.
