import { generateCodeVerifier, generateCodeChallenge, generateState, generateNonce } from './pkce';
import { clearAuthToken, setAuthToken } from '@/shared/api/client';
import { forgetAllStartIds } from '@/shared/api/startRequestIds';
import type { FreshAuthenticationStepUpRequest } from '@/contracts/fresh-authentication-step-up-request';

export interface SessionUser {
  id: string;
  name: string;
  role: string;
  tenantId: string;
}

export interface OidcConfig {
  issuer?: string;
  clientId: string;
  scope?: string;
  idpAuthorizeUrl?: string;
  idpTokenUrl?: string;
  idpLogoutUrl?: string;
  idpJwksUrl?: string;
  jwks?: { keys: Array<JsonWebKey & { kid?: string; alg?: string }> };
  redirectUri?: string;
}

export interface ResolvedOidcConfig {
  issuer?: string;
  clientId: string;
  scope: string;
  idpAuthorizeUrl: string;
  idpTokenUrl: string;
  idpLogoutUrl?: string;
  idpJwksUrl?: string;
  jwks?: { keys: Array<JsonWebKey & { kid?: string; alg?: string }> };
  redirectUri: string;
}

export interface Transaction {
  state: string;
  nonce?: string;
  verifier: string;
  createdAt: number;
  redirectUri: string;
  config: ResolvedOidcConfig;
  isStepUp?: boolean;
  returnUrl?: string;
}

export interface JwtClaims {
  iss?: string;
  sub?: string;
  aud?: string | string[];
  exp?: number;
  iat?: number;
  nbf?: number;
  jti?: string;
  client_id?: string;
  scope?: string;
  [key: string]: unknown;
}

export const STORAGE_KEY = 'saintvision.oauth.transaction';

export type ExpirationCallback = (reason: string) => void;
let expiresAt = 0;
export function expireIfDue() {
  if (!expiresAt || Date.now() / 1000 < expiresAt) return false;
  clearSessionExpiration();
  triggerTokenExpired('[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요.');
  return true;
}
let warningTimer: ReturnType<typeof setTimeout> | null = null;
let expirationTimer: ReturnType<typeof setTimeout> | null = null;
const expirationListeners = new Set<ExpirationCallback>();

export function onTokenExpired(callback: ExpirationCallback): () => void {
  expirationListeners.add(callback);
  return () => {
    expirationListeners.delete(callback);
  };
}

export function registerSessionExpiration(expiresAtUnixSeconds: number): void {
  if (expirationTimer) {
    clearTimeout(expirationTimer);
    expirationTimer = null;
  }
  if (warningTimer) clearTimeout(warningTimer);
  const now = Math.floor(Date.now() / 1000);
  expiresAt = expiresAtUnixSeconds;
  const remaining = expiresAtUnixSeconds - now;
  if (remaining <= 0) {
    triggerTokenExpired('[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요.');
    return;
  }
  const delayMs = remaining * 1000;
  warningTimer = setTimeout(() => {
    window.dispatchEvent?.(new Event('session-expiring'));
  }, Math.max(0, delayMs - 60_000));
  expirationTimer = setTimeout(() => {
    expirationTimer = null;
    triggerTokenExpired('[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요.');
  }, delayMs);
}

export function clearSessionExpiration(): void {
  expiresAt = 0;
  if (warningTimer) clearTimeout(warningTimer);
  warningTimer = null;
  if (expirationTimer) {
    clearTimeout(expirationTimer);
    expirationTimer = null;
  }
}

function triggerTokenExpired(reason: string): void {
  expiresAt = 0;
  clearAuthToken();
  expirationListeners.forEach((cb) => {
    try {
      cb(reason);
    } catch {
      // ignore listener errors during expiration callback
    }
  });
}

export const CLOCK_SKEW_SEC = 120;

function isSubpathOf(targetPath: string, basePath: string): boolean {
  const normBase = basePath === '/' ? '/' : basePath.replace(/\/+$/, '') + '/';
  const normTarget = targetPath.replace(/\/+$/, '') + '/';
  return normBase === '/' || normTarget.startsWith(normBase);
}

function endpoint(value: unknown, fieldName = '인증 서버 URL'): string {
  if (typeof value !== 'string' || !value.trim()) {
    throw new Error(`${fieldName} 설정이 필요합니다.`);
  }
  const url = new URL(value.trim());
  const local = ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname);
  if ((url.protocol !== 'https:' && !(local && url.protocol === 'http:')) || url.username || url.password || url.hash) {
    throw new Error(`${fieldName}이(가) 안전한 주소가 아닙니다.`);
  }
  return url.href;
}

function cleanIssuerUrl(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) {
    throw new Error('인증 서버 issuer 설정이 필요합니다.');
  }
  const url = new URL(value.trim());
  const local = ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname);
  if ((url.protocol !== 'https:' && !(local && url.protocol === 'http:')) || url.username || url.password || url.hash) {
    throw new Error('인증 서버 issuer URL이 안전한 주소가 아닙니다.');
  }
  const pathname = url.pathname.replace(/\/+$/, '');
  return `${url.origin}${pathname}`;
}

export function authConfig(): ResolvedOidcConfig {
  const raw = (window as unknown as { __SAINTVISION_CONFIG__?: Partial<OidcConfig> }).__SAINTVISION_CONFIG__;
  if (!raw || typeof raw !== 'object') {
    throw new Error('인증 서버와 클라이언트 설정이 필요합니다.');
  }

  if (typeof raw.clientId !== 'string' || !raw.clientId.trim()) {
    throw new Error('클라이언트 ID(clientId) 설정이 필요합니다.');
  }
  const clientId = raw.clientId.trim();

  let issuer: string | undefined;
  if (typeof raw.issuer === 'string' && raw.issuer.trim()) {
    issuer = cleanIssuerUrl(raw.issuer);
  }

  let idpAuthorizeUrl: string;
  let idpTokenUrl: string;
  let idpLogoutUrl: string | undefined;

  if (issuer) {
    const issuerUrl = new URL(issuer);
    idpAuthorizeUrl = raw.idpAuthorizeUrl ? endpoint(raw.idpAuthorizeUrl, '인가 엔드포인트 URL') : `${issuer}/protocol/openid-connect/auth`;
    idpTokenUrl = raw.idpTokenUrl ? endpoint(raw.idpTokenUrl, '토큰 엔드포인트 URL') : `${issuer}/protocol/openid-connect/token`;
    idpLogoutUrl = raw.idpLogoutUrl ? endpoint(raw.idpLogoutUrl, '로그아웃 엔드포인트 URL') : `${issuer}/protocol/openid-connect/logout`;

    const authUrl = new URL(idpAuthorizeUrl);
    const tokenUrl = new URL(idpTokenUrl);
    if (authUrl.origin !== issuerUrl.origin || !isSubpathOf(authUrl.pathname, issuerUrl.pathname)) {
      throw new Error('인가 엔드포인트의 origin 또는 경로가 issuer와 일치하지 않습니다.');
    }
    if (tokenUrl.origin !== issuerUrl.origin || !isSubpathOf(tokenUrl.pathname, issuerUrl.pathname)) {
      throw new Error('토큰 엔드포인트의 origin 또는 경로가 issuer와 일치하지 않습니다.');
    }
    if (idpLogoutUrl) {
      const logoutUrl = new URL(idpLogoutUrl);
      if (logoutUrl.origin !== issuerUrl.origin || !isSubpathOf(logoutUrl.pathname, issuerUrl.pathname)) {
        throw new Error('로그아웃 엔드포인트의 origin 또는 경로가 issuer와 일치하지 않습니다.');
      }
    }
  } else if (raw.idpAuthorizeUrl && raw.idpTokenUrl) {
    idpAuthorizeUrl = endpoint(raw.idpAuthorizeUrl, '인가 엔드포인트 URL');
    idpTokenUrl = endpoint(raw.idpTokenUrl, '토큰 엔드포인트 URL');
    idpLogoutUrl = raw.idpLogoutUrl ? endpoint(raw.idpLogoutUrl, '로그아웃 엔드포인트 URL') : undefined;

    const authUrl = new URL(idpAuthorizeUrl);
    const tokenUrl = new URL(idpTokenUrl);
    if (tokenUrl.origin !== authUrl.origin) {
      throw new Error('인가 엔드포인트와 토큰 엔드포인트의 origin이 서로 일치하지 않습니다.');
    }
    if (idpLogoutUrl) {
      const logoutUrl = new URL(idpLogoutUrl);
      if (logoutUrl.origin !== authUrl.origin) {
        throw new Error('로그아웃 엔드포인트의 origin이 인가 엔드포인트와 일치하지 않습니다.');
      }
    }
  } else {
    throw new Error('인증 서버 설정(issuer 또는 idpAuthorizeUrl과 idpTokenUrl)이 필요합니다.');
  }

  const scope = (typeof raw.scope === 'string' && raw.scope.trim())
    ? raw.scope.trim()
    : 'openid inv.api';

  const origin = window.location.origin;
  if (raw.redirectUri !== undefined && (typeof raw.redirectUri !== 'string' || !raw.redirectUri.trim())) {
    throw new Error('redirect_uri 설정 형식이 올바르지 않습니다.');
  }
  const resolvedRedirect = raw.redirectUri ? new URL(raw.redirectUri.trim(), origin) : new URL('/callback', origin);
  if (resolvedRedirect.origin !== origin) {
    throw new Error('redirect_uri의 origin이 현재 웹 애플리케이션과 일치하지 않습니다.');
  }
  if (resolvedRedirect.pathname !== '/callback') {
    throw new Error('redirect_uri의 경로는 /callback 이어야 합니다.');
  }
  if (resolvedRedirect.hash) {
    throw new Error('redirect_uri에 fragment(해시)를 포함할 수 없습니다 (RFC 6749 §3.1.2).');
  }
  const redirectUri = resolvedRedirect.href;

  let idpJwksUrl: string | undefined;
  if (typeof raw.idpJwksUrl === 'string' && raw.idpJwksUrl.trim()) {
    idpJwksUrl = endpoint(raw.idpJwksUrl, 'JWKS 엔드포인트 URL');
  } else if (issuer) {
    idpJwksUrl = `${issuer}/protocol/openid-connect/certs`;
  }
  const jwks = (raw.jwks && typeof raw.jwks === 'object' && Array.isArray((raw.jwks as { keys?: unknown }).keys))
    ? (raw.jwks as { keys: Array<JsonWebKey & { kid?: string; alg?: string }> })
    : undefined;

  return {
    issuer,
    clientId,
    scope,
    idpAuthorizeUrl,
    idpTokenUrl,
    idpLogoutUrl,
    idpJwksUrl,
    jwks,
    redirectUri,
  };
}

export interface JwtHeader {
  alg: string;
  kid?: string;
  typ?: string;
  [key: string]: unknown;
}

export function parseJwtHeader(token: string): JwtHeader | null {
  if (typeof token !== 'string') return null;
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  try {
    const segment = parts[0];
    if (!/^[A-Za-z0-9_-]+$/.test(segment)) return null;
    const base64 = segment.replace(/-/g, '+').replace(/_/g, '/');
    const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=');
    const json = atob(padded);
    return JSON.parse(json);
  } catch {
    return null;
  }
}

export function base64UrlToUint8Array(base64Url: string): Uint8Array {
  const base64 = base64Url.replace(/-/g, '+').replace(/_/g, '/');
  const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=');
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

/**
 * Verifies ID token signature against issuer JWKS using Web Crypto API.
 * Rejects unsupported algorithms (e.g. none, symmetric MACs).
 */
export async function verifyIdTokenSignature(
  idToken: string,
  config: ResolvedOidcConfig,
): Promise<void> {
  const parts = idToken.split('.');
  if (parts.length !== 3) {
    throw new Error('ID 토큰(JWT) 형식이 올바르지 않습니다.');
  }

  const header = parseJwtHeader(idToken);
  if (!header || typeof header.alg !== 'string') {
    throw new Error('ID 토큰 헤더를 파싱할 수 없거나 alg가 누락되었습니다.');
  }

  // Allowed signature algorithms: RS256, ES256 (reject alg relaxation)
  const allowedAlgs = ['RS256', 'ES256'];
  if (!allowedAlgs.includes(header.alg)) {
    throw new Error(`지원되지 않거나 허용되지 않은 서명 알고리즘입니다: ${header.alg}`);
  }

  // Retrieve keys from JWKS
  let keys: Array<JsonWebKey & { kid?: string; alg?: string }>;
  if (config.jwks?.keys && Array.isArray(config.jwks.keys)) {
    keys = config.jwks.keys;
  } else if (config.idpJwksUrl) {
    const resp = await fetch(config.idpJwksUrl, {
      credentials: 'omit',
      redirect: 'error',
      cache: 'default',
    });
    if (!resp.ok) {
      throw new Error('인증 서버 공개키 묶음(JWKS)을 조회하지 못했습니다.');
    }
    const data = await resp.json();
    if (!data || !Array.isArray(data.keys)) {
      throw new Error('JWKS 응답 형식이 올바르지 않습니다.');
    }
    keys = data.keys;
  } else {
    throw new Error('ID 토큰 서명 검증을 위한 JWKS 설정 또는 엔드포인트가 필요합니다.');
  }

  // Match key by kid
  let matchingJwk: (JsonWebKey & { kid?: string; alg?: string }) | undefined;
  if (header.kid) {
    matchingJwk = keys.find((k) => k.kid === header.kid);
    if (!matchingJwk) {
      throw new Error(`ID 토큰의 kid(${header.kid})에 해당하는 공개키를 JWKS에서 찾을 수 없습니다.`);
    }
  } else if (keys.length === 1) {
    matchingJwk = keys[0];
  } else {
    throw new Error('ID 토큰 헤더에 kid가 없으며 JWKS에 고유 공개키가 없습니다.');
  }

  if (matchingJwk.alg && matchingJwk.alg !== header.alg) {
    throw new Error('JWK의 alg와 ID 토큰 헤더의 alg가 일치하지 않습니다.');
  }

  const data = new TextEncoder().encode(`${parts[0]}.${parts[1]}`);
  const signature = base64UrlToUint8Array(parts[2]);

  let subtleAlg: RsaHashedImportParams | EcKeyImportParams;
  if (header.alg === 'RS256') {
    subtleAlg = { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' };
  } else {
    subtleAlg = { name: 'ECDSA', namedCurve: 'P-256' };
  }

  const cryptoKey = await crypto.subtle.importKey(
    'jwk',
    matchingJwk,
    subtleAlg,
    false,
    ['verify'],
  );

  const isValid = await crypto.subtle.verify(
    header.alg === 'RS256' ? 'RSASSA-PKCS1-v1_5' : { name: 'ECDSA', hash: { name: 'SHA-256' } },
    cryptoKey,
    signature as unknown as BufferSource,
    data as unknown as BufferSource,
  );

  if (!isValid) {
    throw new Error('ID 토큰 전자 서명 검증에 실패했습니다.');
  }
}

/**
 * Sanitizes return URL ensuring it is a safe same-origin path/query.
 * Rejects absolute URLs, scheme-relative URLs, fragments, and credentials.
 */
export function sanitizeReturnUrl(returnUrl?: string): string {
  if (!returnUrl) return '/studio';
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(returnUrl)) return '/studio';
  if (returnUrl.startsWith('//')) return '/studio';
  if (returnUrl.includes('#')) return '/studio';
  if (!returnUrl.startsWith('/')) return '/studio';
  if (returnUrl.includes('@')) return '/studio';
  return returnUrl;
}

/**
 * Atomic session commit helper: sets in-memory bearer token and registers expiration timer.
 */
export function commitSession(token: string, expiresAt?: number): void {
  setAuthToken(token);
  if (typeof expiresAt === 'number') {
    registerSessionExpiration(expiresAt);
  }
}

/**
 * Checks whether the currently saved transaction in sessionStorage is a step-up transaction.
 */
export function isStepUpPending(): boolean {
  try {
    const saved = sessionStorage.getItem(STORAGE_KEY);
    if (!saved) return false;
    const tx = JSON.parse(saved);
    if (typeof tx !== 'object' || tx === null || Array.isArray(tx)) return false;
    return tx.isStepUp === true;
  } catch {
    return false;
  }
}

export function parseJwtPayload(token: string): JwtClaims | null {
  if (typeof token !== 'string') return null;
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  try {
    const segment = parts[1];
    if (!/^[A-Za-z0-9_-]+$/.test(segment)) return null;
    const base64 = segment.replace(/-/g, '+').replace(/_/g, '/');
    const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=');
    const json = atob(padded);
    return JSON.parse(json);
  } catch {
    return null;
  }
}

export function validateTokenExpiration(
  token: string,
  nowUnixSeconds = Math.floor(Date.now() / 1000),
  options: { requireJwt?: boolean } = {},
): void {
  const { requireJwt = true } = options;
  if (typeof token !== 'string' || !token.trim()) {
    throw new Error('인증 토큰이 비어 있습니다.');
  }
  const parts = token.split('.');
  if (parts.length !== 3) {
    if (requireJwt) {
      throw new Error('인증 토큰(JWT) 형식이 올바르지 않습니다.');
    }
    return;
  }
  const claims = parseJwtPayload(token);
  if (!claims) {
    throw new Error('인증 토큰(JWT) 형식이 올바르지 않습니다.');
  }

  if (!Number.isInteger(claims.exp) || !Number.isInteger(claims.iat)) {
    throw new Error('인증 토큰에 유효한 정수형 exp 및 iat 클레임이 필요합니다.');
  }

  const lifetime = claims.exp! - claims.iat!;
  if (lifetime <= 0 || lifetime > 3600) {
    throw new Error('인증 토큰 유효 기간이 서버 계약 허용치(최대 3600초)를 초과하거나 올바르지 않습니다.');
  }

  if (claims.exp! + CLOCK_SKEW_SEC <= nowUnixSeconds) {
    throw new Error('이미 만료된 인증 토큰입니다.');
  }
}

export function buildLogoutUrl(postLogoutRedirectUri?: string): string | null {
  try {
    const config = authConfig();
    if (!config.idpLogoutUrl) return null;
    const url = new URL(config.idpLogoutUrl);
    url.searchParams.set('client_id', config.clientId);
    url.searchParams.set('post_logout_redirect_uri', postLogoutRedirectUri || window.location.origin);
    return url.href;
  } catch {
    return null;
  }
}

export function performLogout(options?: { redirectIdp?: boolean; postLogoutRedirectUri?: string }): string | null {
  clearSessionExpiration();
  clearAuthToken();
  sessionStorage.removeItem(STORAGE_KEY);
  forgetAllStartIds();
  if (options?.redirectIdp) {
    const logoutUrl = buildLogoutUrl(options.postLogoutRedirectUri);
    if (logoutUrl && typeof window !== 'undefined' && window.location) {
      window.location.assign(logoutUrl);
      return logoutUrl;
    }
  }
  return null;
}

export async function beginLogin(forDraft = false): Promise<string> {
  const config = authConfig();
  const verifier = generateCodeVerifier();
  const challenge = await generateCodeChallenge(verifier);
  const isOpenId = config.scope.split(/\s+/).includes('openid');
  const nonce = isOpenId ? generateNonce() : undefined;
  const tx: Transaction = {
    config,
    verifier,
    state: (forDraft ? 'draft.' : '') + generateState(),
    nonce,
    createdAt: Date.now(),
    redirectUri: config.redirectUri,
  };
  const url = new URL(config.idpAuthorizeUrl);
  const params: Record<string, string> = {
    response_type: 'code',
    client_id: config.clientId,
    redirect_uri: tx.redirectUri,
    scope: config.scope,
    state: tx.state,
    code_challenge: challenge,
    code_challenge_method: 'S256',
  };
  if (tx.nonce) {
    params.nonce = tx.nonce;
  }
  for (const [key, value] of Object.entries(params)) {
    url.searchParams.set(key, value);
  }
  sessionStorage.setItem(STORAGE_KEY, JSON.stringify(tx));
  return url.href;
}

/**
 * Validates FreshAuthenticationStepUpRequest strictly per schema:
 * - prompt === 'login'
 * - max_age === 300
 * - additionalProperties: false (no extra keys allowed)
 */
export function validateStepUpRequest(req: unknown): asserts req is FreshAuthenticationStepUpRequest {
  if (!req || typeof req !== 'object' || Array.isArray(req)) {
    throw new Error('FreshAuthenticationStepUpRequest는 객체여야 합니다.');
  }
  const keys = Object.keys(req);
  if (keys.length !== 2 || !keys.includes('prompt') || !keys.includes('max_age')) {
    throw new Error('FreshAuthenticationStepUpRequest는 정확히 prompt와 max_age 두 필드만 허용하며 추가 필드는 금지됩니다.');
  }
  const obj = req as Record<string, unknown>;
  if (obj.prompt !== 'login') {
    throw new Error('prompt는 반드시 "login"이어야 합니다.');
  }
  if (obj.max_age !== 300) {
    throw new Error('max_age는 반드시 300이어야 합니다.');
  }
}

export interface StepUpOptions {
  returnUrl?: string;
  customParams?: Record<string, unknown>;
}

/**
 * Initiates an OIDC step-up re-authentication flow (Card 192 / S12-BE Handoff).
 * Generates fresh PKCE code_verifier, state, and nonce.
 * Preserves the existing in-memory auth token in the transaction.
 * Appends exact prompt=login&max_age=300 to authorize URL, rejecting additional parameters.
 */
export async function beginStepUp(options?: StepUpOptions): Promise<string> {
  const config = authConfig();
  const verifier = generateCodeVerifier();
  const challenge = await generateCodeChallenge(verifier);

  // F-R4: openid scope is strictly required for step-up (fail-closed)
  const scopes = config.scope.split(/\s+/).filter(Boolean);
  if (!scopes.includes('openid')) {
    throw new Error('재인증(Step-Up)을 위해서는 openid 스코프가 필수입니다.');
  }
  const nonce = generateNonce();

  // Validate step-up contract: prompt='login', max_age=300, reject additional properties
  const stepUpParams: Record<string, unknown> = {
    prompt: 'login',
    max_age: 300,
    ...(options?.customParams || {}),
  };
  validateStepUpRequest(stepUpParams);

  // Codex Decision (b): NO tokens in sessionStorage. Only non-secret transaction state.
  const returnUrl = sanitizeReturnUrl(options?.returnUrl);
  const tx: Transaction = {
    config,
    verifier,
    state: generateState(),
    nonce,
    createdAt: Date.now(),
    redirectUri: config.redirectUri,
    isStepUp: true,
    returnUrl,
  };

  const url = new URL(config.idpAuthorizeUrl);
  const params: Record<string, string> = {
    response_type: 'code',
    client_id: config.clientId,
    redirect_uri: tx.redirectUri,
    scope: config.scope,
    state: tx.state,
    code_challenge: challenge,
    code_challenge_method: 'S256',
    prompt: 'login',
    max_age: '300',
    nonce: tx.nonce!,
  };

  const allowedKeys = new Set([
    'response_type',
    'client_id',
    'redirect_uri',
    'scope',
    'state',
    'code_challenge',
    'code_challenge_method',
    'prompt',
    'max_age',
    'nonce',
  ]);

  for (const [key, value] of Object.entries(params)) {
    if (!allowedKeys.has(key)) {
      throw new Error(`허용되지 않은 인가 파라미터가 포함되었습니다: ${key}`);
    }
    url.searchParams.set(key, value);
  }

  sessionStorage.setItem(STORAGE_KEY, JSON.stringify(tx));
  return url.href;
}

export function hasLoginCallback(): boolean {
  return window.location.pathname === '/callback';
}

export async function completeLogin(search = window.location.search): Promise<{
  token: string;
  user: SessionUser;
  expiresAt: number;
  isStepUp?: boolean;
}> {
  const params = new URLSearchParams(search);
  const saved = sessionStorage.getItem(STORAGE_KEY);
  sessionStorage.removeItem(STORAGE_KEY);
  let tx: Transaction | null = null;
  if (saved) {
    try {
      tx = JSON.parse(saved);
    } catch {
      tx = null;
    }
  }
  if (hasLoginCallback()) window.history.replaceState({}, '', tx?.returnUrl || '/studio');
  if (!saved || !tx) {
    throw new Error('로그인 요청이 없거나 만료됐습니다. 다시 로그인하세요.');
  }

  // F-R3: Step-up transaction must not be handled by completeLogin()
  if (tx.isStepUp === true) {
    throw new Error('재인증(Step-Up) 트랜잭션은 completeStepUp()으로 처리해야 합니다.');
  }
  if (tx.isStepUp !== undefined && typeof tx.isStepUp !== 'boolean') {
    throw new Error('로그인 요청 검증에 실패했습니다. 다시 로그인하세요.');
  }

  try {
    const config = authConfig();
    if (
      JSON.stringify(tx.config) !== JSON.stringify(config) ||
      tx.redirectUri !== config.redirectUri ||
      typeof tx.state !== 'string' ||
      !tx.state ||
      params.getAll('state').length !== 1 ||
      params.get('state') !== tx.state ||
      !Number.isFinite(tx.createdAt) ||
      Date.now() - tx.createdAt > 600000 ||
      Date.now() < tx.createdAt ||
      typeof tx.verifier !== 'string' ||
      !/^[A-Za-z0-9_-]{43,128}$/.test(tx.verifier)
    ) {
      throw new Error('로그인 요청 검증에 실패했습니다. 다시 로그인하세요.');
    }
    if (params.has('error') || params.getAll('code').length !== 1 || !params.get('code')) {
      throw new Error('인증 제공자가 로그인을 완료하지 못했습니다.');
    }
    // No resource token or tracing header may be sent to the IdP.
    const response = await fetch(config.idpTokenUrl, {
      method: 'POST',
      credentials: 'omit',
      redirect: 'error',
      cache: 'no-store',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        grant_type: 'authorization_code',
        code: params.get('code')!,
        code_verifier: tx.verifier,
        client_id: config.clientId,
        redirect_uri: tx.redirectUri,
      }),
    });
    if (!response.ok) throw new Error('인증 코드 교환에 실패했습니다. 다시 로그인하세요.');
    const result = await response.json();
    if (
      typeof result.access_token !== 'string' ||
      !result.access_token ||
      typeof result.token_type !== 'string' ||
      result.token_type.toLowerCase() !== 'bearer'
    ) {
      throw new Error('인증 토큰 응답이 올바르지 않습니다.');
    }

    const nowSec = Math.floor(Date.now() / 1000);
    let idClaims: JwtClaims | null = null;

    // OIDC ID token validation (when nonce was sent or id_token is provided)
    if (tx.nonce || result.id_token) {
      if (typeof result.id_token !== 'string' || !result.id_token.trim()) {
        throw new Error('OIDC 인증 응답에 ID 토큰(id_token)이 누락되었습니다.');
      }
      if (config.jwks?.keys) {
        await verifyIdTokenSignature(result.id_token, config);
      }
      idClaims = parseJwtPayload(result.id_token);
      if (!idClaims) {
        throw new Error('ID 토큰 페이로드가 올바르지 않습니다.');
      }
      if (tx.nonce && (typeof idClaims.nonce !== 'string' || idClaims.nonce !== tx.nonce)) {
        throw new Error('ID 토큰의 nonce가 로그인 요청 트랜잭션과 일치하지 않습니다.');
      }
      if (config.issuer && (typeof idClaims.iss !== 'string' || idClaims.iss !== config.issuer)) {
        throw new Error('ID 토큰의 발급자(iss)가 설정된 issuer와 일치하지 않습니다.');
      }
      if (typeof idClaims.aud === 'string') {
        if (idClaims.aud !== config.clientId) {
          throw new Error('ID 토큰의 대상(aud)이 클라이언트 ID와 일치하지 않습니다.');
        }
      } else if (Array.isArray(idClaims.aud)) {
        if (!idClaims.aud.includes(config.clientId)) {
          throw new Error('ID 토큰의 대상(aud) 목록에 클라이언트 ID가 포함되지 않았습니다.');
        }
        if (idClaims.aud.length > 1 && idClaims.azp !== config.clientId) {
          throw new Error('다중 대상(aud) ID 토큰의 azp가 클라이언트 ID와 일치하지 않습니다.');
        }
      } else {
        throw new Error('ID 토큰의 대상(aud)이 올바르지 않습니다.');
      }
      if (idClaims.azp !== undefined && idClaims.azp !== config.clientId) {
        throw new Error('ID 토큰의 azp가 클라이언트 ID와 일치하지 않습니다.');
      }
      if (!Number.isInteger(idClaims.exp)) {
        throw new Error('ID 토큰의 만료 시각(exp)이 정수가 아니거나 누락되었습니다.');
      }
      if (idClaims.exp! + CLOCK_SKEW_SEC <= nowSec) {
        throw new Error('ID 토큰이 이미 만료되었습니다.');
      }
      if (idClaims.iat !== undefined && !Number.isInteger(idClaims.iat)) {
        throw new Error('ID 토큰의 발급 시각(iat)이 정수가 아닙니다.');
      }
    }

    // Client-side fail-closed token validity check against server contract (0 < exp - iat <= 3600)
    validateTokenExpiration(result.access_token, nowSec, { requireJwt: false });

    const session = await fetch('/v1/session', {
      credentials: 'omit',
      redirect: 'error',
      cache: 'no-store',
      headers: { Authorization: `Bearer ${result.access_token}` },
    });
    if (!session.ok) throw new Error('서버가 인증 토큰을 허용하지 않았습니다.');
    const identity = await session.json();
    if (
      typeof identity.subjectId !== 'string' ||
      !/^oidc:[0-9a-f]{64}$/.test(identity.subjectId) ||
      typeof identity.tenantId !== 'string' ||
      !identity.tenantId ||
      !Number.isInteger(identity.expiresAt) ||
      identity.expiresAt + CLOCK_SKEW_SEC <= nowSec
    ) {
      throw new Error('서버 사용자 응답이 올바르지 않습니다.');
    }
    if (identity.expiresAt - nowSec > 3600 + CLOCK_SKEW_SEC) {
      throw new Error('서버 사용자 세션 유효 기간이 계약 허용치(최대 3600초)를 초과합니다.');
    }

    const preferredName =
      (typeof idClaims?.preferred_username === 'string' && idClaims.preferred_username.trim()) ||
      (typeof idClaims?.name === 'string' && idClaims.name.trim()) ||
      (typeof idClaims?.email === 'string' && idClaims.email.trim());

    const displayName =
      preferredName ||
      (identity.subjectId.startsWith('oidc:')
        ? `사용자 (${identity.subjectId.slice(5, 13)}…)`
        : identity.subjectId);

    return {
      token: result.access_token,
      user: {
        id: identity.subjectId,
        name: displayName,
        tenantId: identity.tenantId,
        role: '프로젝트별 권한',
      },
      expiresAt: identity.expiresAt,
      isStepUp: false,
    };
  } catch (err) {
    clearAuthToken();
    clearSessionExpiration();
    throw err;
  }
}

/**
 * Completes an OIDC step-up re-authentication flow (Card 192).
 * Verifies that the completed transaction is indeed a step-up transaction before any network exchange.
 * Validates ID token signature against JWKS and checks nonce binding.
 * Does not mutate active token before server verification succeeds.
 */
export async function completeStepUp(): Promise<{
  token: string;
  user: SessionUser;
  expiresAt: number;
  isStepUp: boolean;
}> {
  const params = new URLSearchParams(window.location.search);
  const saved = sessionStorage.getItem(STORAGE_KEY);
  sessionStorage.removeItem(STORAGE_KEY);
  let tx: Transaction | null = null;
  if (saved) {
    try {
      tx = JSON.parse(saved);
    } catch {
      tx = null;
    }
  }
  window.history.replaceState({}, '', tx?.returnUrl || '/studio');
  if (!saved || !tx) {
    throw new Error('로그인 요청이 없거나 만료됐습니다. 다시 로그인하세요.');
  }

  // F-R3: Verify step-up marker strictly BEFORE token exchange (reject non-boolean / truthy values)
  if (tx.isStepUp !== true) {
    throw new Error('진행 중인 재인증(Step-Up) 트랜잭션이 아닙니다.');
  }

  try {
    const config = authConfig();
    if (
      JSON.stringify(tx.config) !== JSON.stringify(config) ||
      tx.redirectUri !== config.redirectUri ||
      typeof tx.state !== 'string' ||
      !tx.state ||
      params.getAll('state').length !== 1 ||
      params.get('state') !== tx.state ||
      !Number.isFinite(tx.createdAt) ||
      Date.now() - tx.createdAt > 600000 ||
      Date.now() < tx.createdAt ||
      typeof tx.verifier !== 'string' ||
      !/^[A-Za-z0-9_-]{43,128}$/.test(tx.verifier)
    ) {
      throw new Error('로그인 요청 검증에 실패했습니다. 다시 로그인하세요.');
    }
    if (params.has('error') || params.getAll('code').length !== 1 || !params.get('code')) {
      throw new Error('인증 제공자가 로그인을 완료하지 못했습니다.');
    }

    // Step-up requires nonce
    if (!tx.nonce) {
      throw new Error('재인증 트랜잭션에 nonce가 누락되었습니다.');
    }

    const response = await fetch(config.idpTokenUrl, {
      method: 'POST',
      credentials: 'omit',
      redirect: 'error',
      cache: 'no-store',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        grant_type: 'authorization_code',
        code: params.get('code')!,
        code_verifier: tx.verifier,
        client_id: config.clientId,
        redirect_uri: tx.redirectUri,
      }),
    });
    if (!response.ok) throw new Error('인증 코드 교환에 실패했습니다. 다시 로그인하세요.');
    const result = await response.json();
    if (
      typeof result.access_token !== 'string' ||
      !result.access_token ||
      typeof result.token_type !== 'string' ||
      result.token_type.toLowerCase() !== 'bearer'
    ) {
      throw new Error('인증 토큰 응답이 올바르지 않습니다.');
    }

    const nowSec = Math.floor(Date.now() / 1000);

    // F-R1 & F-R4: ID token is strictly required and signature must be verified via JWKS
    if (typeof result.id_token !== 'string' || !result.id_token.trim()) {
      throw new Error('OIDC 인증 응답에 ID 토큰(id_token)이 누락되었습니다.');
    }

    await verifyIdTokenSignature(result.id_token, config);

    const idClaims = parseJwtPayload(result.id_token);
    if (!idClaims) {
      throw new Error('ID 토큰 페이로드가 올바르지 않습니다.');
    }
    if (typeof idClaims.nonce !== 'string' || idClaims.nonce !== tx.nonce) {
      throw new Error('ID 토큰의 nonce가 로그인 요청 트랜잭션과 일치하지 않습니다.');
    }
    if (config.issuer && (typeof idClaims.iss !== 'string' || idClaims.iss !== config.issuer)) {
      throw new Error('ID 토큰의 발급자(iss)가 설정된 issuer와 일치하지 않습니다.');
    }
    if (typeof idClaims.aud === 'string') {
      if (idClaims.aud !== config.clientId) {
        throw new Error('ID 토큰의 대상(aud)이 클라이언트 ID와 일치하지 않습니다.');
      }
    } else if (Array.isArray(idClaims.aud)) {
      if (!idClaims.aud.includes(config.clientId)) {
        throw new Error('ID 토큰의 대상(aud) 목록에 클라이언트 ID가 포함되지 않았습니다.');
      }
      if (idClaims.aud.length > 1 && idClaims.azp !== config.clientId) {
        throw new Error('다중 대상(aud) ID 토큰의 azp가 클라이언트 ID와 일치하지 않습니다.');
      }
    } else {
      throw new Error('ID 토큰의 대상(aud)이 올바르지 않습니다.');
    }
    if (idClaims.azp !== undefined && idClaims.azp !== config.clientId) {
      throw new Error('ID 토큰의 azp가 클라이언트 ID와 일치하지 않습니다.');
    }
    if (!Number.isInteger(idClaims.exp)) {
      throw new Error('ID 토큰의 만료 시각(exp)이 정수가 아니거나 누락되었습니다.');
    }
    if (idClaims.exp! + CLOCK_SKEW_SEC <= nowSec) {
      throw new Error('ID 토큰이 이미 만료되었습니다.');
    }
    if (idClaims.iat !== undefined && !Number.isInteger(idClaims.iat)) {
      throw new Error('ID 토큰의 발급 시각(iat)이 정수가 아닙니다.');
    }

    validateTokenExpiration(result.access_token, nowSec, { requireJwt: false });

    const session = await fetch('/v1/session', {
      credentials: 'omit',
      redirect: 'error',
      cache: 'no-store',
      headers: { Authorization: `Bearer ${result.access_token}` },
    });
    if (!session.ok) throw new Error('서버가 인증 토큰을 허용하지 않았습니다.');
    const identity = await session.json();
    if (
      typeof identity.subjectId !== 'string' ||
      !/^oidc:[0-9a-f]{64}$/.test(identity.subjectId) ||
      typeof identity.tenantId !== 'string' ||
      !identity.tenantId ||
      !Number.isInteger(identity.expiresAt) ||
      identity.expiresAt + CLOCK_SKEW_SEC <= nowSec
    ) {
      throw new Error('서버 사용자 응답이 올바르지 않습니다.');
    }
    if (identity.expiresAt - nowSec > 3600 + CLOCK_SKEW_SEC) {
      throw new Error('서버 사용자 세션 유효 기간이 계약 허용치(최대 3600초)를 초과합니다.');
    }

    const preferredName =
      (typeof idClaims?.preferred_username === 'string' && idClaims.preferred_username.trim()) ||
      (typeof idClaims?.name === 'string' && idClaims.name.trim()) ||
      (typeof idClaims?.email === 'string' && idClaims.email.trim());

    const displayName =
      preferredName ||
      (identity.subjectId.startsWith('oidc:')
        ? `사용자 (${identity.subjectId.slice(5, 13)}…)`
        : identity.subjectId);

    return {
      token: result.access_token,
      user: {
        id: identity.subjectId,
        name: displayName,
        tenantId: identity.tenantId,
        role: '프로젝트별 권한',
      },
      expiresAt: identity.expiresAt,
      isStepUp: true,
    };
  } catch (err) {
    clearAuthToken();
    clearSessionExpiration();
    throw err;
  }
}

// The opener reads only its own WindowProxy after the exact registered return.
// No messages, tokens, verifier or draft data are sent to the sign-in window.
export function isDraftReturn() {
  return hasLoginCallback() && new URLSearchParams(window.location.search).get('state')?.startsWith('draft.');
}

export async function signInForDraft() {
  sessionStorage.removeItem(STORAGE_KEY);
  const child = window.open('about:blank', '_blank', 'popup,width=600,height=760');
  if (!child) throw new Error('로그인 창이 차단되었습니다. 팝업을 허용하고 다시 시도하세요.');
  let state: string | null = null;
  try {
    child.opener = null;
    const url = new URL(await beginLogin(true));
    state = url.searchParams.get('state');
    const callback = new URL(authConfig().redirectUri);
    child.location.replace(url.href);
    const deadline = Date.now() + 300_000;
    while (!child.closed && Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 200));
      let returned: URL;
      try { returned = new URL(child.location.href); } catch { continue; } // Cross-origin IdP.
      if (returned.origin !== callback.origin || returned.pathname !== callback.pathname) continue;
      if (!state || returned.searchParams.get('state') !== state) break;
      child.close();
      return await completeLogin(returned.search);
    }
    throw new Error('로그인 창이 닫혔거나 시간이 지났습니다. 다시 시도하세요.');
  } finally {
    if (!child.closed) child.close();
    try {
      const saved = sessionStorage.getItem(STORAGE_KEY);
      if (state && saved && JSON.parse(saved)?.state === state) sessionStorage.removeItem(STORAGE_KEY);
    } catch { /* Cleanup must not hide the sign-in failure. A retry starts clean. */ }
  }
}
