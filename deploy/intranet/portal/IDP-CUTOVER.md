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

토큰은 화면에 붙여 쓰고 파일이나 기록에 남기지 않는다. 기록에는 상태 코드, kid, `iss`, `exp - iat`만 적는다.

```sh
PORTAL=<포털 origin>          # 예: https://portal.sv.lan
CA=<사내 CA 파일>
ISSUER=https://idp.sv.lan/realms/saintvision
```

**0) 배포된 파일 확인**

```sh
# 이름이 대상 IdP를 가리키는지 확인한다.
getent hosts idp.sv.lan          # Windows: Resolve-DnsName idp.sv.lan
curl --fail --cacert "$CA" "$ISSUER/.well-known/openid-configuration" \
  | python -c "import json,sys; print(json.load(sys.stdin)['issuer'])"     # = $ISSUER
python tools/render_portal_idp_config.py check --dir <설치한 렌더 폴더> \
  --discovery-file <방금 받은 discovery.json> --live-jwks-file <방금 받은 certs.json>
curl --fail --cacert "$CA" "$PORTAL/auth-config.js" | sha256sum            # = receipt files."auth-config.js"
curl -sI --cacert "$CA" "$PORTAL/login" | grep -i '^content-security-policy'   # connect-src 'self' https://idp.sv.lan
```

**1) 로그인**

1. 새 비공개 창에서 `$PORTAL/login`을 연다. 개발자 도구의 Network와 Console을 켜 둔다.
2. "조직 계정으로 로그인"을 누르고 시험 계정으로 인증한다.
3. 다음을 확인한다.
   - `/studio`로 돌아오고 헤더에 "로그아웃"이 보인다.
   - Network에서 `$ISSUER/protocol/openid-connect/token` 요청이 200이다.
   - `/v1/session` 요청이 200이다.
   - Console에 CSP 위반이 없다.

**2) 토큰의 API 인증**

Network에서 `token` 응답의 `access_token`을 복사한다.

```sh
read -rs TOKEN   # 붙여 넣고 Enter (화면과 기록에 남기지 않음)
curl -s -o /dev/null -w '%{http_code}\n' --cacert "$CA" -H "Authorization: Bearer $TOKEN" "$PORTAL/v1/session"   # 200
curl -s --cacert "$CA" -H "Authorization: Bearer $TOKEN" "$PORTAL/v1/session" \
  | python -c "import json,sys,time; s=json.load(sys.stdin); print(s['subjectId'][:12], 'expiresAt', s['expiresAt'], 'in', s['expiresAt']-int(time.time()), 's')"
python - "$TOKEN" <<'PY'
import base64, json, sys
h, p = (json.loads(base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))) for x in sys.argv[1].split(".")[:2])
print("kid", h.get("kid"), "| iss", p["iss"], "| exp-iat", p["exp"] - p["iat"])
PY
# 기대: kid는 receipt의 jwksKids 중 하나, iss = $ISSUER, exp-iat = 300
curl -s -o /dev/null -w '%{http_code}\n' --cacert "$CA" -H "Authorization: Bearer ${TOKEN%.*}.AAAA" "$PORTAL/v1/session"   # 401 (서명 훼손)
```

**3) 만료 뒤 다시 로그인**

1. 브라우저 탭을 그대로 둔다.
2. 2)에서 본 `expiresAt`이 지나면 화면에 `[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요.`와 "조직 계정으로 로그인"이 보이는지 확인한다.
3. 만료된 토큰이 API에서 거절되는지 확인한다.

   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' --cacert "$CA" -H "Authorization: Bearer $TOKEN" "$PORTAL/v1/session"   # 401
   ```

4. "조직 계정으로 로그인"을 누른다. IdP 세션이 남아 있으면 비밀번호 없이 돌아올 수 있다.
5. `/studio`, 새 `token` 200, 새 `/v1/session` 200을 확인한다.
6. 새 토큰으로 2)를 반복한다. `expiresAt`이 갱신됐는지 본다.

**4) 로그아웃**

1. 헤더의 "로그아웃"을 누른다.
2. 브라우저가 `$ISSUER/protocol/openid-connect/logout?client_id=sv-portal&post_logout_redirect_uri=$PORTAL`로 이동하는지 확인한다.
   - IdP가 로그아웃 확인 화면을 보이면 확인을 누른다.
3. `$PORTAL`의 로그인 화면으로 돌아오는지 확인한다.
4. "조직 계정으로 로그인"을 다시 누르면 IdP가 비밀번호를 다시 묻는지 확인한다. 묻는다면 IdP 세션이 끝난 것이다.
5. 로그아웃 전 토큰의 `/v1/session` 결과는 기록만 한다. API는 서명된 토큰을 `exp`까지 받을 수 있다.

**5) 합격 기록**

다음을 전환 기록에 남긴다.

- 프로필
- receipt 경로와 `files` 해시
- 각 단계의 상태 코드
- kid, `iss`, `exp - iat`
- 만료 화면이 나온 시각
- 재로그인과 로그아웃 결과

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
