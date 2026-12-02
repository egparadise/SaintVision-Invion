# SaintVision Intranet Portal Web Deployment (Card 156)

## 1. 아키텍처 및 배포 토폴로지

사내망 포털 웹 애플리케이션(`apps/web`)을 노드2(object store 노드)에 안전하게 배포하기 위한 비root Nginx 정적 서빙 및 동일-origin 리버스 프록시 자산입니다.

- **서비스 도메인**: `portal.sv.lan`
- **배치 대상 노드**: 노드2 (object store 노드, Docker 지원)
- **동일 Origin 리버스 프록시 (Reverse Proxy Topology)**:
  - 브라우저 클라이언트는 동일 출처(`https://portal.sv.lan`)로 정적 자산, REST API(`/v1/`), SSE 이벤트 스트림, 터미널 WebSocket에 단일 접근합니다.
  - Nginx는 `/v1/`, SSE(`proxy_buffering off;`), 터미널 WebSocket(`Upgrade $http_upgrade`, `Connection $connection_upgrade`)을 업스트림 제어 평면(`https://control_plane`)으로 안전하게 포워딩합니다.
  - **업스트림 TLS 검증**: `proxy_ssl_verify on;`, `proxy_ssl_trusted_certificate /etc/nginx/certs/ca-bundle.crt;`, `proxy_ssl_name cp.sv.lan;`, `proxy_ssl_server_name on;`.
  - **Fail-closed 업스트림 설정**: `PORTAL_UPSTREAM_CP_HOST`는 엄격히 `cp.sv.lan:443`으로 고정 검증되며, 미설정 또는 다른 값 주입 시 기동을 즉각 거부합니다 (설정 주입 공격 차단).
  - **업스트림 연결 풀링**: `/v1/` REST API 프록시에 `proxy_http_version 1.1;` 및 `proxy_set_header Connection "";`를 적용하여 `upstream` 블록의 `keepalive 32` 연결 풀을 온전히 활용합니다.
  - **호스트 헤더 일관성**: SSE 및 WebSocket 프록시 블록에도 `proxy_set_header Host cp.sv.lan;`을 명시하여 업스트림 가상 호스트 라우팅을 보장합니다.
- **엄격한 콘텐츠 보안 정책 (CSP)**:
  - 제어 평면 API/WS가 동일 출처(`/v1/`)로 프록시되므로, 브라우저는 외부 백엔드로 직접 cross-origin 연결을 하지 않습니다.
  - 따라서 CSP는 `connect-src 'self' https://idp.sv.lan;`으로 한정됩니다 (`'self'`는 포털 API/WS, `https://idp.sv.lan`은 Keycloak OIDC 토큰 엔드포인트).
  - `style-src 'self'`, `form-action 'self'`, `frame-ancestors 'none'`, `object-src 'none'`, `base-uri 'self'`.
- **보안 헤더 상속 무결성 (Inheritance Safety)**:
  - Nginx 1.27의 특성상 location 블록에서 `add_header`를 선언하면 상위 server/http 블록의 헤더가 상속되지 않습니다.
  - 공통 보안 헤더를 [`security-headers.conf`](security-headers.conf) 스니펫으로 분리하고, server 블록 및 `add_header`를 선언하는 모든 location 블록(`/auth-config.js`, `/index.html`, `/assets/`, `/callback`, `/v1/` 등)에 빠짐없이 `include`하여 HSTS/CSP 누락을 원천 방지합니다.
- **개인정보 및 토큰 로그 보호 (Log Privacy)**:
  - 로그 포맷 `privacy`는 `$request_method $uri $server_protocol`만을 기록하며, 쿼리 스트링(`$request`)과 `$http_referer`를 일체 기록하지 않습니다.
  - `/callback` 엔드포인트는 `access_log off;`를 지정하여 일회용 인가 코드(`code=...`)가 stdout 로그에 남지 않습니다.
- **정적 자산 불변 캐싱 및 404 분기 (M1 & L3 Invariants)**:
  - 해시가 포함된 정적 자산 디렉터리는 `location ^~ /assets/` 접두사 수식어를 사용하여 이후의 정규식 location에 의한 오버라이드를 방지하고 `Cache-Control "public, immutable"` 및 1년 만료를 보장합니다.
  - `/assets/` 외부에 위치한 알려진 정적 확장자(`.js`, `.css`, `.png`, `.svg`, `.ico` 등)의 누락 요청은 SPA fallback(`/index.html` 200)을 타지 않고 즉시 404를 반환합니다 (`try_files $uri =404;`).
- **고정 도메인 리다이렉트 및 HTTP `/healthz` 계약**:
  - 포트 80은 고정 도메인 `https://portal.sv.lan$request_uri`로 301 영구 리다이렉트하여 Host 헤더 오염 공격을 방지합니다.
  - 포트 80의 `/healthz`는 로컬 컨테이너 런타임/오케스트레이터의 활성 프로브가 TLS 핸드셰이크 오버헤드 없이 경량 루프백 점검을 수행할 수 있도록 평문 200 OK 예외를 유지합니다.

---

## 2. 파일 구성

```
deploy/intranet/portal/
├── Dockerfile                  # Multi-stage 비root Nginx 이미지 (node:22/nginx:1.27 레지스트리 실재 sha256 고정)
├── Dockerfile.dockerignore      # 포털 빌드 전용 ignore (루트 python .dockerignore 오버라이드)
├── nginx.conf                  # 동일 origin 리버스 프록시 및 정적 서빙 설정 (^~ /assets/, Host cp.sv.lan)
├── security-headers.conf       # HSTS/CSP/nosniff 공통 헤더 스니펫
├── conf.d/
│   └── upstream.conf           # 업스트림 제어 평면 정의 스니펫
├── auth-config.js              # 사내망 Keycloak IdP 연동 런타임 설정 (sv-portal)
├── portal-up.sh                # 운영 컨테이너 안전 기동/교체 스크립트 (스테이징 사전검증, 4-튜플 라벨, CA 검증, sha256 실행)
├── portal-smoke-up.sh          # 로컬 개발/스모크 전용 기동 스크립트 (격리된 smoke 튜플, certs/dev/)
├── portal-down.sh              # 운영 컨테이너 안전 정지 스크립트 (4-튜플 라벨 검증)
├── generate-dev-certs.sh       # 로컬 스모크용 임시 ECDSA P-256 인증서 생성기 (certs/dev/)
└── README.md                   # 본 가이드
```

---

## 3. 컨테이너 수명 주기 및 안전 불변식

`portal-up.sh`는 노드2의 기존 컨테이너 및 공유 환경을 침해하지 않도록 다음 불변식을 엄격히 강제합니다:

1. **소유자 라벨 4-튜플(Tuple) 컨테이너만 교체**:
   - `ai.saintvision.service=portal`
   - `ai.saintvision.workload=intranet-portal`
   - `ai.saintvision.node=node2`
   - `ai.saintvision.instance=${PORTAL_INSTANCE:-main}`
   - 교체 대상 컨테이너가 존재할 경우 4대 라벨이 모두 일치해야만 교체하며, 하나라도 다르면 즉시 중단하고 타 컨테이너를 절대 건드리지 않습니다.
   - 유휴 컨테이너 정리 시에도 정지 상태(`status=exited`)이면서 4-튜플이 완전히 일치하는 것만 안전하게 삭제합니다.
2. **스테이징 사전 검증(Preflight Canary) 및 안전 교체 (M3 & M4)**:
   - 기존 컨테이너를 중지하기 **전에**, 대상 이미지 ID(`sha256:` 64hex)를 inspect로 확정하고 동일 마운트/보안 플래그의 임시 스테이징 컨테이너(`saintvision-portal-staging-$$`)를 먼저 백그라운드로 기동합니다.
   - 스테이징 컨테이너 내부에서 `nginx -t`, HTTPS `/healthz`, `/index.html`, `/auth-config.js` 프로브를 사전 실측합니다 (HTTP fallback은 원천 금지되며 HTTPS 경로만 검증).
   - 스테이징 검증 실패 시 기존 운영 컨테이너는 일체 건드리지 않고 즉시 중단 및 보존됩니다.
   - 스테이징 검증 성공 시에만 기존 컨테이너를 안전하게 교체하며, 기동 후 `RestartCount == 0` 및 안정화(sleep 1s 후 재확인)를 검증합니다 (단일 컨테이너 교체이므로 수백 ms의 전환 창이 존재할 수 있으며, 기존 서비스 보존을 최우선으로 하는 사전검증 교체 패턴입니다).
3. **비밀의 argv 및 환경변수 주입(-e/--env/--env-file) 전면 금지**:
   - 스크립트 매개변수나 `docker run` 인자에 패스워드, 토큰, 비밀키 키워드 유입을 차단합니다.
   - `docker run` 실행 시 `-e`, `--env`, `--env-file` 플래그를 일체 사용하지 않습니다.
4. **코디네이터 결정 B2/Codex3: 호스트 UID 단일화 및 불변 파일 권한**:
   - 컨테이너는 SSH 주체 호스트 UID:GID(`--user "${PORTAL_UID}:${PORTAL_GID}"`, 기본값 `$(id -u):$(id -g)`)로 실행됩니다.
   - 이미지 내 정적 HTML 파일(`/usr/share/nginx/html`)은 `root:root` 소유, 파일 `0444`, 디렉터리 `0555`로 설정되어 비밀이 아닌 공개 웹 자산으로 모든 UID에서 안전하게 읽을 수 있습니다.
   - Card 150 PKI(#251)에서 전달된 비밀키(`server-key.pem`)는 호스트 UID 소유의 `0400` 모드, 체인 인증서(`server-chain.pem`)는 `0600` 모드이며, **스크립트가 파일 권한을 임의로 변경(`chmod`)하지 않고 원본 그대로 보존**합니다.
   - Nginx 임시 경로(`/tmp/client_temp`, `/var/cache/nginx`, PID 등)는 tmpfs(1777)로 마운트되어 실행 UID로 자유롭게 쓰기가 가능합니다.
5. **사내 CA Bundle 기반 Leaf 인증서 엄격 검증 (H1)**:
   - 운영 `portal-up.sh`는 사내 CA 번들로 인증서 체인을 검증(`openssl verify -CAfile`)합니다.
   - **자체 서명(self-signed) 인증서는 DN 정규화 비교(`-nameopt RFC2253`)를 통해 주체(subject)와 발급자(issuer)가 동일한 경우 운영 기동 시 엄격히 거부**됩니다.
   - SAN `portal.sv.lan`, EKU `serverAuth`, Basic Constraints `CA:FALSE` 필수 존재 및 `CA:TRUE` 부재, 유효기간, 공개키 해시 일치성을 전수 사전 확인합니다.
   - 로컬 스모크 및 오프라인 검증은 별도 스크립트인 [`portal-smoke-up.sh`](portal-smoke-up.sh)를 통해 격리 실행합니다.
6. **영속적 상태 디렉터리 및 원자적 Upstream 설정 (M2)**:
   - `upstream.conf`는 공유 `/tmp` 대신 영속적인 전용 `0700` 상태 디렉터리(`${HOME}/.local/state/saintvision-portal/${PORTAL_INSTANCE}`)에 보관됩니다.
   - 디렉터리 심볼릭 링크 여부를 검사하고, `mktemp`를 통해 임시 파일 생성 후 원자적(`mv -f`)으로 교체하여 지시어 주입 공격을 방어합니다.
7. **불변 Image ID 실행 (M3)**:
   - 태그(`:latest`) 대신 `docker inspect`를 통해 확인된 불변 `sha256:` 64hex Image ID로 컨테이너를 직접 실행하여 태그 교체 TOCTOU 공격을 방어합니다.

---

## 4. 빌드 및 배포 명령

### 이미지 빌드

루트 `.dockerignore`는 파이썬 전용이므로, BuildKit을 통해 포털 전용 ignore 파일([`Dockerfile.dockerignore`](Dockerfile.dockerignore))을 적용하여 빌드합니다:

```bash
# 리포지토리 루트에서 실행
DOCKER_BUILDKIT=1 docker build -f deploy/intranet/portal/Dockerfile -t saintvision-portal:latest .
```

### 운영 배포 기동

```bash
# 필수 1: 업스트림 제어 평면 호스트 지정 (cp.sv.lan:443 고정)
export PORTAL_UPSTREAM_CP_HOST="cp.sv.lan:443"

# 필수 2: 승인된 불변 이미지 ID (IMAGE ID, sha256:64hex config ID)
# 승인 출처 계약 (사내망 폐쇄망 registry 부재에 따른 단일 계약):
# - 승인 출처: Hosted CI 파이프라인에서 빌드한 이미지를 `docker save`한 tarball을 아티팩트로 등록하고,
#   그 tarball의 SHA-256 및 Docker config Image ID(.Id, sha256:64hex)를 커밋 SHA와 결속된 릴리스 증거(Evidence JSON)에 기록합니다.
# - 노드2 운영 배포 절차: 노드2에서 전달받은 tarball SHA-256 검증 -> `docker load` -> `docker image inspect --format '{{.Id}}'` 결과가
#   릴리스 증거에 봉인된 PORTAL_IMAGE_ID와 일치해야만 기동이 승인됩니다.
# - 주의: 로컬 임의 재빌드로 생성된 Image ID는 승인 출처 값이 아니므로 운영 기동이 엄격히 거부됩니다.
export PORTAL_IMAGE_ID="sha256:<approved-image-id-from-release-evidence>"

# 필수 3: Card 150/151 사내 루트 CA DER 지문 allowlist (콜론/공백 무관, 소문자 정규화 비교)
# 주의: 번들 파일 해시(trustBundleDigestSHA256)가 아닌, 루트 CA 인증서 자체의 SHA-256 DER 지문이어야 합니다 (R5-M1).
# 산출 명령: openssl x509 -in root-ca.crt -noout -fingerprint -sha256 | sed 's/.*=//; s/://g' | tr '[:upper:]' '[:lower:]'
export PORTAL_ALLOWED_ROOT_FINGERPRINTS="<64-hex-root-ca-der-fingerprint>"

# 선택: 사내망 내부 DNS 미구성 또는 스테이징/테스트 환경용 호스트 매핑 (컨테이너 --add-host 주입, R4-H1 / R5-M3)
# 컨테이너 내부에서 업스트림 제어 평면(cp.sv.lan)과 IdP(idp.sv.lan)를 해석할 수 있도록 IP를 지정합니다.
export PORTAL_ADD_HOSTS="cp.sv.lan:192.168.1.10 idp.sv.lan:192.168.1.11"

# 인증서 디렉터리 지정 (기본값: deploy/intranet/portal/certs)
# 요구 파일: server-chain.pem (0600), server-key.pem (0400), ca-bundle.crt
export PORTAL_CERTS_DIR="/path/to/certs"

# 컨테이너 실행 (호스트 사용자 UID 매핑, B2 방식)
# 스테이징 사전 검증(preflight staging) 통과 후 기존 컨테이너를 백업으로 보존하며 안전 교체(swap)를 진행합니다.
# 교체 후 docker run 실패 또는 HTTPS 프로브 실패 시 즉시 이전 백업 컨테이너로 자동 롤백(rollback)되어 복원됩니다.
PORTAL_UID="$(id -u)" PORTAL_GID="$(id -g)" bash deploy/intranet/portal/portal-up.sh
```

### 릴리스 아티팩트 검증 및 적재 (`portal-load-release.sh`)

Hosted CI에서 다운로드한 릴리스 아티팩트(`portal-release-evidence.json`, `portal-image.tar`)를 노드2에서 검증하고 이미지를 Docker 데몬에 적재한 후 안전하게 운영 컨테이너를 기동합니다:

```bash
# 릴리스 Evidence 스키마 검증 -> tarball SHA-256 해시 검증 -> docker load -> config .Id 검증 -> portal-up.sh 연계
bash deploy/intranet/portal/portal-load-release.sh \
  --evidence /path/to/portal-release-evidence.json \
  --tar /path/to/portal-image.tar

# (선택) 컨테이너 기동 없이 릴리스 이미지 검증 및 Docker 데몬 적재만 수행할 경우:
bash deploy/intranet/portal/portal-load-release.sh \
  --evidence /path/to/portal-release-evidence.json \
  --tar /path/to/portal-image.tar \
  --verify-only
```

기존 v1 Evidence와 위 호출 형식은 그대로 지원한다. 새로운 서명된 rollback 후보는 아래 v2 절차를 사용한다.

### 서명된 rollback 후보 선택

Frontend Build & Test를 대상 source branch에서 `workflow_dispatch`로 실행하고 의도한 후보의 `release_id`(예: `RC.1`)를 입력한다. 일반 PR/push job에는 서명 권한이 없으며, dispatch에서 producer가 성공하고 `release_id`가 명시된 경우에만 별도 attestation job이 Sigstore bundle을 만든다. 이 서명은 CI provenance이며 운영자 인수나 운영자 대신 서명하는 행위가 아니다.

같은 producing run에서 unsigned package artifact의 `portal-image.tar`와 signed artifact의 `portal-release-evidence.json` 및 Sigstore bundle을 받는다. v2 Evidence는 tarball SHA-256, Docker-reported image ID, release ID, producing run/attempt, repository, workflow, source SHA/ref, 원본 Actions artifact digest와 만료 시각을 결속한다. 만료된 artifact는 서명이 유효하더라도 거부된다.

```bash
bash deploy/intranet/portal/portal-load-release.sh \
  --evidence /path/to/signed/portal-release-evidence.json \
  --bundle /path/to/signed/portal-release-evidence.bundle.json \
  --tar /path/to/package/portal-image.tar \
  --release-id RC.1 \
  --expected-code-sha <intended-40-hex-source-sha> \
  --expected-run-id <intended-producing-run-id> \
  --expected-ref refs/heads/<intended-branch> \
  --verify-only
```

`--release-id`, `--expected-code-sha`, `--expected-run-id`, `--expected-ref`는 signed v2 loading에서 모두 필수인 서로 독립적인 exact-match 선택 조건이다. bundle만으로는 후보를 선택할 수 없다. 후보, source, run 또는 ref가 하나라도 일치하지 않으면, bundle이 없거나, Evidence bytes가 서명 subject와 일치하지 않으면 Docker load 전에 거부한다. v2 Evidence를 bundle 없이 v1처럼 전달하는 downgrade도 거부한다. 기존 v1 caller는 새 옵션 없이 동일하게 동작하지만, 그 경로는 서명된 rollback 후보 인수 증거로 사용하지 않는다.

`--verify-only`를 빼면 `portal-load-release.sh`가 검증된 `PORTAL_IMAGE_ID`를 설정하고, `PORTAL_IMAGE`가 미설정 또는 빈 문자열(`""`)인 경우 기본값으로 검증·적재된 Docker image ID(`$LOADED_ID`)를 지정해 `portal-up.sh`로 인계한다(패키지 tarball 안의 태그가 `saintvision-portal:latest`와 달라도 추가 재태깅이나 `PORTAL_IMAGE` 지정 없이 단일 명령으로 기동된다). 호출자가 비어 있지 않은 `PORTAL_IMAGE`를 명시적으로 override하면 그 값이 그대로 `portal-up.sh`로 전달되지만 `validate_image_and_id`의 일치 검증을 반드시 거친다 — 해석된 Docker `.Id`가 `PORTAL_IMAGE_ID`와 일치하면 검증된 image ID로 기동되고, 다르면 스테이징·교체 전에 fail-closed로 거부된다. preflight canary와 production swap/자동 rollback 정책(교체 중 기존 소유 컨테이너를 `saintvision-portal-backup-*`로 보존하고 기동·HTTPS 프로브 실패 시 자동 복원)은 기존과 같으며, 이전 서명 릴리스로 수동 rollback할 때도 동일한 단일 명령(`--verify-only` 제외)에 복원 대상의 네 exact-match 선택 조건을 지정한다. CI attestation과 자동화 예행은 CI/로더 provenance만 증명하며, 운영 ref 인가·실제 Node 2 실행·최종 운영자 인수는 별도 승인과 실측 Evidence가 필요한 운영자 전용(operator-only) 절차로 남는다.


---

## 5. 제어 평면(Control Plane) 인계 요건 (Hand-off)

- **WebSocket / API Origin 허용 목록 (`allowed_origins`)**:
  - `services/control-plane/src/inv/app.py:773-778`에 따라 제어 평면은 WebSocket 연결 및 CORS 요청 수신 시 Origin 헤더를 검증합니다.
  - 사내망 포털(`https://portal.sv.lan`)이 제어 평면의 터미널 WebSocket(`/v1/terminal/ws`, `/v1/workspaces/{id}/terminals/`) 및 REST API(`/v1/`)를 역방향 프록시하여 정상 통신하려면, **제어 평면의 `allowed_origins` 설정에 `https://portal.sv.lan`이 반드시 포함**되어 있어야 합니다.
