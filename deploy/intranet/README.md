# deploy/intranet

파일 업로드를 켜기 전에 [쓰기 권한 증거 갱신과 정리 작업](../intranet/user-file-uploads.md)을 설치한다.

사내망 identity provider와 control plane의 OIDC 신뢰 bundle을 세우는 스크립트다.
절차·근거·검증 결과는 `docs/vault/40_Operations/사내망_IdP_호스트명_인벤토리_런북_2026-09-30.md`에 있다.

| 파일 | 어디서 실행 | 무엇 |
|---|---|---|
| `idp-up.sh` | IdP 노드 | Keycloak + 전용 PostgreSQL을 digest 고정으로 기동한다. 비밀은 노드의 `0600` 파일에서 만들고 이미 있으면 다시 만들지 않으며, **argv에도 `Config.Env`에도 값이 들어가지 않는다**. 기동 전에 정식 이름과 사내 CA를 확인하며 HTTPS만 사용한다 |
| `idp-realm.sh` | IdP 노드 | realm·client·mapper·client scope·사용자를 설정한다. **빈 Keycloak에서 realm 전체를 만들 수 있고**, 다시 돌려도 아무것도 새로 만들지 않는다. 매 실행 정본 값을 다시 적용한 뒤 **live 설정을 되읽어 판정**하며, 어긋나면 실패한다 |
| `reissue-oidc-trust-bundle.sh` | control plane 호스트 | IdP의 JWKS로 신뢰 bundle을 다시 만든다. 임시 파일에 쓰고 검증한 뒤에만 자리를 바꾸므로 실패해도 기존 bundle이 남는다 |
| `sv-oidc-trust-bundle.service` / `.timer` | control plane 호스트 | 위 스크립트를 **매일** 돌린다. bundle은 7일이면 만료되므로 주 1회로는 한 번의 실패가 곧 장애다 |
| `inventory.example.json` | — | `tools/s01_readiness_preflight.py`가 읽는 인벤토리의 **형태**. 실제 값이 담긴 파일은 저장소에 두지 않는다 |

함께 쓰는 도구:

| 도구 | 무엇 |
|---|---|
| `tools/make_oidc_trust_bundle.py` | provider JWKS → 신뢰 bundle. verifier가 거부할 것은 쓰지 않고, `--jwks-url`은 issuer origin에 결속된다 |
| `tools/check_idp_realm_config.py` | live realm 설정이 verifier의 토큰 계약과 맞는지 판정한다. `idp-realm.sh`의 마지막 단계가 이것이다 |
| `tools/collect_oidc_identity_evidence.py` | 살아 있는 provider의 토큰이 실제 `AccessTokens.verify`를 통과하는지 측정해 redacted 증거를 남긴다. 토큰·사용자·키는 기록하지 않는다 |

bundle을 만드는 쪽은 `tools/make_oidc_trust_bundle.py`이고, 받아들이는 쪽은
`services/control-plane/src/inv/identity.py`의 `AccessTokens`다. 두 쪽의 수용 조건이
같다는 것은 `tests/core/test_make_oidc_trust_bundle.py`가 붙들고 있고, realm 설정이
완화되면 보고된다는 것은 `tests/core/test_check_idp_realm_config.py`가,
미관측이 PASS로 가지 못한다는 것은 `tests/core/test_collect_oidc_identity_evidence.py`가
붙들고 있다.

## fresh-auth 공급원

`idp-realm.sh`는 release acceptance step-up에 필요한 `auth_time`과 `amr`을 portal
access token에 넣는다. `auth_time`은 Keycloak 서버의 `AUTH_TIME` user-session note에서만
오고, AMR은 browser flow에서 실제 완료된 password/OTP execution의 RFC 8176 reference만
쓴다. 두 execution reference의 max age는 300초다. `tools/check_idp_realm_config.py`가 이
mapper와 reference를 live snapshot에서 exact 비교한다.

이는 write route enable 증거가 아니다. hosts 적용 뒤 실제 token 관측과 portal의
`prompt=login&max_age=300` 재로그인 흐름이 각각 완료될 때까지 release acceptance write
flag는 off로 유지한다. 상세 경계는
`docs/vault/30_Development/S12-BE_fresh_auth_claim_공급원_및_portal_step-up_인계.md`에 있다.

## 노출 경계

관리 명령과 기동에 같은 `S0_LOGIN_HOST`를 내보낸다. 소문자 정식 DNS 이름만 적고 포트는 넣지 않는다.
신규 기동은 `S0_CA`(사내 루트 공개 인증서 한 장), `SV_IDP_CERT_DIR`(server-chain.pem과 server-key.pem),
`SV_IDP_HOSTNAME_URL`(같은 이름의 HTTPS 발급 주소)이 필수다. 호스트에는 OpenSSL 3, curl과 keytool이 필요하다.
기동 스크립트는 서버 인증서의 서명, 이름과 키를 확인한 뒤 공개 CA만 담은 JKS를 만들어
`/run/public.jks`로 읽기 전용 연결하고 컨테이너 안에서 정식 이름을 127.0.0.1로 지정한다.
관리 로그인은 매번 truststore를 먼저 등록하고 `https://정식이름:8443`으로 접속한다.
`public-only`는 공개 인증서 저장소의 무결성 확인용이며 관리자 비밀번호와 별개다.
HTTP는 끈다. CA가 없거나 이름이 다르면 인증서와 설정부터 바로잡는다.

## 비밀 전달

명령줄의 비밀번호는 호스트에서 `ps`를 볼 수 있는 누구나 읽을 수 있고,
`docker run -e NAME=$SECRET`은 거기에 더해 `docker inspect`에 영구히 남긴다.

| 무엇 | 전달 방법 |
|---|---|
| PostgreSQL | `POSTGRES_PASSWORD_FILE` — env에는 경로만 |
| Keycloak DB·bootstrap admin | `0400` mount를 **container 안의 launcher가 source**한 뒤 `kc.sh`를 exec |
| kcadm 로그인 | container 안에서 같은 파일을 읽어 `KC_CLI_PASSWORD`로. 대화형 prompt는 TTY가 없으면 거부된다 |
| 사용자 비밀번호 | `users/{id}/reset-password`에 stdin JSON |

`tests/core/test_idp_scripts_keep_secrets_out_of_argv.py`가 이 경계를 붙들고 있다.

## 클라이언트 신뢰

검증하는 쪽은 사내 root를 신뢰해야 한다. Python 도구와 재발급 스크립트는
`SSL_CERT_FILE`을 chain 파일로 지정하면 되고, 브라우저는 root를 신뢰 저장소에
반입해야 한다. 경로와 명령은 런북 §5-3에 있다.

## 비밀

비밀번호·private key·토큰은 노드의 `0600` 파일에만 둔다. 이 디렉터리의 어떤 파일도
비밀을 담지 않으며, 담게 되는 변경은 받지 않는다.
