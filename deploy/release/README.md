# 역할별 최종 제품 배포

이 자산은 합성 배포 경로다. 실제 PC·운영 DB·노드 mTLS·로그인 13판을 자동 변경하지 않는다.

## 소유권과 기동 순서

1. 로그인 이전 전에는 PC3 기존 HTTPS 관문이 `cp.sv.lan:443`을 소유하고 PC2/PC3 기존 IdP가 로그인 경로를 소유한다. 새 portal virtual host는 아직 공개하지 않는다.
2. PC5 로그인 공개(`Publish`) 전에는 PC5 로그인 관문이 `idp.sv.lan:443`과 내부 9443을 소유하고 PC3 관문은 `cp.sv.lan:443`만 공개한다. Node mTLS listener와 인증서는 바꾸지 않는다.
3. PC5 로그인 공개와 실제 새 로그인·보호 API 성공 뒤에만 PC3 기존 관문에서 `portal.sv.lan:443` virtual host를 연다. PC5에는 Compose web이나 별도 443 portal을 띄우지 않는다.
4. 이후에도 PC3 관문 프로세스 하나만 두 hostname을 구별한다. `default-gateway.conf.template`은 모르는 Host를 444로 거절한다. CP와 portal 인증서 파일, static root, CSP, cookie와 callback 경로를 분리한다.
5. PC5는 로그인·관측만 유지한다. 소유자의 PC5 실행 요청이 브라우저 사용인지 로컬 프로그램 실행인지 확인한 뒤 portal만 다른 호스트로 옮길 수 있도록 portal 설정과 CP 설정을 별도 파일로 둔다.

## PC3 backend

`pc3-services.sh`는 web을 제외하고 `postgres minio control-plane worker`만 다룬다. `config`와 `ps`는 읽기 전용이다. `up`과 `stop`은 다음 승인 입력이 모두 필요하다.

- `INV_RELEASE_EXECUTE=1`
- `INV_RELEASE_SOURCE_SHA`와 `INV_RELEASE_APPROVED_SHA`가 같은 전체 소문자 SHA
- 비어 있지 않은 `INV_RELEASE_BACKUP_RECEIPT`

```bash
bash deploy/release/pc3-services.sh config
bash deploy/release/pc3-services.sh ps
```

이 스크립트는 migration, DB 생성, volume 삭제, 이미지 rebuild, 자동 rollback을 실행하지 않는다. 기존 DB는 그대로 둔다. migration은 별도 백업 확인과 명시적 `INV_MIGRATION_DSN`이 있는 운영자 명령으로만 실행한다. Compose web을 전체 스택으로 띄우는 경로는 사용하지 않는다.

## PC5 읽기 전용 preflight

```powershell
powershell -File deploy/release/pc5-preflight.ps1 -MinFreeMiB 3328
```

가용 메모리, `SaintVisionIdP`·`SaintVisionIdPGateway`, 443/9443 listener의 PID·프로세스 이름을 JSON으로 보고한다. 서비스·방화벽·파일을 바꾸지 않는다. 실제 listener가 승인된 프로세스인지 사람이 release manifest와 대조해야 한다.

## 관문 설정과 복귀

- `nginx/default-gateway.conf.template`과 `nginx/portal-gateway.conf.template`만 portal 변경 대상이다. 기존 CP server와 Node mTLS 설정은 candidate에 넣지 않는다.
- `tools/role_gateway_apply.py`는 candidate를 먼저 검사하고, CP·Node mTLS digest와 heartbeat 명령이 전후 같은지 확인한다. 검증 실패 시 portal 파일만 이전 사본으로 되돌린다.
- portal index/assets를 제거하는 시험에서 portal은 404가 될 수 있지만 CP `/readyz`와 Node heartbeat는 계속 성공해야 한다.
- 성공 뒤에도 이전 portal 설정·자산과 release manifest를 보존한다. DB 새 쓰기 이후에는 image 복귀와 DB 복원을 분리한다.

## 실행 중 release 식별

`tools/role_release_manifest.py inspect --manifest <manifest>`는 명시한 container ID·Compose project·image ID·config file SHA-256을 읽기 전용으로 대조한다. container environment, DSN, 토큰, 비밀 파일 내용은 출력하지 않는다. 이름이나 healthy 상태만으로 같은 릴리스라고 판단하지 않는다.

## 합성 검증

`role-release-smoke.yml`은 disposable PostgreSQL과 실제 uvicorn, Nginx, RS256 서명 토큰을 사용한다. 두 hostname, unknown Host 거절, 익명 401/실제 Bearer 200, hostname별 CORS·CSP·callback, portal 장애와 CP 분리, candidate rollback, 실행 중 image/config digest를 검증한다. 결과는 항상 합성 `UNMEASURED`이며 운영 인수가 아니다.
