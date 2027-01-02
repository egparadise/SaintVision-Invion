// @vitest-environment happy-dom
(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
import { webcrypto } from 'node:crypto';
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApprovalCallback } from '../src/features/auth/ApprovalCallback';
import { APPROVAL_STORAGE_KEY, APPROVED_CONTAINMENT_KEY, approvalLoginUrl, runTarget, type ApprovalTarget } from '../src/features/auth/approvalLogin';
import { ApprovalModePanel } from '../src/features/admin/ApprovalModePanel';
import { APPROVAL_POLL_MS, ContainmentApprovalPanel } from '../src/features/admin/ContainmentApprovalPanel';
import { ApprovalDetail } from '../src/features/approvals/ApprovalDetail';
import { ApprovalCenter } from '../src/features/approvals/ApprovalCenter';
import { GitReview } from '../src/features/editor/GitReview';
import { ModelRunProgress } from '../src/features/modelRuns/ModelRunProgress';
import { ModelDeploymentApprovalPanel } from '../src/features/mlops/ModelDeploymentApprovalPanel';
import { noteApprovalMode } from '../src/shared/api/approvalMode';
import { setAuthToken } from '../src/shared/api/client';
import { decideApproval, _resetKernelMutationCache } from '../src/shared/api/kernelMutations';
import { fetchObservedApprovals } from '../src/shared/api/runApprovalObservation';
import { doubtServerClock } from '../src/shared/api/serverClock';
import { isContainmentApproval } from '../src/shared/api/containment';

const project = 'prj_' + 'A'.repeat(26);
const run = 'run_' + 'B'.repeat(26);
const approvalId = 'apr_' + 'C'.repeat(26);
const uuid = '22222222-2222-4222-8222-222222222222';
const requestId = '11111111-1111-4111-8111-111111111111';
const digest = 'a'.repeat(64);
const nonce = 'n'.repeat(43);
const origin = window.location.origin;
/** Nothing that looks like two people may stand on a screen of one. */
const TWO = /두 사람|두 명|2인|\d\s*\/\s*2|1\/1|2차|필요 승인 수|명이 승인/;
const MODE = '한 사람 승인 (다른 사람이 확인하지 않음)';

let now = 0;
const at = (ms: number) => new Date(now + ms).toISOString();
const decision = (over: object = {}) => ({ decision: 'approve', operatorSubject: 'oidc:operator', selfRequested: true, decidedAt: at(0), ...over });
const single = (over: object = {}) => ({
  approvalMode: 'single-operator', approvalModeVersion: 1, requestId, risk: 'normal', notBefore: at(-60_000), operatorDecision: null, requiredApprovals: 1, ...over,
});
const login = { client_id: 'sv-approval', nonce, redirect_uri: `${origin}/approval-callback`, scope: 'openid inv.api', prompt: 'login',
  max_age: 300, response_type: 'code', code_challenge_method: 'S256' };
const runRow = (over: object = {}) => ({ approvalId, projectId: project, runId: run, requesterId: 'me', actionDigest: digest, policyVersion: 'v1',
  status: 'pending', expiresAt: at(600_000), runVersion: 3, ...single(), ...over });
const review = (over: object = {}) => ({ approval: runRow(over), riskLevel: 'L2', policyDigest: 'b'.repeat(64), workload: {
  kind: 'Workload', projectId: project, workspaceId: 'wsp_1', command: ['python', 'train.py'], imageDigest: 'sha256:' + 'c'.repeat(64),
  timeoutSeconds: 60, resources: { cpuMillis: 1, memoryBytes: 1, gpuCount: 0, minVramBytes: 0 } } });
const containment = (over: object = {}) => ({ approvalId: uuid, operation: 'kill', nodeId: null, expectedVersion: 1, gateVersion: 1, reasonCode: 'maintenance',
  contentDigest: digest, status: 'pending', expiresAt: at(300_000), requestedBy: 'me', currentApprovals: 0, ...single({ risk: 'protective' }), ...over });
const control = (over: object = {}) => ({ nodeId: null, version: 1, killSwitchActive: false, nodeStatus: null, activeLeases: 0, pendingDeliveries: 0,
  unsettledRuns: 0, settled: true, ...over });
const git = (over: object = {}) => ({ operationId: uuid, projectId: project, runId: run, phase: 'pending', contentDigest: digest, expiresAt: at(600_000), votes: [], result: null,
  proposal: { operationId: uuid, projectId: project, runId: run, requesterId: 'me', mode: 'push', repository: 'repo', branch: 'main', commit: 'd'.repeat(40),
    checkoutId: 'chk', expectedRevision: 1, snapshotSha256: digest },
  snapshot: { files: [{ path: 'a.py', sizeBytes: 1, sha256: digest, dataBase64: btoa('print(1)') }] }, ...single(), ...over });

type Answer = { status?: number; body?: unknown; fail?: boolean };
type Call = { method: string; path: string; auth: string | null; body: any; key: string | null };
let calls: Call[] = [];
let answers: Record<string, Answer | Answer[] | ((call: Call) => Answer)> = {};
const sent = (method: string, path: string) => calls.filter((call) => call.method === method && call.path === path);
const problem = (status: number, code: string) => ({ type: 'about:blank', title: '거절', status, code, category: code.split('-')[0], detail: '', retryable: false,
  traceId: '0'.repeat(32), causeRef: null, evidenceId: null });

let host: HTMLDivElement; let root: Root;
const q = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
const text = () => host.textContent ?? '';
const settle = async () => { for (let i = 0; i < 12; i += 1) await act(async () => { await Promise.resolve(); await new Promise((done) => setTimeout(done, 0)); }); };
const show = async (node: React.ReactNode) => { await act(async () => { root.render(node); }); await settle(); };
const click = async (element: Element | null, times = 1) => {
  expect(element).not.toBeNull();
  await act(async () => { for (let i = 0; i < times; i += 1) (element as HTMLElement).click(); });
  await settle();
};

beforeEach(() => {
  now = Date.now();
  calls = []; answers = {};
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
  Object.defineProperty(globalThis, 'crypto', { value: webcrypto, configurable: true });
  (window as any).__SAINTVISION_CONFIG__ = { clientId: 'portal', idpAuthorizeUrl: 'https://idp.test/auth', idpTokenUrl: 'https://idp.test/token' };
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: any = {}) => {
    const headers = new Headers(init.headers);
    const body = init.body instanceof URLSearchParams ? Object.fromEntries(init.body) : init.body ? JSON.parse(init.body) : undefined;
    const call = { method: init.method ?? 'GET', path: String(url), auth: headers.get('Authorization'), body, key: headers.get('Idempotency-Key') };
    calls.push(call);
    // The server refuses these before it looks at anything else; tests/server-write-routes.test.ts reads which they are.
    if (call.method === 'POST' && !call.key && /^\/v1\/operations\/(containment-approvals(\/[^/]+\/decision)?|kill-switch(\/clear)?)$|^\/v1\/nodes\/[^/]+\/(drain|resume|quarantine)$/.test(call.path)) {
      return new Response(JSON.stringify({ ...problem(422, 'VAL-0003'), detail: 'Idempotency-Key required' }), { status: 422, headers: { 'content-type': 'application/json' } });
    }
    const known = answers[`${call.method} ${call.path}`];
    const answer = typeof known === 'function' ? known(call) : Array.isArray(known) ? (known.length > 1 ? known.shift()! : known[0]) : known;
    if (!answer) return new Response(JSON.stringify(problem(404, 'RES-0004')), { status: 404, headers: { 'content-type': 'application/json' } });
    if (answer.fail) throw new TypeError('network');
    return new Response(JSON.stringify(answer.body), { status: answer.status ?? 200, headers: { 'content-type': 'application/json', date: new Date().toUTCString() } });
  }));
  answers['POST https://idp.test/token'] = { body: { access_token: 'approval-token', token_type: 'Bearer' } };
  answers['GET /v1/operations/approval-mode'] = { body: { approvalMode: 'single-operator', approvalModeVersion: 1, changedAt: at(-1000) } };
  setAuthToken('portal-token');
  _resetKernelMutationCache();
  host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount()); host.remove();
  noteApprovalMode(null); setAuthToken(null); vi.unstubAllGlobals();
});

const reviewUrl = `/v1/projects/${project}/approvals/${approvalId}/review`;
const decisionUrl = `/v1/projects/${project}/approvals/${approvalId}/decision`;
const item = async (over: object = {}) => {
  answers[`GET /v1/projects/${project}/approvals`] = { body: { items: [runRow(over)], nextCursor: null } };
  return (await fetchObservedApprovals(project))[0];
};
/** Everything up to the moment the browser is back from the login server. */
async function comeBack(target: ApprovalTarget, over: { digest?: string; confirmBy?: string } = {}) {
  const url = new URL(await approvalLoginUrl({ target, requestId, digest: over.digest ?? digest }, { nonce, expiresAt: over.confirmBy ?? at(300_000), login } as never));
  window.history.replaceState({}, '', `/approval-callback?code=one&state=${url.searchParams.get('state')}`);
  setAuthToken(null);
  calls = [];
  await show(<React.StrictMode><ApprovalCallback /></React.StrictMode>);
}

describe('the page after the approval login', () => {
  it('shows the same request and digest, and approves only after the button', async () => {
    const target = runTarget({ ...await item(), command: 'secret command' });
    answers[`GET ${reviewUrl}`] = { body: review() };
    answers[`POST ${decisionUrl}`] = { body: runRow({ status: 'approved', operatorDecision: decision() }) };
    await comeBack(target);
    expect(sent('POST', 'https://idp.test/token')).toHaveLength(1);
    expect(q('approval-confirm')?.dataset.phase).toBe('review');
    expect(text()).toContain('train.py'); expect(q('approval-confirm-digest')?.textContent).toBe(digest);
    expect(text()).toContain(MODE); expect(text()).not.toMatch(TWO);
    expect(sent('POST', decisionUrl)).toHaveLength(0);
    expect(document.activeElement).toBe(host.querySelector('h1'));
    await click(q('approval-confirm-approve'), 2);
    expect(sent('POST', decisionUrl)).toHaveLength(1);
    expect(sent('POST', decisionUrl)[0]).toMatchObject({ auth: 'Bearer approval-token', body: { decision: 'approve', nonce, actionDigest: digest } });
    expect(q('approval-confirm')?.dataset.phase).toBe('done');
    expect(text()).toContain('아직 실행되지 않았습니다'); expect(text()).not.toMatch(TWO);
    expect(calls.every((call) => call.path.startsWith('https://idp.test') || call.auth === 'Bearer approval-token')).toBe(true);
    expect(JSON.stringify({ ...sessionStorage })).not.toContain('approval-token');
  });

  it('keeps the command out of the browser storage while the login is under way', async () => {
    await approvalLoginUrl({ target: runTarget({ ...await item(), command: 'secret command' }), requestId, digest }, { nonce, expiresAt: at(1000), login } as never);
    expect(sessionStorage.getItem(APPROVAL_STORAGE_KEY)).not.toContain('secret command');
  });

  it.each([
    ['another digest', { digest: 'e'.repeat(64) }, {}], ['another request', {}, { requestId: uuid }], ['two approvers', {}, { approvalMode: 'independent-two', requiredApprovals: 1 }],
  ])('approves nothing when the request came back with %s', async (_name, before, after) => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = { body: review(after) };
    await comeBack(target, before);
    expect(q('approval-confirm')?.dataset.phase).toBe('stopped');
    expect(q('approval-confirm-approve')).toBeNull();
    expect(sent('POST', decisionUrl)).toHaveLength(0);
  });

  it('can do nothing after a reload, and does not say that nothing was approved', async () => {
    await comeBack(runTarget(await item()));
    await act(async () => root.unmount()); root = createRoot(host); calls = [];
    await show(<ApprovalCallback />);
    expect(calls).toHaveLength(0);
    expect(q('approval-confirm')?.dataset.phase).toBe('over');
    expect(text()).not.toContain('승인하지 않았습니다');
  });

  it('forgets the token when the page is left, so the back button cannot approve', async () => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = { body: review() };
    await comeBack(target);
    await act(async () => { window.dispatchEvent(new Event('pagehide')); });
    expect(q('approval-confirm')?.dataset.phase).toBe('over');
    expect(q('approval-confirm-approve')).toBeNull();
  });

  it('after a lost answer reads the outcome before it lets anyone send again', async () => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = [{ body: review() }, { body: review({ status: 'approved', operatorDecision: decision() }) }];
    answers[`POST ${decisionUrl}`] = { fail: true };
    await comeBack(target);
    await click(q('approval-confirm-approve'));
    expect(q('approval-confirm')?.dataset.phase).toBe('unconfirmed');
    expect(text()).toContain('이미 승인됐을 수 있습니다');
    expect(q('approval-confirm-approve')).toBeNull();
    await click(q('approval-confirm-reread'));
    expect(q('approval-confirm')?.dataset.phase).toBe('done');
    expect(sent('POST', decisionUrl)).toHaveLength(1);
  });

  it('once the server lets the login read no more, says that it may be approved and leads to the portal', async () => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = [{ body: review() }, { status: 403, body: problem(403, 'AUTH-0082') }];
    answers[`POST ${decisionUrl}`] = { fail: true };
    await comeBack(target);
    await click(q('approval-confirm-approve')); await click(q('approval-confirm-reread'));
    expect(q('approval-confirm')?.dataset.phase).toBe('unconfirmed');
    expect(text()).toContain('이미 승인됐을 수 있습니다'); expect(text()).toContain('포털에 다시 로그인해 요청의 상태를 보세요');
    expect(text()).not.toContain('승인 로그인을 다시 하세요');
    expect(q('approval-confirm-reread')).toBeNull(); expect(q('approval-confirm-approve')).toBeNull();
    expect(q('approval-confirm-leave')?.textContent).toContain('로그인');
  });

  it.each([
    ['another digest', { actionDigest: 'e'.repeat(64) }], ['another approval', { approvalId: 'apr_' + 'D'.repeat(26) }],
    ['another run', { runId: 'run_' + 'D'.repeat(26) }], ['a state that is not approved', { status: 'pending' }],
  ])('does not call it approved when the answer is about %s', async (_name, over) => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = { body: review() };
    answers[`POST ${decisionUrl}`] = { body: runRow({ status: 'approved', operatorDecision: decision(), ...over }) };
    await comeBack(target);
    await click(q('approval-confirm-approve'));
    expect(q('approval-confirm')?.dataset.phase).toBe('unconfirmed');
  });

  it.each([['after a lost answer', true], ['before anything was sent', false]])('does not take a decision for an approval when the request is refused, %s', async (_name, send) => {
    const target = runTarget(await item());
    const odd = { body: review({ status: 'rejected', operatorDecision: decision() }) };
    answers[`GET ${reviewUrl}`] = send ? [{ body: review() }, odd] : odd;
    answers[`POST ${decisionUrl}`] = { fail: true };
    await comeBack(target);
    if (send) { await click(q('approval-confirm-approve')); await click(q('approval-confirm-reread')); }
    expect(q('approval-confirm')?.dataset.phase).toBe(send ? 'unconfirmed' : 'over');
    expect(text()).toContain('서로 맞지 않습니다'); expect(q('approval-confirm-approve')).toBeNull();
  });

  it.each([['another digest', { contentDigest: 'e'.repeat(64) }], ['another request', { approvalId: requestId }], ['a pending state', { status: 'pending' }]])(
    'does not call a release approved when the answer has %s', async (_name, over) => {
      const url = `/v1/operations/containment-approvals/${uuid}`;
      const row = containment({ operation: 'clear', risk: 'high' });
      answers[`GET ${url}`] = { body: row };
      answers[`POST ${url}/decision`] = { body: { ...row, status: 'approved', operatorDecision: decision(), ...over } };
      await comeBack({ kind: 'containment', approvalId: uuid });
      await click(q('approval-confirm-approve'));
      expect(q('approval-confirm')?.dataset.phase).toBe('unconfirmed');
      expect(sessionStorage.getItem(APPROVED_CONTAINMENT_KEY)).toBeNull();
    });

  it.each([['another digest', { contentDigest: 'e'.repeat(64) }], ['another operation', { operationId: requestId }], ['a refusal', { phase: 'rejected' }]])(
    'does not call a Git proposal approved when the answer has %s', async (_name, over) => {
      const url = `/v1/projects/${project}/git/${uuid}`;
      answers[`GET ${url}`] = { body: git() };
      answers[`POST ${url}/votes`] = { body: git({ operatorDecision: decision(), ...over }) };
      await comeBack({ kind: 'git', projectId: project, operationId: uuid });
      await click(q('approval-confirm-approve'));
      expect(q('approval-confirm')?.dataset.phase).toBe('unconfirmed');
    });

  it.each([
    ['the exchange', 'POST https://idp.test/token', 'signing-in'], ['the reading', `GET ${reviewUrl}`, 'reading'], ['the sending', `POST ${decisionUrl}`, 'sending'],
  ])('ends for good when the page is left during %s, whatever still arrives', async (_name, held, during) => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = { body: review() };
    answers[`POST ${decisionUrl}`] = { body: runRow({ status: 'approved', operatorDecision: decision() }) };
    let arrive = () => {};
    const real = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init: any = {}) => {
      if (`${init.method ?? 'GET'} ${url}` === held) await new Promise<void>((done) => { arrive = done; });
      return real(url, init);
    }));
    await comeBack(target);
    if (during === 'sending') await click(q('approval-confirm-approve'));
    expect(q('approval-confirm')?.dataset.phase).toBe(during);
    await act(async () => { window.dispatchEvent(new Event('pagehide')); });
    expect(q('approval-confirm')?.dataset.phase).toBe('over');
    arrive(); await settle();
    expect(q('approval-confirm')?.dataset.phase).toBe('over');
    expect(q('approval-confirm-approve')).toBeNull();
    if (during === 'signing-in') expect(calls.filter((call) => call.path.startsWith('/v1/'))).toHaveLength(0);
  });

  it('lets the keyboard reach the long command, and says that approving runs nothing yet', async () => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = { body: review() };
    await comeBack(target);
    expect(host.querySelector('pre')?.tabIndex).toBe(0); expect(host.querySelector('pre')?.getAttribute('aria-label')).toBe('실행할 명령과 입력');
    expect(text()).toContain('바로 실행되지는 않습니다');
  });

  it('sends a second time with the same key, and a refusal then does not mean that nothing was approved', async () => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = { body: review() };
    answers[`POST ${decisionUrl}`] = [{ fail: true }, { status: 409, body: problem(409, 'AUTH-0031') }];
    await comeBack(target);
    await click(q('approval-confirm-approve')); await click(q('approval-confirm-reread')); await click(q('approval-confirm-approve'));
    const [first, second] = sent('POST', decisionUrl);
    expect(second.key).toBe(first.key); expect(second.body).toEqual(first.body);
    expect(q('approval-confirm')?.dataset.phase).toBe('unconfirmed');
  });

  it.each([['AUTH-0082', 403, '승인 로그인을 다시'], ['AUTH-0083', 409, '승인 방식이 바뀌어'], ['AUTH-0081', 409, '기다리는 시간']])(
    'says what %s means', async (code, status, words) => {
      const target = runTarget(await item());
      answers[`GET ${reviewUrl}`] = { body: review() };
      answers[`POST ${decisionUrl}`] = { status, body: problem(status, code) };
      await comeBack(target);
      await click(q('approval-confirm-approve'));
      expect(q('approval-confirm')?.dataset.phase).toBe('stopped'); expect(text()).toContain(words);
    });

  it('does not send once the confirmation time is over', async () => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = { body: review() };
    await comeBack(target, { confirmBy: at(-1000) });
    expect((q('approval-confirm-approve') as HTMLButtonElement).disabled).toBe(true);
    expect(text()).toContain('확인 시간이 지나');
  });

  it('reads the request again when the clock was in doubt', async () => {
    const target = runTarget(await item());
    answers[`GET ${reviewUrl}`] = { body: review() };
    await comeBack(target);
    await act(async () => { doubtServerClock(); }); await settle();
    expect(sent('GET', reviewUrl)).toHaveLength(2);
    expect((q('approval-confirm-approve') as HTMLButtonElement).disabled).toBe(false);
  });

  it('approves the start of everything again and leaves its number for the portal', async () => {
    const url = `/v1/operations/containment-approvals/${uuid}`;
    const row = containment({ operation: 'clear', risk: 'high' });
    answers[`GET ${url}`] = { body: row };
    answers[`POST ${url}/decision`] = { body: { ...row, status: 'approved', operatorDecision: decision() } };
    await comeBack({ kind: 'containment', approvalId: uuid });
    expect(text()).toContain('비상 정지 해제'); expect(text()).not.toMatch(TWO);
    await click(q('approval-confirm-approve'));
    expect(sent('POST', `${url}/decision`)[0].body).toEqual({ decision: 'approve', nonce, contentDigest: digest });
    expect(text()).toContain('아직 적용되지 않았습니다');
    expect(sessionStorage.getItem(APPROVED_CONTAINMENT_KEY)).toBe(uuid);
  });

  it('approves a Git proposal with its files in view', async () => {
    const url = `/v1/projects/${project}/git/${uuid}`;
    answers[`GET ${url}`] = { body: git() };
    answers[`POST ${url}/votes`] = { body: git({ operatorDecision: decision() }) };
    await comeBack({ kind: 'git', projectId: project, operationId: uuid });
    expect(text()).toContain('print(1)');
    await click(q('approval-confirm-approve'));
    expect(sent('POST', `${url}/votes`)[0].body).toEqual({ decision: 'approve', nonce, contentDigest: digest });
    expect(q('approval-confirm')?.dataset.phase).toBe('done');
  });

  it('shows a document only when its text has the digest that is approved', async () => {
    const document = '{"purpose":"창설"}';
    const sha = Buffer.from(await webcrypto.subtle.digest('SHA-256', new TextEncoder().encode(document))).toString('hex');
    const url = `/v1/operations/single-documents/${uuid}`;
    const { requiredApprovals: _none, ...facts } = single({ risk: 'high' });
    answers[`GET ${url}`] = { body: { documentId: uuid, document, contentDigest: sha, expiresAt: at(600_000), ...facts } };
    await comeBack({ kind: 'document', documentId: uuid }, { digest: sha });
    expect(text()).toContain(document); expect(q('approval-confirm')?.dataset.phase).toBe('review');
    await act(async () => root.unmount()); root = createRoot(host);
    answers[`GET ${url}`] = { body: { documentId: uuid, document: document + ' ', contentDigest: sha, expiresAt: at(600_000), ...facts } };
    await comeBack({ kind: 'document', documentId: uuid }, { digest: sha });
    expect(text()).not.toContain('창설'); expect(q('approval-confirm-approve')).toBeNull();
  });

  it('finishes the try-out of the login once and approves nothing', async () => {
    const url = `/v1/operations/approval-login/${uuid}/finish`;
    answers[`POST ${url}`] = { body: { measurementId: uuid, clientId: 'sv-approval', authTime: 1_800_000_000, amr: ['pwd', 'otp'], passed: true, resultSha256: digest } };
    await comeBack({ kind: 'measurement', measurementId: uuid });
    expect(sent('POST', url)).toHaveLength(1);
    expect(sent('POST', url)[0]).toMatchObject({ auth: 'Bearer approval-token', body: {} });
    for (const part of [uuid, digest, 'pwd, otp', '통과했습니다', '승인 방식은 바뀌지 않았고']) expect(text()).toContain(part);
    expect(calls).toHaveLength(2);
  });
});

describe('requests of one operator in the portal', () => {
  const detail = async (over: object = {}, user = 'me') => {
    const approval = { ...await item(over), command: '["python"]', riskLevel: 'L2' as const, target: 'wsp_1' };
    await show(<ApprovalDetail approval={approval} currentUserId={user} onApprove={vi.fn()} onReject={vi.fn()}
      reviewedAction={{ approvalId, projectId: project, actionDigest: digest, runVersion: 3 }} />);
  };
  it('lets the requester go to the login after the wait, and not before', async () => {
    await detail({ notBefore: at(90_000) });
    expect(q('single-approval')?.dataset.phase).toBe('waiting');
    expect(q('single-approval-wait')?.textContent).toMatch(/^1분 (29|30|31|28)초$/);
    expect((q('single-approval-login') as HTMLButtonElement).disabled).toBe(true);
    expect(text()).toContain(MODE); expect(text()).not.toMatch(TWO);
    await act(async () => root.unmount()); root = createRoot(host);
    await detail();
    expect(q('single-approval')?.dataset.phase).toBe('ready');
    expect((q('single-approval-login') as HTMLButtonElement).disabled).toBe(false);
  });
  it('asks for one confirmation value however often the button is pressed, and sends no approval from the portal', async () => {
    await detail();
    const challenge = `/v1/projects/${project}/approvals/${approvalId}/challenge`;
    answers[`POST ${challenge}`] = { body: { approvalId, requestId, nonce, expiresAt: at(300_000), login } };
    const assign = vi.spyOn(window.location, 'assign').mockImplementation(() => undefined);
    await click(q('single-approval-login'), 3);
    expect(sent('POST', challenge)).toHaveLength(1);
    expect(assign).toHaveBeenCalledTimes(1);
    expect(String(assign.mock.calls[0][0])).toContain('client_id=sv-approval');
    expect(sent('POST', decisionUrl)).toHaveLength(0);
    expect((q('single-approval-login') as HTMLButtonElement).disabled).toBe(true);
    await act(async () => { window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true })); });
    expect((q('single-approval-login') as HTMLButtonElement).disabled).toBe(false);
    assign.mockRestore();
  });
  it('does not go to the login with a value of another request', async () => {
    await detail();
    answers[`POST /v1/projects/${project}/approvals/${approvalId}/challenge`] = { body: { approvalId, requestId: uuid, nonce, expiresAt: at(300_000), login } };
    const assign = vi.spyOn(window.location, 'assign').mockImplementation(() => undefined);
    await click(q('single-approval-login'));
    expect(assign).not.toHaveBeenCalled(); expect(q('single-approval-error')).not.toBeNull();
    assign.mockRestore();
  });
  it('records it as one person, also in the list', async () => {
    const approval = await item({ status: 'approved', operatorDecision: decision() });
    await show(<ApprovalDetail approval={approval} currentUserId="me" onApprove={vi.fn()} onReject={vi.fn()} />);
    expect(q('single-decision')?.textContent).toContain('요청한 사람과 결정한 사람이 같습니다');
    expect(text()).not.toMatch(TWO);
    answers[`GET ${reviewUrl}`] = { body: review({ status: 'approved', operatorDecision: decision() }) };
    await show(<ApprovalCenter approvals={[approval]} currentUserId="me" onApprove={vi.fn()} onReject={vi.fn()} />);
    expect(q(`approval-single-${approvalId}`)?.textContent).toBe(MODE); expect(text()).not.toMatch(TWO);
  });
  it('refuses at once without a confirmation value', async () => {
    answers[`POST ${decisionUrl}`] = { body: runRow({ status: 'rejected' }) };
    const approval = await item({ notBefore: at(60_000) }); calls = [];
    await decideApproval(approval, 'reject');
    expect(calls).toHaveLength(1); expect(calls[0].body).toEqual({ decision: 'reject', actionDigest: digest });
    await expect(decideApproval(approval, 'approve')).rejects.toThrow('승인 로그인');
  });
  it('offers the login and no votes for a Git proposal, and the apply only after the decision', async () => {
    const url = `/v1/projects/${project}/git/${uuid}`;
    answers[`GET ${url}`] = { body: git() };
    await show(<GitReview projectId={project} proposed={git() as never} />);
    expect(text()).toContain(MODE); expect(text()).not.toMatch(TWO);
    const button = (name: string) => [...host.querySelectorAll('button')].find((it) => it.textContent?.trim() === name);
    expect(button('Git 제안 승인')).toBeUndefined(); expect(button('Git 제안 적용')!.disabled).toBe(true);
    answers[`POST ${url}/votes`] = { body: git({ phase: 'rejected', operatorDecision: decision({ decision: 'reject' }) }) };
    await click(button('Git 제안 거절')!);
    expect(sent('POST', `${url}/votes`)[0].body).toEqual({ decision: 'reject', contentDigest: digest });
    await act(async () => root.unmount()); root = createRoot(host);
    answers[`GET ${url}`] = { body: git({ operatorDecision: decision() }) };
    await show(<GitReview projectId={project} proposed={git() as never} />);
    expect(button('Git 제안 적용')!.disabled).toBe(false); expect(q('single-approval')).toBeNull();
  });
  it('tells a model run that one operator approves it', async () => {
    noteApprovalMode('single-operator');
    answers[`GET /v1/projects/${project}/runs/${run}`] = { body: { runId: run, projectId: project, state: 'awaiting_approval', version: 3, attempt: 0 } };
    answers[`GET /v1/projects/${project}/approvals?runId=${run}`] = { body: { items: [runRow()], nextCursor: null } };
    await show(<ModelRunProgress projectId={project} runId={run} accountId="me" nodeName={(id) => id} />);
    expect(text()).toContain(MODE); expect(text()).not.toMatch(TWO);
  });
  it('closes the deployment record, which needs two people', async () => {
    noteApprovalMode('single-operator');
    await show(<ModelDeploymentApprovalPanel {...{ projectId: project, modelId: 'm', version: '1', canRequest: true, canApprove: true, onRecorded: vi.fn(),
      conditions: { state: 'ready', deployMissing: [], releaseMissing: [] } } as never} />);
    expect(q('deployment-single-mode')).not.toBeNull(); expect(host.querySelector('button')).toBeNull();
  });
});

describe('stopping and starting again by one operator', () => {
  const base = '/v1/operations/containment-approvals';
  const panel = async (onResult = vi.fn()) => {
    noteApprovalMode('single-operator');
    answers[`GET ${base}`] ??= { body: { items: [], truncated: false } };
    await show(<ContainmentApprovalPanel nodes={[]} nodesCurrent actor="me" preset={null} onApproval={vi.fn()} onResult={onResult} />);
    return onResult;
  };
  const result = (over: object = {}) => ({ requestId, operation: 'kill', approvalId: uuid, accepted: true, applied: true, control: control({ killSwitchActive: true, version: 2 }), ...over });
  const stop = () => {
    answers['GET /v1/operations/kill-switch'] = [{ body: control() }, { body: control({ killSwitchActive: true, version: 2 }) }];
    answers[`POST ${base}`] = { status: 201, body: containment() };
    answers[`POST ${base}/${uuid}/decision`] = { body: containment({ status: 'approved', operatorDecision: decision({ decision: 'protective' }) }) };
    answers[`GET ${base}/${uuid}`] = { body: containment({ status: 'consumed', operatorDecision: decision({ decision: 'protective' }) }) };
    answers['POST /v1/operations/kill-switch'] = { status: 202, body: result() };
  };
  it('stops with one press and says so only after reading the stop itself', async () => {
    stop();
    const onResult = await panel();
    expect(q('containment-propose')?.textContent).toContain('바로 적용'); expect(text()).not.toMatch(TWO);
    await click(q('containment-propose'), 2);
    expect(calls.filter((call) => call.method === 'POST').map((call) => call.path)).toEqual([base, `${base}/${uuid}/decision`, '/v1/operations/kill-switch']);
    expect(sent('POST', `${base}/${uuid}/decision`)[0].body).toEqual({ decision: 'protective', contentDigest: digest });
    expect(calls.at(-1)).toMatchObject({ method: 'GET' });
    expect(q('containment-status')?.textContent).toBe(`차단됨 · ${MODE}`);
    expect(onResult).toHaveBeenCalledTimes(1); expect(text()).not.toMatch(TWO);
  });
  it('keeps "noted down" apart from "applied" when the stop did not go through', async () => {
    stop();
    answers['GET /v1/operations/kill-switch'] = { body: control() };
    answers['POST /v1/operations/kill-switch'] = { status: 409, body: problem(409, 'GRAPH-0003') };
    answers[`GET ${base}/${uuid}`] = { body: containment({ status: 'approved', operatorDecision: decision({ decision: 'protective' }) }) };
    await panel();
    await click(q('containment-propose'));
    expect(q('containment-status')?.textContent).toContain('접수됨, 아직 적용되지 않음'); expect(text()).not.toContain('차단됨');
    expect(q('containment-apply-now')).not.toBeNull(); expect(q('single-approval')).toBeNull();
  });
  it('does not call it stopped when the target says otherwise', async () => {
    stop();
    answers['GET /v1/operations/kill-switch'] = { body: control() };
    await panel(); await click(q('containment-propose'));
    expect(q('containment-status')?.textContent).not.toContain('차단됨 ');
    expect(q('containment-status')?.textContent).toContain('상태가 다시 바뀌었습니다');
  });
  describe('when a stop does not go through', () => {
    const second = '33333333-3333-4333-8333-333333333333';
    /** What the server keeps, so that a repeated or a lost request does what it would really do. */
    let server: { stopped: boolean; version: number; requests: Map<string, any>; proposals: Map<string, string>; uses: Map<string, any>; applied: number };
    /** What goes wrong next: refused or unreachable before the server acts, or the answer lost after it did. */
    let trouble: { at: 'request' | 'decision' | 'use' | 'read'; how: 'refused' | 'before' | 'after' } | null;
    const view = () => control({ killSwitchActive: server.stopped, version: server.version });
    const step = (at: string, work: () => Answer): Answer => {
      const now = trouble?.at === at ? trouble.how : null;
      if (now === 'refused') return { status: 409, body: { ...problem(409, 'GRAPH-0003'), detail: '상태가 달라졌습니다' } };
      if (now === 'before') return { fail: true };
      const answer = work();
      return now === 'after' ? { fail: true } : answer;
    };
    const failed = () => q('containment-stop-failed');
    const posts = (path: string) => sent('POST', path);
    const decisionOf = (id: string) => `${base}/${id}/decision`;
    beforeEach(async () => {
      server = { stopped: false, version: 1, requests: new Map(), proposals: new Map(), uses: new Map(), applied: 0 }; trouble = null;
      answers['GET /v1/operations/kill-switch'] = () => step('read', () => ({ body: view() }));
      answers[`POST ${base}`] = (call) => step('request', () => {
        const id = server.proposals.get(call.key!) ?? [uuid, second][server.proposals.size];
        server.proposals.set(call.key!, id);
        if (!server.requests.has(id)) server.requests.set(id, containment({ approvalId: id, expectedVersion: server.version, gateVersion: server.version }));
        return { status: 201, body: server.requests.get(id) };
      });
      for (const id of [uuid, second]) {
        answers[`GET ${base}/${id}`] = () => step('read', () => ({ body: server.requests.get(id) }));
        answers[`POST ${decisionOf(id)}`] = () => step('decision', () => {
          if (server.requests.get(id).status !== 'pending') return { status: 403, body: problem(403, 'AUTH-0063') };
          server.requests.set(id, { ...server.requests.get(id), status: 'approved', operatorDecision: decision({ decision: 'protective' }) });
          return { body: server.requests.get(id) };
        });
      }
      answers['POST /v1/operations/kill-switch'] = (call) => step('use', () => {
        const { approvalId: id, expectedVersion } = call.body;
        if (!server.uses.has(call.key!)) {
          if (expectedVersion !== server.version || server.requests.get(id).status !== 'approved') return { status: 409, body: problem(409, 'GRAPH-0003') };
          server.stopped = true; server.version += 1; server.applied += 1;
          server.requests.set(id, { ...server.requests.get(id), status: 'consumed' });
          server.uses.set(call.key!, result({ approvalId: id, control: view() }));
        }
        return { status: 202, body: server.uses.get(call.key!) };
      });
    });

    it.each(['request', 'decision', 'use'] as const)('says that nothing was stopped, and why, when the %s is refused', async (at) => {
      trouble = { at, how: 'refused' };
      const onResult = await panel();
      await click(q('containment-propose'));
      expect(failed()!.getAttribute('role')).toBe('alert');
      expect(q('containment-stop-failed-title')!.textContent).toBe('차단되지 않았습니다');
      expect(q('containment-stop-failed-reason')!.textContent).toContain('상태가 달라졌습니다 (GRAPH-0003)');
      expect(text()).not.toContain('차단됨'); expect(onResult).not.toHaveBeenCalled();
      trouble = null;
      await click(q('containment-stop-retry'));
      expect(failed()).toBeNull(); expect(q('containment-status')!.textContent).toBe(`차단됨 · ${MODE}`);
      expect(server).toMatchObject({ stopped: true, applied: 1 }); expect(server.requests.size).toBe(1);
    });

    it.each([['request', 'before'], ['request', 'after'], ['decision', 'before'], ['use', 'before'], ['use', 'after']] as const)(
      'stops once when the %s is lost %s the server acted and the button is pressed again', async (at, how) => {
        trouble = { at, how };
        await panel();
        await click(q('containment-propose'));
        const unsure = at === 'use';
        expect(failed()!.dataset.uncertain).toBe(String(unsure)); expect(text()).not.toContain('차단됨');
        if (how === 'before') {
          expect(q('containment-stop-failed-title')!.textContent).toBe(unsure ? '차단됐는지 확인하지 못했습니다' : '차단되지 않았습니다');
        }
        expect(q('containment-stop-failed-reason')!.textContent).toBe('이유: 서버의 답을 받지 못했습니다.');
        trouble = null;
        await click(q(at === 'use' ? 'containment-stop-retry' : 'containment-propose'));
        expect(failed()).toBeNull(); expect(q('containment-status')!.textContent).toBe(`차단됨 · ${MODE}`);
        expect(server.applied).toBe(1); expect(server.requests.size).toBe(1);
        for (const path of [base, decisionOf(uuid), '/v1/operations/kill-switch']) expect(new Set(posts(path).map((call) => call.key)).size, path).toBe(1);
      });

    it('goes on by itself when only the answer about the decision was lost', async () => {
      trouble = { at: 'decision', how: 'after' };
      await panel();
      await click(q('containment-propose'));
      expect(q('containment-status')!.textContent).toBe(`차단됨 · ${MODE}`); expect(failed()).toBeNull();
      expect(posts(decisionOf(uuid))).toHaveLength(1); expect(server.applied).toBe(1);
    });

    it('uses a new key for a new press, and never shows the earlier stop as its result', async () => {
      await panel();
      await click(q('containment-propose'));
      expect(q('containment-status')!.textContent).toContain('차단됨');
      Object.assign(server, { stopped: false, version: 3 });
      trouble = { at: 'request', how: 'refused' };
      await click(q('containment-propose'));
      expect(text()).not.toContain('차단됨'); expect(q('containment-stop-failed-title')!.textContent).toBe('차단되지 않았습니다');
      trouble = null;
      await click(q('containment-stop-retry'));
      const keys = [uuid, second].map((id) => posts(decisionOf(id)).map((call) => call.key));
      expect(keys).toEqual([[`containment_protect_${uuid}`], [`containment_protect_${second}`]]);
      expect(new Set(posts('/v1/operations/kill-switch').map((call) => call.key)).size).toBe(2); expect(server.applied).toBe(2);
    });

    it('makes a new request when the one it had can no longer be used', async () => {
      trouble = { at: 'decision', how: 'refused' };
      await panel();
      await click(q('containment-propose'));
      trouble = null; server.version = 5;
      await click(q('containment-stop-retry'));
      expect(server.requests.size).toBe(2); expect(server.applied).toBe(1);
      expect(q('containment-approval-id')!.textContent).toBe(second); expect(q('containment-status')!.textContent).toContain('차단됨');
    });

    it('keeps the outcome open while it cannot be read', async () => {
      trouble = { at: 'use', how: 'after' };
      await panel();
      await click(q('containment-propose'));
      expect(q('containment-status')!.textContent).toContain('적용됐는지 확인하지 못했습니다'); expect(q('containment-apply-now')).toBeNull();
      expect(q('containment-stop-already')!.textContent).toContain('지금은 차단 상태');
      trouble = { at: 'read', how: 'before' };
      await click(q('containment-stop-retry'));
      expect(failed()!.dataset.uncertain).toBe('true'); expect(q('containment-stop-failed-title')!.textContent).toBe('차단됐는지 확인하지 못했습니다');
    });

    it('does not call the devices free when an earlier stop still holds', async () => {
      server.stopped = true; trouble = { at: 'decision', how: 'refused' };
      await panel();
      await click(q('containment-propose'));
      expect(q('containment-stop-failed-title')!.textContent).toBe('이번 요청은 적용되지 않았습니다');
      expect(q('containment-stop-already')).not.toBeNull();
    });

    it('makes a new request with the next press once the lost one was seen as used', async () => {
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
      try {
        trouble = { at: 'use', how: 'after' };
        await panel();
        await click(q('containment-propose'));
        expect(failed()).not.toBeNull();
        trouble = null;
        await act(async () => { vi.advanceTimersByTime(APPROVAL_POLL_MS); }); await settle();
        expect(failed()).toBeNull(); expect(q('containment-status')!.textContent).toBe(`차단됨 · ${MODE}`);
        Object.assign(server, { stopped: false, version: 3 });
        await click(q('containment-propose'));
        expect(server).toMatchObject({ applied: 2, stopped: true }); expect(server.requests.size).toBe(2);
        expect(q('containment-approval-id')!.textContent).toBe(second);
      } finally { vi.useRealTimers(); }
    });

    it('claims neither outcome while it waits for the server', async () => {
      let answer: () => void = () => undefined;
      const real = vi.mocked(fetch).getMockImplementation()!;
      vi.mocked(fetch).mockImplementation(async (url: any, init: any) => {
        if (String(url).endsWith('/decision')) await new Promise<void>((done) => { answer = done; });
        return real(url, init);
      });
      await panel();
      await click(q('containment-propose'));
      expect(q('containment-stopping')!.textContent).toContain('적용 여부를 확인하는 중'); expect(text()).not.toMatch(/차단됨|차단되지 않았습니다/);
      await act(async () => answer()); await settle();
      expect(q('containment-stopping')).toBeNull(); expect(q('containment-status')!.textContent).toContain('차단됨');
    });

    it('sends a key when a request is turned down', async () => {
      trouble = { at: 'decision', how: 'refused' };
      await panel();
      await click(q('containment-propose'));
      answers[`POST ${decisionOf(uuid)}`] = { body: containment({ status: 'rejected', operatorDecision: decision({ decision: 'reject' }) }) };
      await click(q('containment-single-reject'));
      expect(posts(decisionOf(uuid)).at(-1)).toMatchObject({ key: `single_refuse_${uuid}`, body: { decision: 'reject', contentDigest: digest } });
      expect(q('containment-status')!.textContent).toContain('거절됨');
    });
  });
  it('makes starting again wait, and never applies it from the request', async () => {
    answers['GET /v1/operations/kill-switch'] = { body: control({ killSwitchActive: true }) };
    answers[`POST ${base}`] = { status: 201, body: containment({ operation: 'clear', risk: 'high', notBefore: at(600_000), expiresAt: at(1_200_000) }) };
    await panel();
    const select = q('containment-operation') as HTMLSelectElement;
    await act(async () => { select.value = 'clear'; select.dispatchEvent(new Event('change', { bubbles: true })); });
    expect(q('containment-propose')?.textContent).toContain('승인 요청');
    await click(q('containment-propose'));
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(1);
    expect(q('single-approval')?.dataset.phase).toBe('waiting'); expect(q('containment-apply-now')).toBeNull();
    expect(text()).not.toMatch(TWO);
  });
  it('opens the approved request again after the next login and carries it out with a press', async () => {
    sessionStorage.setItem(APPROVED_CONTAINMENT_KEY, uuid);
    answers['GET /v1/operations/kill-switch'] = { body: control({ killSwitchActive: true }) };
    answers[`GET ${base}/${uuid}`] = { body: containment({ operation: 'clear', risk: 'high', status: 'approved', operatorDecision: decision() }) };
    await panel();
    expect(q('containment-status')?.textContent).toContain('승인됨, 아직 적용되지 않음');
    expect(q('containment-execute')).not.toBeNull(); expect(calls.some((call) => call.method === 'POST')).toBe(false);
    expect(sessionStorage.getItem(APPROVED_CONTAINMENT_KEY)).toBeNull();
  });
  it('refuses a start that is called a stop, and one person on a request of two', () => {
    expect(isContainmentApproval(containment())).toBe(true);
    expect(isContainmentApproval(containment({ operation: 'clear' }))).toBe(false);
    expect(isContainmentApproval(containment({ risk: 'high' }))).toBe(false);
    expect(isContainmentApproval(containment({ approvalMode: 'independent-two' }))).toBe(false);
    expect(isContainmentApproval(containment({ approvalMode: undefined }))).toBe(false);
  });
});

describe('the approval mode and the try-out', () => {
  it('shows the mode and starts the try-out in the mode of two without asking for an approval', async () => {
    answers['GET /v1/operations/approval-mode'] = { body: { approvalMode: 'independent-two', approvalModeVersion: 0, changedAt: null } };
    answers['POST /v1/operations/approval-login'] = { body: { measurementId: uuid, expiresAt: at(300_000), login } };
    const leave = vi.fn(async () => undefined);
    await show(<ApprovalModePanel actor="me" onLeave={leave} />);
    expect(calls).toHaveLength(0);
    await click(q('approval-mode-read'));
    expect(q('approval-mode-text')?.textContent).toContain('두 사람 승인'); expect(q('single-documents')).toBeNull();
    await click(q('login-check-start'));
    expect(leave).toHaveBeenCalledWith({ target: { kind: 'measurement', measurementId: uuid } }, expect.objectContaining({ nonce }));
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(1);
  });
  it('opens a document with its text and its wait', async () => {
    noteApprovalMode('single-operator');
    const document = '{"purpose":"창설"}';
    const sha = Buffer.from(await webcrypto.subtle.digest('SHA-256', new TextEncoder().encode(document))).toString('hex');
    const { requiredApprovals: _none, ...facts } = single({ risk: 'high', notBefore: at(600_000) });
    answers[`GET /v1/operations/single-documents/${uuid}`] = { body: { documentId: uuid, document, contentDigest: sha, expiresAt: at(900_000), ...facts } };
    await show(<ApprovalModePanel actor="me" />);
    const input = q('single-document-id') as HTMLInputElement;
    await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, uuid); input.dispatchEvent(new Event('input', { bubbles: true })); });
    await click(q('single-document-open'));
    expect(text()).toContain(document); expect(q('single-approval')?.dataset.phase).toBe('waiting'); expect(text()).not.toMatch(TWO);
    expect(q('use-proof-save')).toBeNull();
  });
  it('saves the proof of a used issuance plan in the one form the signing tool reads, and only for that plan', async () => {
    noteApprovalMode('single-operator');
    const document = '{"purpose":"발급"}';
    const sha = Buffer.from(await webcrypto.subtle.digest('SHA-256', new TextEncoder().encode(document))).toString('hex');
    const { requiredApprovals: _none, ...facts } = single({ risk: 'high', operatorDecision: decision() });
    const url = `/v1/operations/single-documents/${uuid}`;
    const signature = 'A'.repeat(86) + '==';
    const receipt = { requestId, planSha256: sha, approvalModeVersion: 1, items: { node1: 'b', CP: 'a' } };
    answers[`GET ${url}`] = { body: { documentId: uuid, document, contentDigest: sha, expiresAt: at(900_000), ...facts } };
    answers[`GET ${url}/use-receipt`] = [
      { status: 403, body: problem(403, 'AUTH-0032') }, { body: { receipt: { ...receipt, planSha256: digest }, productSignature: signature } },
      { body: { receipt, productSignature: signature } },
    ];
    const saved: Blob[] = []; const names: string[] = [];
    const create = vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => { saved.push(blob as Blob); return 'blob:proof'; });
    const press = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { names.push(this.download); });
    await show(<ApprovalModePanel actor="me" />);
    const input = q('single-document-id') as HTMLInputElement;
    await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, uuid); input.dispatchEvent(new Event('input', { bubbles: true })); });
    await click(q('single-document-open'));
    await click(q('use-proof-save')); expect(text()).toContain('export-issuance를 마쳤는지'); expect(saved).toHaveLength(0);
    await click(q('use-proof-save')); expect(text()).toContain('이 문서의 것이 아니어서'); expect(saved).toHaveLength(0);
    await click(q('use-proof-save'));
    expect(names).toEqual(['proof.json']);
    expect(await saved[0].text()).toBe(`{"productSignature":"${signature}","receipt":{"approvalModeVersion":1,"items":{"CP":"a","node1":"b"},"planSha256":"${sha}","requestId":"${requestId}"}}`);
    create.mockRestore(); press.mockRestore();
  });
  it('says that blocking is applied at once, and marks its button as dangerous only then', async () => {
    answers['GET /v1/operations/kill-switch'] = { body: control() };
    answers['GET /v1/operations/containment-approvals'] = { body: { items: [], truncated: false } };
    noteApprovalMode('single-operator');
    await show(<ContainmentApprovalPanel nodes={[]} nodesCurrent actor="me" preset={null} onApproval={vi.fn()} onResult={vi.fn()} />);
    const one = q('containment-propose')!.className + q('containment-propose')!.getAttribute('style');
    expect(text()).toContain('1. 바로 적용 또는 승인 요청');
    await act(async () => noteApprovalMode('independent-two'));
    expect(text()).toContain('1. 승인 요청');
    expect(q('containment-propose')!.className + q('containment-propose')!.getAttribute('style')).not.toBe(one);
  });
});
