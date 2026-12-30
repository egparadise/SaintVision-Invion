# 포털 로그인 서버 전환과 되돌림

로그인 서버(Keycloak)를 다른 장비로 옮길 때 포털 쪽에서 바꾸는 것, 되돌리는 방법, 시험 계정으로 합격을 판정하는 절차를 적는다. 이 문서는 준비물이다. 배포와 운영 설정 변경은 승인된 전환 창에서 따로 한다.

이 문서에는 공개 저장소에 둘 수 있는 값만 적는다. 실제 장비, 주소, 터널, 컨테이너, 마운트 정보는 저장소 밖의 운영 인계 문서에 둔다. 아래의 `<…>`는 그 문서에서 채운다.

## 1. 설정이 정해지는 곳

| 항목 | 위치 | 시점 |
|---|---|---|
| issuer, clientId, scope, redirectUri, 공개 서명 키(jwks) | `/auth-config.js` (`window.__SAINTVISION_CONFIG__`) | 배포 시점. 번들이 실행 중에 읽는다. |
| 인가·토큰·로그아웃·JWKS 주소 | issuer에서 파생: `{issuer}/protocol/openid-connect/{auth,token,logout,certs}` | 배포 시점 |
| CSP `connect-src` | nginx `security-headers.conf`의 `add_header Content-Security-Policy` | 배포 시점 |
| API가 믿는 issuer와 공개 키 | 제어 평면 `identity.issuer`와 trust bundle(`deploy/intranet/reissue-oidc-trust-bundle.sh`) | 배포 시점, 매일 재발급 |

빌드 산출물(`dist`)은 바꾸지 않는다.

### 브라우저 주소와 issuer는 같은 값이다

제품 코드(`apps/web/src/features/auth/session.ts`)의 근거:

- 모든 IdP 주소를 issuer에서 만든다.
- `idpAuthorizeUrl`, `idpTokenUrl`, `idpLogoutUrl` 재지정은 받는다. 하지만 issuer와 origin이 같고 issuer 경로 아래여야 한다. 다르면 설정을 거부한다.
- ID 토큰의 `iss`가 설정 issuer와 바이트 단위로 같아야 로그인을 통과시킨다. 처리 위치는 `completeLogin`과 step-up 완료 두 곳이다.
- issuer 없이 주소만 주는 형식도 있다. 하지만 이 형식은 `iss` 비교를 건너뛴다. issuer 검증을 끄는 것이므로 쓰지 않는다.

따라서 브라우저가 접속하는 주소와 IdP가 서명하는 issuer를 따로 둘 수 없다.

- IdP가 `https://idp.sv.lan/realms/saintvision`을 issuer로 내주면, 브라우저도 그 이름으로 접속해야 한다.
- 다른 주소(예: 터널의 루프백 포트)로 접속하는 설정은 로그인할 수 없다.
- 렌더러는 이런 설정을 만들지 않고 거부한다.

### CSP가 적용되는 요청

브라우저에서 `connect-src`의 적용을 받는 요청은 다음 둘이다.

- 토큰 요청(fetch POST)
- JWKS 조회. `auth-config.js`에 인라인 키가 없을 때만 일어난다.

다음 둘은 페이지 이동이라 `connect-src`와 무관하다.

- 로그인 이동(인가 주소)
- 로그아웃(`window.location.assign`)

### 갱신과 만료

포털 번들에는 refresh token 갱신 경로가 없다. `/v1/session`의 `expiresAt`에 만료 타이머를 건다. 만료되면 다음 순서로 동작한다.

1. 토큰을 지운다.
2. `[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요.`와 "조직 계정으로 로그인" 버튼을 보인다.
3. 다시 로그인할 때 IdP 세션이 남아 있으면 비밀번호를 묻지 않을 수 있다.

## 2. 렌더링과 배포 전 검사

`tools/render_portal_idp_config.py`가 두 파일을 만든다. 입력은 대상 IdP가 직접 내준 discovery 문서와 JWKS다. 렌더링 직전에 받아 둔다.

```sh
ISSUER=https://idp.sv.lan/realms/saintvision
CA=<사내 CA 파일>
# 대상 IdP를 지정한다. 이름 해석이 이미 대상을 가리키면 --resolve를 뺀다.
RESOLVE="--resolve idp.sv.lan:443:<대상 IdP 주소>"

curl --fail --cacert "$CA" $RESOLVE "$ISSUER/.well-known/openid-configuration" -o discovery.json
curl --fail --cacert "$CA" $RESOLVE "$ISSUER/protocol/openid-connect/certs" -o certs.json

python tools/render_portal_idp_config.py render --profile cutover \
    --discovery-file discovery.json --live-jwks-file certs.json \
    --site-file <저장소 밖 site.json> --out-dir render-cutover
python tools/render_portal_idp_config.py check --dir render-cutover \
    --discovery-file discovery.json --live-jwks-file certs.json
```

`site.json`에는 `issuer`와 `redirectUri`만 둘 수 있다. 예: `{"redirectUri": "<포털 origin>/callback"}`. 빼면 저장소 `auth-config.js`의 값을 쓴다.

`render`는 다음 경우를 거부한다(종료 코드 2).

- discovery의 `issuer`가 프로필 issuer와 다르다.
- discovery가 내주는 인가·토큰·로그아웃·JWKS 주소가 포털이 issuer에서 파생하는 주소와 다르다.
- PKCE `S256`이 없다. 또는 RS256과 ES256 서명을 둘 다 지원하지 않는다.
- `--jwks-file`로 준 키가 IdP의 현재 서명 키와 다르다. kid, 키 종류, 공개 키 값을 모두 비교한다.
- 공개 JWK에 개인 키 항목이 있다.
- 템플릿 CSP가 `'self'` 하나에 origin 하나인 모양이 아니다. 지시자 이름은 대소문자를 구분하지 않으며, 같은 지시자가 두 번 나오면 거부한다.

렌더러가 넣는 값은 다음과 같다.

- `auth-config.js`: IdP의 현재 서명 키만 넣는다. 암호화 키는 넣지 않는다.
- CSP: 템플릿에서 `connect-src`의 origin만 issuer origin으로 바꾼다. issuer가 기본값이면 `security-headers.conf`는 템플릿과 바이트가 같다.
- receipt: 두 파일의 sha256, 입력 파일의 sha256, kid 목록을 남긴다.

`check`는 설치 직전의 폴더를 검사한다. 다음 경우를 거부한다.

- 다른 렌더의 파일이 섞였다. receipt 해시나 issuer와 CSP의 대응이 맞지 않는 경우다.
- 렌더 뒤에 파일이 수정됐다.
- 새로 받은 discovery와 JWKS를 주었을 때 issuer가 바뀌었거나 키가 회전됐다.

## 3. 되돌림 프로필

되돌림도 로그인되는 설정이어야 한다. 이전 배포 파일을 바이트 그대로 되살리는 것은 장애 재현과 상태 복원용 증거일 뿐이다. 이전 IdP가 같은 issuer를 내주고 키가 바뀌었다면 그 파일로는 로그인할 수 없다.

1. 이전 IdP의 discovery와 JWKS를 2절처럼 `--resolve`로 받는다.
2. `--profile rollback`으로 렌더링하고 `check`한다.
   - 같은 issuer를 내주는 IdP라면 CSP와 issuer는 전환본과 같고 키만 다르다.
   - 이전 IdP가 다른 issuer를 내주면 `--issuer`로 그 값을 준다.
   - 렌더러는 discovery와 다른 issuer를 거부한다.
3. 이름 해석을 이전 IdP로 돌린다. 포털 설정이 아니라 DNS나 hosts의 일이다.
   - 브라우저와 제어 평면 모두 `idp.sv.lan`이 이전 IdP로 가야 한다.
   - 이전 IdP의 TLS 인증서는 `idp.sv.lan`에 대해 유효해야 하고, 브라우저가 그 CA를 신뢰해야 한다.
4. 제어 평면 trust bundle을 이전 IdP에서 다시 발급한다(`SV_OIDC_ISSUER`는 같은 값).
5. 이전 IdP의 `sv-portal` client가 5절의 값을 갖는지 확인한다.
6. 6절의 시험 계정 절차로 합격을 판정한다.

전환 창을 열기 전에 되돌림본으로 6절을 한 번 통과해 둔다. 그때 렌더 폴더와 receipt를 보관한다. 이것이 준비되지 않으면 전환하지 않는다.

issuer 비교, 서명 검증, TLS 검증을 약화해 성공으로 처리하지 않는다.

## 4. 적용 순서 (전환 창에서, 승인 후)

1. 현재 포털 폴더와 컨테이너는 건드리지 않고 보존한다.
2. 새 폴더에 같은 `nginx.conf`와 `dist`를 복사한다.
   - 렌더한 `auth-config.js`는 `dist/auth-config.js`에 둔다.
   - `security-headers.conf`는 nginx가 include하는 위치에 같은 이름으로 둔다.
3. 설치한 두 파일의 sha256이 receipt와 같은지 확인한다.
4. 새 컨테이너에서 `nginx -t`를 확인한다.
5. 다음 준비가 끝난 뒤 포털을 새 폴더로 바꾼다.
   - 대상 IdP의 이름 해석, 인증서, 신뢰
   - client 설정(5절)
   - 제어 평면 trust bundle
6. 6절 절차로 합격을 판정한다.
7. 실패하면 보존한 컨테이너로 돌아가지 않는다(로그인되지 않을 수 있다). 3절의 되돌림본으로 바꾼다.

## 5. 로그인 서버의 client 설정

realm `saintvision`, client `sv-portal`:

| 항목 | 값 |
|---|---|
| 접근 유형 | public client. Standard flow 켬, Implicit 끔, Direct access grants 끔 |
| PKCE | `S256` 필수 |
| Valid redirect URIs | `<포털 origin>/callback`. 정확히 이 값이며 와일드카드는 금지 |
| Valid post logout redirect URIs | `<포털 origin>`. 앱이 `window.location.origin`을 보내므로 끝에 `/`가 없다 |
| Web origins | `<포털 origin>`. 토큰 요청의 CORS 허용이다. 없으면 CSP를 통과해도 브라우저가 응답을 버린다 |
| Client scope | `inv.api`를 할당한다. 앱이 `openid inv.api`를 요청한다 |
| Access token 수명 | realm 정책에 따른다(현재 기록값 5분). 앱은 `exp - iat`가 3600초 이하이기를 요구한다 |
| Hostname | IdP가 내주는 issuer가 정확히 `https://idp.sv.lan/realms/saintvision`이어야 한다 |

## 6. 시험 계정 합격 절차

전환본과 되돌림본에 같은 절차를 쓴다. 승인된 시험 계정만 쓰고, 계정은 이 절차에서 만들지 않는다.

인가 코드와 토큰은 브라우저와 검사 도구 한 프로세스의 메모리 안에만 둔다. 다음 경로로 내보내지 않는다.

- 클립보드, 셸 변수, 명령 인수, 환경 변수
- 파일, HAR, trace, 로그, 화면 캡처
- 개발자 도구에서 토큰 복사

기록에는 HTTP 상태, issuer와 kid 일치 여부, 수명, 만료와 재로그인과 로그아웃 결과만 남긴다.

```sh
PORTAL=<포털 origin>          # 예: https://portal.sv.lan
CA=<사내 CA 파일>
ISSUER=https://idp.sv.lan/realms/saintvision
```

**0) 배포된 파일 확인 (토큰 없음)**

```sh
# 이름이 대상 IdP를 가리키는지 확인한다.
getent hosts idp.sv.lan          # Windows: Resolve-DnsName idp.sv.lan
curl --fail --cacert "$CA" "$ISSUER/.well-known/openid-configuration" -o discovery.json
curl --fail --cacert "$CA" "$ISSUER/protocol/openid-connect/certs" -o certs.json
python tools/render_portal_idp_config.py check --dir <설치한 렌더 폴더> \
  --discovery-file discovery.json --live-jwks-file certs.json
curl --fail --cacert "$CA" "$PORTAL/auth-config.js" | sha256sum            # = receipt files."auth-config.js"
curl -sI --cacert "$CA" "$PORTAL/login" | grep -i '^content-security-policy'   # connect-src 'self' https://idp.sv.lan
```

**1) 검사 도구 실행**

```sh
python tools/verify_portal_login_acceptance.py --portal "$PORTAL" \
  --receipt <설치한 렌더 폴더>/portal-idp-config.receipt.json \
  --ca-file "$CA" --output acceptance-<cutover|rollback>.json
```

- 도구가 새 Chromium 창을 연다. 임시 프로필이며 HAR, trace, 영상을 켜지 않는다.
- 운영자는 이 창의 IdP 화면에만 시험 계정의 비밀번호를 입력한다. 도구 인수나 터미널에는 넣지 않는다.
- 부모 프로세스에 디버그·키로그 변수가 있으면 도구가 실행을 거부한다(종료 코드 2). `DEBUG`·`NODE_DEBUG`·`NODE_DEBUG_NATIVE`는 공백이 아닌 값이 있으면, `DEBUG_FILE`·`SSLKEYLOGFILE`·`NODE_OPTIONS`는 비어 있지 않으면, `PWDEBUG`·`DEBUGP`·`PWDEBUGIMPL`은 있기만 해도 거부하며 `PW_*`/`PLAYWRIGHT_*` 디버그·로그·트레이스 변수도 거부한다. 또한 브라우저 드라이버와 Chromium 하위 프로세스에는 실행에 꼭 필요한 최소 환경 변수 허용 목록만 골라 넘긴다.
- 창을 닫지 말고, 개발자 도구를 열어 토큰을 보거나 복사하지 않는다.

도구의 순서는 비개발자용 PC5 확인표 1~3번과 같다. API 호출은 도구 프로세스 안에서 한다.

1. 로그인 (확인표 1번의 1~4)
   - 토큰 응답 200, 로그인 화면(헤더의 "로그아웃")
   - access token의 `iss`가 receipt issuer와 같은지, `kid`가 receipt `jwksKids`에 있는지
   - 수명(`exp - iat`, realm 기록값 300초)
   - 그 토큰으로 `GET /v1/session` 200
   - 서명을 바꾼 토큰으로 401
2. 로그아웃과 뒤로 가기 (확인표 1번의 5~6)
   - 도구가 "로그아웃"을 누른다.
   - end-session 요청에 receipt의 `clientId`와 `post_logout_redirect_uri=$PORTAL`이 있는지, 그리고 IdP의 응답 상태를 기록한다. 400 이상이면 실패다.
   - IdP가 확인 화면을 보이면 운영자가 확인을 누른다. `--logout-timeout`(기본 300초) 안에 돌아와야 한다.
   - 포털로 돌아왔는지는 새로 읽힌 포털 문서로 판단한다. 도구는 누르기 전 문서에 표시를 남기고, 그 표시가 없는 문서가 포털 origin(scheme, 호스트, 포트를 정확히 비교하며 사용자 정보와 포트 0은 거부)에서 다 읽힌 뒤 로그인 버튼이 보여야 통과로 본다. 제품은 로그아웃을 누르는 순간 로그인 화면을 먼저 그리므로, 버튼만 보고 판단하면 IdP 응답 전에 통과할 수 있기 때문이다.
   - 뒤로 가기는 로그아웃 전에 열려 있던 포털 화면에 닿을 때까지 누른다(최대 5번). IdP 확인 화면은 두 포털 화면 사이에 남는 화면이므로 지나간다. 그 포털 화면에 로그인 버튼이 있고 "로그아웃" 버튼이 없어야 통과다. 세션이 살아나거나, IdP 화면에서 더 뒤로 가지 못하거나, 다른 출처로 가거나, 예외가 나면 실패한다.
   - 로그아웃 전 토큰의 `/v1/session` 결과는 기록만 한다. API는 서명된 토큰을 `exp`까지 받을 수 있다.
3. 다시 로그인 (확인표 2번의 1)
   - 도구가 "조직 계정으로 로그인"을 누른다. IdP가 자기 화면을 보였는지(`steps.relogin.idpShowedPage`)를 기록한다. 모의 IdP와의 호환 때문에 자동 `PASS` 조건에는 넣지 않으므로, 실제 IdP에서는 로그아웃 뒤 비밀번호를 다시 물었는지 운영자가 `steps.relogin.idpShowedPage`와 화면으로 직접 확인한다.
   - 새 토큰의 `iss`와 `kid`, `/v1/session` 200을 확인한다.
   - 추가 인증(Step-Up, 확인표 2번의 2~6)은 도구가 하지 않는다. 도구 실행이 끝난 뒤 운영자가 확인표대로 직접 확인한다.
4. 만료 (확인표 3번): 3단계 세션의 `expiresAt`까지 기다린다(약 5분).
   - `[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요.` 화면이 뜨고 "로그아웃"이 사라진다.
   - 만료된 토큰으로 `/v1/session` 401
5. 만료 화면에서 다시 로그인
   - 새 토큰의 `iss`와 `kid`, `/v1/session` 200, `expiresAt` 갱신을 확인한다.

한 단계가 실패하면(`login`의 `iss`/`kid`/서명 변조 실패, `logout`/뒤로 가기 실패, `relogin` 실패, `expiry`의 화면·401 실패 포함) 그 뒤 단계는 하지 않고 실패로 끝난다.

출력과 결과 파일에는 도구가 직접 만든 값만 남는다.

- HTTP 상태 코드, 참·거짓 비교 결과, 수명과 시간
- 정해 둔 단계 이름과 오류 이름(`timeout`, `tls-error`, `network-error`, `io-error`, `invalid-data`, `invalid-arguments`, `import-error`, `browser-error`, `interrupted`, `internal-error`, `output-not-allowlisted`)

밖에서 온 글은 어떤 경우에도 출력하지 않는다. 예외 문구, 주소, 응답 본문, 화면 글자, 잘못된 명령 인수, 모듈 import 오류, Python 경고와 로그, Playwright 드라이버의 표준 오류가 여기에 해당한다. 그래서 잘리거나 인코딩된 토큰과 인가 코드도 출력되지 않는다. 기록하기 전에 결과의 **키와 값 모두**를 허용 목록으로 검사하고, 다른 키나 글이 섞여 있으면 결과 전체를 `output-not-allowlisted` 오류로 바꾼다. 처리되지 않은 예외도 오류 이름만 출력한다.

종료 코드는 다음과 같다.

- 0: 모든 확인 통과
- 1: 실패(오류 포함)
- 2: 실행 거부(디버그 변수, 잘못된 인수, 사용자 정보 포함·포트 0·https origin이 아닌 `--portal`)

**2) 합격 기록**

다음을 전환 기록에 남긴다.

- 프로필
- receipt 경로와 `files` 해시
- 결과 파일 `acceptance-*.json`과 그 sha256

## 7. 모의 로그인 서버 검사

```sh
python tools/verify_portal_idp_csp_browser.py --profile cutover  --dist apps/web/dist --output <receipt.json> --token-ttl 30
python tools/verify_portal_idp_csp_browser.py --profile rollback --dist apps/web/dist --output <receipt.json> --token-ttl 30
```

- 모의 IdP는 issuer `https://idp.sv.lan/realms/saintvision`으로 답한다.
  - 그 discovery와 JWKS(암호화 키 포함)를 렌더러의 `render`와 `check`에 그대로 통과시킨다.
  - 두 프로필은 서로 다른 모의 서명 키를 쓴다. 같은 issuer를 내주는 두 IdP 인스턴스를 흉내 낸 것이다.
- 실제 로그인 화면에서 다음을 확인한다.
  - 로그인 이동, 코드 교환(인라인 키 서명 검사 포함), `/v1/session`
  - 페이지에서 보낸 refresh_token 요청과 JWKS 조회. 제품 경로가 아니라 CSP와 CORS 확인이다.
  - 다른 origin 5개(다른 포트, http, 다른 호스트, 접미사를 붙인 이름, 루프백)의 CSP 차단
  - 만료 화면과 재로그인
  - 로그아웃
- 음성 대조:
  - `--token-iss`로 다른 iss를 주면 로그인이 실패해야 한다.
  - `--unchecked-stale-key`는 렌더러를 우회해 IdP가 쓰지 않는 키를 넣는다. 로그인이 실패해야 하며, 같은 키를 렌더러에 주면 거부되는지도 기록한다.
- 실제 로그인 서버에는 접속하지 않는다.
  - `idp.sv.lan`은 `--host-resolver-rules`로 로컬 HTTPS 모의 서버에 연결하고 인증서를 SPKI로 고정한다.
  - 그 밖의 이름은 해석되지 않는다.
- 이 결과는 모의 계약 증거일 뿐이다. 실제 Keycloak, DNS, CA 신뢰, API 토큰 검증, 사용자 저장소는 6절로 확인한다.

### 로그아웃 뒤 뒤로 가기 시험

```sh
python tools/verify_portal_logout_back_browser.py --output <report.json>
```

- 루프백의 합성 포털과 IdP를 실제 Chromium으로 열고, 6절 도구와 같은 뒤로 가기 확인 함수를 부른다. 빌드한 포털은 필요 없다.
- 통과해야 하는 경우: 확인 버튼을 누르고 돌아온 경우, 확인 화면 없이 돌아온 경우
- 실패해야 하는 경우: 세션이 살아난 경우, 확인 화면에 멈춘 경우, 뒤로 가기에서 예외가 난 경우, IdP 화면이 포털 로그인 화면으로 다시 보내지만 그 뒤의 원래 포털 화면에는 세션이 살아 있는 경우

### 검사 도구의 비밀 유출 시험

```sh
python tools/verify_portal_acceptance_secrecy.py --dist apps/web/dist --output <report.json>
```

- 위 모의 사이트를 띄우고 `verify_portal_login_acceptance.py`를 별도 프로세스로 여섯 번 실행한다.
  - `success`: 전체 흐름이 통과해야 한다.
  - `failure`: `/v1/session`이 모든 토큰을 거절한다. 실패로 끝나야 한다.
  - `timeout`: 토큰 응답이 멈춘다. 오류가 `{"name": "timeout", "stage": "login"}`이어야 한다.
  - `secret-exception`: 도구를 감싼 실행기에서 API 호출이 5초 기다린 뒤 예외를 던진다(열린 브라우저 프로필도 검사되도록). 예외 문구에는 실제 발급된 access token, 잘린 토큰, payload 구간, 주소 인코딩한 값이 들어 있다. 오류는 `internal-error`라는 이름만 나와야 한다.
  - `logout-error`: IdP가 end-session에 400으로 답한다. 로그아웃 확인이 실패해야 한다.
  - `logout-stalled`: IdP가 돌아오지 않는 로그아웃 확인 화면을 보인다. 로그아웃 확인이 실패해야 한다.
- 모의 IdP가 발급한 모든 인가 코드와 토큰(합성 값)을 찾는다.
  - 값의 연속된 16글자가 어디든 나오면 찾은 것으로 본다. 그래서 잘린 토큰, JWT의 한 구간, 서명을 바꾼 토큰도 찾는다.
  - 원래 모양, 표준 base64 모양, 퍼센트 인코딩 모양(대문자·소문자 16진 이스케이프 모두)을 찾는다.
  - 파일과 출력은 ASCII/UTF-8과 UTF-16(두 바이트 순서)으로 찾는다.
- 찾는 곳:
  - 실행 중: 모든 프로세스의 명령 인수(약 2~3초마다). 그리고 0.5초마다 도구 전용 임시 폴더(`TEMP`/`TMP`를 이 폴더로 바꿔 브라우저 프로필과 Playwright 파일이 여기에 생긴다)와 출력 폴더의 파일. 폴더는 수정 시각과 상관없이 항상 내려가며, 파일만 수정 시각으로 거른다.
  - 각 실행 뒤: 도구의 표준 출력과 오류, 결과 파일, 셸 기록 파일, 클립보드(Windows)
  - 모든 실행 뒤: 시스템 임시 폴더 전체에서 첫 실행 이후 수정된 파일
- 읽기 불가 파일 판정:
  - 이 도구·Playwright·출력 폴더가 만든 파일이나 디렉터리를 하나라도 끝내 읽지 못하거나 크기 한도(`32 MiB`)를 넘어 건너뛰면 `allToolFilesReadable: false`, 전체 결과 **`FAIL`(종료 코드 1)** 로 끝낸다.
  - 다른 프로그램이 잠가 둔 시스템 임시 파일·디렉터리를 읽지 못한 경우에는 그 개수를 `unreadableSummary`와 `systemTempAfterAllCases` 및 표준출력 요약에 그대로 드러내고, 시스템 임시 범위와 전체 상태를 **`UNVERIFIED`(미확인, 종료 코드 2)** 로 표시한다. 읽지 못한 파일이 남아 있을 때는 무조건 `PASS`로 적지 않는다.
- 양성 대조가 있다. 검사기가 다음을 찾지 못하면 검사가 눈먼 것으로 보고 실패한다.
  - 실행 전부터 있던 폴더 아래에 둔 합성 토큰의 가운데 40글자(UTF-16LE). 폴더 수정 시각은 과거로 되돌린다.
  - 짧게 도는 프로세스 인수에 넣은 앞 24글자
  - 시스템 임시 폴더 검사용 파일 하나
- 다른 프로세스의 환경 변수는 추가 모듈 없이는 읽을 수 없다. 그래서 도구가 자기 인수와 환경 변수를 스스로 검사해 결과에 남기고, 하위 프로세스에는 허용 목록 환경 변수만 넘긴다.
- 한계: 한 번의 표본 간격(약 2~3초)보다 짧게 사는 프로세스, 16글자보다 짧은 조각, 다른 인코딩(16진수, 토큰을 다시 base64로 감싼 값)은 찾지 못한다.
- 브라우저를 여섯 번 띄운다. 여유 메모리가 1536MB 이상일 때 한 번에 하나만 실행하고, 부족하면 단위 시험(`tests/test_verify_portal_login_acceptance.py`, `tests/test_verify_portal_acceptance_secrecy.py`)까지만 하고 미실행으로 기록한다.
