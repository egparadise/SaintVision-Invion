import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { singleOperatorFacts } from '../src/shared/api/singleOperator';
import { APPROVAL_STORAGE_KEY, approvalLoginUrl, dropUnfinishedApprovalLogin, takeApprovalLogin, exchangeApprovalCode } from '../src/features/auth/approvalLogin';
import { getAuthToken, setAuthToken } from '../src/shared/api/client';

const nonce = 'n'.repeat(43);
const requestId = '11111111-1111-4111-8111-111111111111';
const digest = 'a'.repeat(64);
const origin = window.location.origin;
const login = {
  client_id: 'sv-approval', nonce, redirect_uri: `${origin}/approval-callback`, scope: 'openid inv.api',
  prompt: 'login', max_age: 300, response_type: 'code', code_challenge_method: 'S256',
};
const target = { kind: 'containment' as const, approvalId: '22222222-2222-4222-8222-222222222222' };
const bound = { requestId, digest, expiresAt: '2030-01-01T00:00:00Z' };
const start = (over: object = {}, nonceOver = nonce) => approvalLoginUrl(
  { target, ...bound }, { nonce: nonceOver, expiresAt: '2030-01-01T00:00:00Z', login: { ...login, ...over } } as never);

beforeEach(() => {
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
  (window as any).__SAINTVISION_CONFIG__ = {
    clientId: 'portal', idpAuthorizeUrl: 'https://idp.test/auth', idpTokenUrl: 'https://idp.test/token', scope: 'openid inv.api other',
  };
});
afterEach(() => { vi.unstubAllGlobals(); setAuthToken(null); });

describe('which rows one operator decides', () => {
  const row = { approvalMode: 'single-operator', approvalModeVersion: 1, requestId, risk: 'high', requiredApprovals: 1,
    notBefore: '2030-01-01T00:00:00Z', operatorDecision: null };
  it('reads the mode from the row and never from the number of approvals', () => {
    expect(singleOperatorFacts({ requiredApprovals: 1 })).toBeNull();
    expect(singleOperatorFacts({ approvalMode: 'independent-two', approvalModeVersion: 0, requiredApprovals: 2 })).toBeNull();
    expect(singleOperatorFacts(row)).toMatchObject({ requestId, risk: 'high' });
  });
  it.each([
    ['an unknown mode', { approvalMode: 'nobody' }], ['two approvals', { requiredApprovals: 2 }], ['no request', { requestId: undefined }],
    ['an unknown risk', { risk: 'low' }], ['no waiting time', { notBefore: undefined }], ['half a decision', { operatorDecision: { decision: 'approve' } }],
    ['no version', { approvalModeVersion: 0 }], ['a version in text', { approvalModeVersion: '1' }], ['half a version', { approvalModeVersion: 1.5 }],
  ])('refuses a row with %s', (_name, over) => {
    expect(() => singleOperatorFacts({ ...row, ...over })).toThrow();
  });
  it('refuses one person\'s decision on a row of two', () => {
    expect(() => singleOperatorFacts({ approvalMode: 'independent-two', operatorDecision: { decision: 'approve', operatorSubject: 'a', selfRequested: true, decidedAt: '2030-01-01T00:00:00Z' } })).toThrow();
  });
});

describe('the login of one approval', () => {
  it('sends exactly what the server gave, with a new state and challenge each time', async () => {
    const first = new URL(await start()); const second = new URL(await start());
    expect(first.origin + first.pathname).toBe('https://idp.test/auth');
    const params = Object.fromEntries(first.searchParams);
    const { state, code_challenge, ...fixed } = params;
    expect(fixed).toEqual({ ...login, max_age: '300' });
    expect(state).toMatch(/^[0-9a-f]{32}$/);
    expect(code_challenge).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(second.searchParams.get('state')).not.toBe(state);
    expect(second.searchParams.get('code_challenge')).not.toBe(code_challenge);
  });
  it.each([
    ['another client', { client_id: 'portal' }], ['another origin', { redirect_uri: 'https://evil.test/approval-callback' }],
    ['another path', { redirect_uri: `${origin}/callback` }], ['a query', { redirect_uri: `${origin}/approval-callback?x=1` }],
    ['more scope', { scope: 'openid inv.api admin' }], ['no fresh login', { prompt: 'none' }], ['an older login', { max_age: 3600 }],
    ['an extra value', { acr_values: '1' }], ['another nonce', { nonce: 'm'.repeat(43) }],
  ])('refuses %s', async (_name, over) => {
    await expect(start(over)).rejects.toThrow();
    expect(sessionStorage.getItem(APPROVAL_STORAGE_KEY)).toBeNull();
  });
  it('keeps no token in the browser and can be used once', async () => {
    setAuthToken('portal-token');
    const state = new URL(await start()).searchParams.get('state');
    expect(JSON.stringify({ ...sessionStorage })).not.toContain('portal-token');
    window.history.replaceState({}, '', `/approval-callback?code=one&state=${state}`);
    const taken = takeApprovalLogin();
    expect(taken.code).toBe('one');
    expect(window.location.search).toBe('');
    expect(sessionStorage.getItem(APPROVAL_STORAGE_KEY)).toBeNull();
    window.history.replaceState({}, '', `/approval-callback?code=one&state=${state}`);
    expect(() => takeApprovalLogin()).toThrow();
  });
  it.each([
    ['another state', () => `code=one&state=${'0'.repeat(32)}`], ['two states', (s: string) => `code=one&state=${s}&state=${s}`],
    ['two codes', (s: string) => `code=one&code=two&state=${s}`], ['no code', (s: string) => `state=${s}`],
    ['a refusal', (s: string) => `error=access_denied&state=${s}`],
  ])('refuses %s and forgets the login', async (_name, query) => {
    const state = new URL(await start()).searchParams.get('state')!;
    window.history.replaceState({}, '', `/approval-callback?${query(state)}`);
    expect(() => takeApprovalLogin()).toThrow();
    expect(window.location.search).toBe('');
    expect(sessionStorage.getItem(APPROVAL_STORAGE_KEY)).toBeNull();
  });
  it('exchanges the code as the approval client and leaves the portal session alone', async () => {
    const state = new URL(await start()).searchParams.get('state');
    window.history.replaceState({}, '', `/approval-callback?code=one&state=${state}`);
    const fetchMock = vi.fn(async (..._args: any[]) => new Response(JSON.stringify({ access_token: 'approval-token', token_type: 'Bearer' })));
    vi.stubGlobal('fetch', fetchMock);
    await expect(exchangeApprovalCode(takeApprovalLogin())).resolves.toBe('approval-token');
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('https://idp.test/token');
    const body = Object.fromEntries(new URLSearchParams(init.body));
    expect(body).toMatchObject({ grant_type: 'authorization_code', client_id: 'sv-approval', redirect_uri: login.redirect_uri });
    expect(body.code).toBe('one');
    expect(init).toMatchObject({ credentials: 'omit', redirect: 'error', cache: 'no-store' });
    expect(new Headers(init.headers).has('Authorization')).toBe(false);
    expect(getAuthToken()).toBeNull();
    expect(JSON.stringify({ ...sessionStorage })).not.toContain('approval-token');
  });
});

it('forgets an unfinished login in the portal, loaded again or brought back from memory', async () => {
  await start();
  expect(sessionStorage.getItem(APPROVAL_STORAGE_KEY)).toContain('verifier');
  dropUnfinishedApprovalLogin();
  expect(sessionStorage.getItem(APPROVAL_STORAGE_KEY)).toBeNull();
  await start();
  const show = (persisted: boolean) => window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted }));
  show(false); expect(sessionStorage.getItem(APPROVAL_STORAGE_KEY)).not.toBeNull();
  show(true); expect(sessionStorage.getItem(APPROVAL_STORAGE_KEY)).toBeNull();
});

it('opens the portal and stops only the approval login when the browser blocks storage', async () => {
  const blocked = vi.spyOn(globalThis, 'sessionStorage', 'get').mockImplementation(() => { throw new DOMException('denied', 'SecurityError'); });
  try {
    expect(() => dropUnfinishedApprovalLogin()).not.toThrow();
    const failed = vi.fn();
    window.addEventListener('error', failed);
    window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
    window.removeEventListener('error', failed);
    expect(failed).not.toHaveBeenCalled();
    await expect(start()).rejects.toThrow('저장소를 막아');
    window.history.replaceState({}, '', '/approval-callback?code=one&state=two');
    expect(() => takeApprovalLogin()).toThrow('저장소를 막아');
    expect(window.location.search).toBe('');
  } finally { blocked.mockRestore(); }
});

it('keeps the one-use code of the approval login out of the service worker', () => {
  const source = readFileSync(resolve(__dirname, '../public/sw.js'), 'utf8');
  const listeners: Record<string, (event: unknown) => void> = {};
  const caches = { match: vi.fn(async () => undefined), open: vi.fn(async () => ({ put: vi.fn() })) };
  const scope = { addEventListener: (type: string, listener: (event: unknown) => void) => { listeners[type] = listener; }, location: new URL('https://portal.test/sw.js') };
  new Function('self', 'caches', 'fetch', source)(scope, caches, vi.fn(async () => new Response('')));
  const ask = (path: string) => {
    const respondWith = vi.fn();
    listeners.fetch({ request: { url: `https://portal.test${path}`, method: 'GET', mode: 'cors', headers: new Headers() }, respondWith });
    return respondWith;
  };
  expect(ask('/approval-callback?code=one&state=two')).not.toHaveBeenCalled();
  expect(ask('/callback?code=one&state=two')).not.toHaveBeenCalled();
  expect(ask('/assets/app-1234.js')).toHaveBeenCalled();
});
