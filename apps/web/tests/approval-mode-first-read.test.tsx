// @vitest-environment happy-dom
(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApprovalItem } from '../src/contracts/types';
import { App } from '../src/app/App';
import { ApprovalDetail } from '../src/features/approvals/ApprovalDetail';
import { ApprovalModeNotice } from '../src/features/approvals/ApprovalModeNotice';
import { ApprovalModePanel } from '../src/features/admin/ApprovalModePanel';
import { ContainmentApprovalPanel } from '../src/features/admin/ContainmentApprovalPanel';
import { DesktopShell } from '../src/features/desktop/DesktopShell';
import { GitReview } from '../src/features/editor/GitReview';
import { ModelDeploymentApprovalPanel } from '../src/features/mlops/ModelDeploymentApprovalPanel';
import { ModelRunPanel } from '../src/features/modelRuns/ModelRunPanel';
import * as session from '../src/features/auth/session';
import { DeveloperStudio } from '../src/features/studio/DeveloperStudio';
import { noteApprovalMode, readApprovalMode, watchApprovalMode } from '../src/shared/api/approvalMode';
import { ApiError, apiClient, clearAuthToken, setAuthToken } from '../src/shared/api/client';
import { formatDeploymentApprovalError } from '../src/shared/api/modelRegistryObservation';
import { prepareAgainText } from '../src/shared/api/modelRuns';
import { doubtServerClock } from '../src/shared/api/serverClock';

const MODE = '/v1/operations/approval-mode';
const project = 'prj_' + 'A'.repeat(26);
const uuid = '22222222-2222-4222-8222-222222222222';
const digest = 'a'.repeat(64);
const GUESS = /두 사람|두 명|2명|2인|2표|\d\s*\/\s*2(?!\d)|다른 승인자|(?<!요청)한 사람|운영자 한|운영자의 승인/;
type Reply = () => Response | Promise<Response>;
const json = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', date: new Date().toUTCString() } });
const mode = (approvalMode: string): Reply => () => json(200, { approvalMode, approvalModeVersion: 1, changedAt: null });
const refused = (status: number, code: string): Reply => () => json(status, { type: 'about:blank', title: 'refused', status, code, category: code.split('-')[0],
  detail: '', retryable: true, traceId: '0'.repeat(32), causeRef: null, evidenceId: null });
const down: Reply = () => { throw new TypeError('Failed to fetch'); };
const silent: Reply = () => new Promise<Response>(() => undefined);

let host: HTMLDivElement; let root: Root; let stop: (() => void) | undefined;
let reply: Reply; let reads: AbortSignal[]; let other: Record<string, unknown>; let created: Record<string, unknown>;
const q = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
const button = (name: string) => [...host.querySelectorAll('button')].find((it) => it.textContent?.trim() === name)!;
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const show = async (node: React.ReactNode) => { await act(async () => root.render(<><ApprovalModeNotice />{node}</>)); await pass(0); };
const type = (id: string, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(q(id), value); q(id)!.dispatchEvent(new Event('input', { bubbles: true }));
});
const press = async (id: string) => { await act(async () => q(id)!.click()); await pass(0); };
const watch = async () => { await act(async () => { stop = watchApprovalMode(); }); await pass(0); };
/** Otherwise the time left, and not the mode, would keep the buttons off. */
const knowTheTime = async () => { other['/time'] = {}; doubtServerClock(); await apiClient('/time', { asksTime: true }); };

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, 'random').mockReturnValue(0);
  reads = []; other = {}; created = {}; reply = mode('independent-two');
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    if (String(url) === MODE) { reads.push(init.signal!); return reply(); }
    if (init.method === 'POST' && created[String(url)]) return json(201, created[String(url)]);
    const body = other[String(url)];
    return body ? json(200, body) : refused(404, 'RES-0004')();
  }));
  setAuthToken('portal-token');
  host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => {
  await act(async () => { stop?.(); stop = undefined; root.unmount(); });
  host.remove(); noteApprovalMode(null); setAuthToken(null);
  vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers();
});

describe('the first read of the approval mode', () => {
  it.each([
    ['no mode on the server', refused(503, 'AUTH-0031'), '서버가 지금 답하지 못했습니다. (AUTH-0031) 잠시 뒤 저절로 다시 읽습니다.'],
    ['a busy server', refused(503, 'RES-0007'), '서버가 지금 답하지 못했습니다. (RES-0007)'],
    ['no right to see it', refused(403, 'AUTH-0030'), '볼 수 없다고 서버가 답했습니다. (AUTH-0030)'],
    ['no connection', down, '서버에 연결하지 못했습니다.'],
    ['an answer of another shape', () => json(200, { approvalMode: 'anything' }), '약속한 형식과 다릅니다.'],
  ] as [string, Reply, string][])('says at once why it failed: %s', async (_name, answer, words) => {
    reply = answer;
    await show(null); await watch();
    expect(q('approval-mode-failure')?.getAttribute('role')).toBe('alert');
    expect(q('approval-mode-failure')?.textContent).toContain(words);
    expect(q('approval-mode-retry')?.textContent).toBe('다시 시도');
  });

  it('reads again after 2, 5 and 15 seconds and then once a minute', async () => {
    reply = down;
    await show(null); await watch();
    const counts = [reads.length];
    for (const ms of [1_999, 1, 4_999, 1, 14_999, 1, 59_999, 1, 59_999, 1]) { await pass(ms); counts.push(reads.length); }
    expect(counts).toEqual([1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6]);
  });

  it('gives up a silent server after ten seconds, without a second read beside the first', async () => {
    reply = silent;
    await show(<ApprovalModePanel actor="me" />); await watch();
    expect(q('approval-mode-notice')).toBeNull();
    await pass(1_000);
    expect(q('approval-mode-notice')?.textContent).toContain('승인 방식을 읽고 있습니다.'); expect(q('approval-mode-retry')).toBeNull();
    await act(async () => { q('approval-mode-read')!.click(); void readApprovalMode().catch(() => undefined); });
    expect(reads).toHaveLength(1);
    await pass(9_000);
    expect(reads[0].aborted).toBe(true); expect(reads).toHaveLength(1);
    expect(q('approval-mode-failure')?.textContent).toContain('10초 안에 답하지 않았습니다.');
    expect(q('approval-mode-hold')?.textContent).toContain('10초 안에 답하지 않았습니다.'); expect(q('approval-mode-error')).toBeNull();
  });

  it('reads at once on "다시 시도" and takes the notice away', async () => {
    reply = down;
    await show(<ApprovalModePanel actor="me" />); await watch();
    expect(q('approval-mode-panel')?.dataset.mode).toBe('unknown'); expect(q('single-document-id')).toBeNull();
    reply = mode('single-operator');
    await act(async () => { const retry = q('approval-mode-retry')!; retry.click(); retry.click(); }); await pass(0);
    expect(reads).toHaveLength(2);
    expect(q('approval-mode-notice')).toBeNull(); expect(q('single-document-id')).not.toBeNull();
  });

  it('is shown by the portal itself right after the login', async () => {
    reply = refused(503, 'AUTH-0031');
    vi.spyOn(session, 'hasLoginCallback').mockReturnValue(true);
    vi.spyOn(session, 'completeLogin').mockResolvedValue({ token: 'portal-token', user: { id: 'usr_1', name: 'Operator', role: 'developer', tenantId: 'ten_1' },
      expiresAt: Math.floor(Date.now() / 1000) + 1800, isStepUp: false });
    await act(async () => root.render(<App />)); await pass(0);
    expect(reads).toHaveLength(1); expect(q('approval-mode-failure')?.textContent).toContain('AUTH-0031');
    reply = mode('independent-two');
    await act(async () => q('approval-mode-retry')!.click()); await pass(0);
    expect(reads).toHaveLength(2); expect(q('approval-mode-notice')).toBeNull();
  });

  it('goes on for one watcher when another stops, even twice', async () => {
    reply = down;
    await show(null); await watch();
    await act(async () => { const second = watchApprovalMode(); second(); second(); });
    expect(q('approval-mode-failure')).not.toBeNull();
    reply = mode('independent-two');
    await pass(2_000);
    expect(q('approval-mode-notice')).toBeNull();
  });

  it('says why beside the button too, where the Web Desktop has no notice above its windows', async () => {
    reply = refused(503, 'AUTH-0031');
    localStorage.removeItem('saintvision_desktop_windows');
    await watch();
    await act(async () => root.render(<DesktopShell {...{ projectId: project, nodes: [], runs: [], approvals: [], workspaces: [], currentReviewerId: 'me', onApprove: vi.fn(), onReject: vi.fn(),
      onChangeUser: vi.fn(), onSwitchToPortalView: vi.fn(), currentTheme: 'dark', onToggleTheme: vi.fn() } as never} />)); await pass(0);
    await act(async () => [...host.querySelectorAll('button')].find((it) => it.getAttribute('aria-label')?.startsWith('실행 또는 활성화: 보안'))!.click()); await pass(0);
    expect(q('approval-mode-hold')?.textContent).toContain('AUTH-0031');
    reply = mode('independent-two');
    await press('approval-mode-hold-retry');
    expect(q('approval-mode-hold')).toBeNull(); expect(q('approval-mode-panel')?.dataset.mode).toBe('independent-two');
  });

  it('keeps a mode that was read when a later read fails', async () => {
    await show(<ApprovalModePanel actor="me" />); await watch();
    reply = down;
    await pass(60_000);
    expect(reads).toHaveLength(2);
    expect(q('approval-mode-panel')?.dataset.mode).toBe('independent-two'); expect(q('approval-mode-notice')).toBeNull();
    await pass(59_999); expect(reads).toHaveLength(2);
    await press('approval-mode-read');
    expect(q('approval-mode-error')?.textContent).toBe('승인 방식을 읽지 못했습니다. 서버에 연결하지 못했습니다.');
  });

  it('stops at logout, and an answer that comes later is not used', async () => {
    let answer!: (value: Response) => void;
    reply = () => new Promise<Response>((done) => { answer = done; });
    await show(<ApprovalModePanel actor="me" />); await watch();
    await act(async () => { clearAuthToken(); stop!(); stop = undefined; });
    expect(reads[0].aborted).toBe(true);
    await act(async () => answer(await mode('single-operator')())); await pass(120_000);
    expect(reads).toHaveLength(1); expect(q('approval-mode-panel')?.dataset.mode).toBe('unknown');
  });
});

describe('while the approval mode is not read', () => {
  const git = (over: object = {}) => ({ operationId: uuid, projectId: project, runId: 'run_' + 'B'.repeat(26), phase: 'pending', contentDigest: digest,
    expiresAt: new Date(Date.now() + 600_000).toISOString(), votes: [], result: null, requiredApprovals: 2,
    proposal: { operationId: uuid, projectId: project, runId: 'run_' + 'B'.repeat(26), requesterId: 'other', mode: 'push', repository: 'repo', branch: 'main',
      commit: 'd'.repeat(40), checkoutId: 'chk', expectedRevision: 1, snapshotSha256: digest },
    snapshot: { files: [{ path: 'a.py', sizeBytes: 1, sha256: digest, dataBase64: btoa('print(1)') }] }, ...over });
  const facts = () => ({ approvalMode: 'single-operator', approvalModeVersion: 1, requestId: '11111111-1111-4111-8111-111111111111', risk: 'normal',
    notBefore: new Date(Date.now() - 60_000).toISOString(), operatorDecision: null, requiredApprovals: 1 });

  it('keeps the Git approval off and leaves the refusal on, until the mode is there', async () => {
    reply = down;
    other[`/v1/projects/${project}/git/${uuid}`] = git();
    await watch(); await show(<GitReview projectId={project} proposed={git() as never} />);
    expect(button('Git 제안 승인').disabled).toBe(true); expect(button('Git 제안 거절').disabled).toBe(false);
    expect(q('approval-mode-hold')).not.toBeNull();
    reply = mode('independent-two');
    await pass(2_000);
    expect(button('Git 제안 승인').disabled).toBe(false); expect(q('approval-mode-hold')).toBeNull();
  });

  it('keeps the way to the separate login off', async () => {
    reply = down;
    other[`/v1/projects/${project}/git/${uuid}`] = git(facts());
    await knowTheTime();
    await watch(); await show(<GitReview projectId={project} proposed={git(facts()) as never} />);
    expect(q('single-approval')?.dataset.phase).toBe('ready'); expect((q('single-approval-login') as HTMLButtonElement).disabled).toBe(true);
    reply = mode('single-operator');
    await pass(2_000);
    expect((q('single-approval-login') as HTMLButtonElement).disabled).toBe(false);
  });

  it('keeps a reviewed execution approval off', async () => {
    const reviewed = { actionDigest: digest } as never;
    const item = { id: 'apr_1', runId: 'run_1', status: 'pending', riskLevel: 'L1', command: 'python train.py', requestedBy: 'other', requiredApprovals: 2, votesObserved: true,
      expiresAt: new Date(Date.now() + 600_000).toISOString(), actionDigest: digest, policyReason: 'v1' } as unknown as ApprovalItem;
    await knowTheTime();
    reply = down;
    await watch(); await show(<ApprovalDetail approval={item} currentUserId="me" reviewedAction={reviewed} onApprove={vi.fn()} onReject={vi.fn()} />);
    expect(button('승인 확정').disabled).toBe(true); expect((q('approval-reject-button') as HTMLButtonElement).disabled).toBe(false);
    expect(q('approval-mode-hold')).not.toBeNull();
    reply = mode('independent-two');
    await pass(2_000);
    expect(button('승인 확정').disabled).toBe(false); expect(q('approval-mode-hold')).toBeNull();
  });

  it('keeps the approval of an operation off and its refusal on', async () => {
    const url = `/v1/operations/containment-approvals/${uuid}`; const nonce = 'e'.repeat(64);
    other['/v1/operations/kill-switch'] = { nodeId: null, version: 3, killSwitchActive: false, nodeStatus: null, activeLeases: 0, pendingDeliveries: 0, unsettledRuns: 0, settled: true };
    other['/v1/operations/containment-approvals'] = { items: [], truncated: false };
    other[url] = { approvalId: uuid, operation: 'kill', nodeId: null, expectedVersion: 3, gateVersion: 3, reasonCode: 'maintenance', contentDigest: digest, status: 'pending',
      expiresAt: new Date(Date.now() + 240_000).toISOString(), requiredApprovals: 2 };
    other[`${url}/challenge`] = { nonce, contentDigest: digest };
    reply = down;
    await watch(); await show(<ContainmentApprovalPanel nodes={[]} nodesCurrent actor="me" preset={null} onApproval={vi.fn()} onResult={vi.fn()} />);
    await type('containment-lookup-id', uuid); await press('containment-lookup'); await press('containment-challenge');
    expect((q('containment-approve') as HTMLButtonElement).disabled).toBe(true); expect((q('containment-reject') as HTMLButtonElement).disabled).toBe(false);
    reply = mode('independent-two');
    await pass(2_000);
    expect((q('containment-approve') as HTMLButtonElement).disabled).toBe(false);
  });

  it('keeps the vote for a deployment off, and says nowhere that two people approve it', async () => {
    const approvalId = 'apv_' + '1'.repeat(26); const until = Date.now() + 299_000;
    other[`/v1/projects/prj_01/models/mdl_01/versions/1.0.0/deployment-approvals/${approvalId}`] = { purpose: 'model-deployment-v1', tenantId: uuid, projectId: 'prj_01', modelId: 'mdl_01',
      modelVersionId: 'mdv_01', version: '1.0.0', contentSha256: digest, environment: 'pilot', approvalId, recoveryEpoch: uuid, expiresAt: new Date(until).toISOString(),
      serverTime: new Date(Date.now()).toISOString(), remainingMs: 299_000, isRequester: false, hasVoted: false, approvalDigest: 'b'.repeat(64), voteCount: 0 };
    reply = down;
    await watch(); await show(<ModelDeploymentApprovalPanel {...{ projectId: 'prj_01', modelId: 'mdl_01', version: '1.0.0', canRequest: true, canApprove: true, onRecorded: vi.fn(),
      conditions: { state: 'ready', deployMissing: [], releaseMissing: [] } } as never} />);
    expect(q('deployment-approval-workflow')).not.toBeNull(); expect(host.textContent).not.toMatch(GUESS);
    await type('input-deploy-approval-id', approvalId);
    await act(async () => q('deploy-step2-load-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))); await pass(0);
    expect((q('btn-vote-deployment-approval') as HTMLButtonElement).disabled).toBe(true);
    expect(q('deploy-approval-status')?.textContent).toContain('현재 모인 표 0.'); expect(host.textContent).not.toMatch(GUESS);
    reply = mode('independent-two');
    await pass(2_000);
    expect((q('btn-vote-deployment-approval') as HTMLButtonElement).disabled).toBe(false);
    expect(q('deployment-approval-workflow')?.textContent).toContain('요청자와 다른 승인자 2명의 승인'); expect(q('deploy-approval-vote-count')?.textContent).toBe('모인 표: 0 / 2');
  });

  it.each([['the one who asked', { isRequester: true }, 'deploy-approval-requester-self-notice'], ['one who voted', { hasVoted: true, voteCount: 1 }, 'deploy-approval-voted-notice']] as const)(
    'does not tell %s that two people approve the deployment', async (_name, over, notice) => {
      const approvalId = 'apv_' + '1'.repeat(26);
      const answer = { purpose: 'model-deployment-v1', tenantId: uuid, projectId: 'prj_01', modelId: 'mdl_01', modelVersionId: 'mdv_01', version: '1.0.0', contentSha256: digest,
        environment: 'lab', approvalId, recoveryEpoch: uuid, expiresAt: new Date(Date.now() + 299_000).toISOString(), serverTime: new Date(Date.now()).toISOString(),
        remainingMs: 299_000, isRequester: false, hasVoted: false, approvalDigest: 'b'.repeat(64), voteCount: 0, ...over };
      const url = '/v1/projects/prj_01/models/mdl_01/versions/1.0.0/deployment-approvals';
      other[`${url}/${approvalId}`] = answer; created[url] = answer;
      reply = down;
      await watch(); await show(<ModelDeploymentApprovalPanel {...{ projectId: 'prj_01', modelId: 'mdl_01', version: '1.0.0', canRequest: true, canApprove: true, onRecorded: vi.fn(),
        conditions: { state: 'ready', deployMissing: [], releaseMissing: [] } } as never} />);
      const submit = async (id: string) => { await act(async () => q(id)!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))); await pass(0); };
      if ('isRequester' in over) { await type('input-deploy-content-sha256', digest); await submit('deploy-step1-request-form'); }
      else { await type('input-deploy-approval-id', approvalId); await submit('deploy-step2-load-form'); }
      expect(q(notice)).not.toBeNull(); expect(q('deploy-approval-status')).not.toBeNull(); expect(host.textContent).not.toMatch(GUESS);
      const refusal = (phase: 'vote' | 'record') => formatDeploymentApprovalError(new ApiError({ type: 'about:blank', title: 'x', status: 409, code: 'GRAPH-0002', category: 'GRAPH', detail: '',
        retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null }), phase);
      expect(refusal('vote') + refusal('record')).not.toMatch(GUESS);
      reply = mode('independent-two');
      await pass(2_000);
      expect(q(notice)?.textContent).toMatch(GUESS); expect(refusal('vote')).toContain('2표가'); expect(refusal('record')).toContain('서로 다른 2인의 승인이');
    });

  it('says in the Studio how many approve a start only when that is known', async () => {
    reply = down;
    await watch();
    await show(<DeveloperStudio project={{ id: project, name: 'Start', createdAt: '2026-12-30T00:00:00Z' } as never} nodes={[]} runs={[]} initialStep={3}
      currentUser={{ id: 'me', name: 'Me', role: 'requester', tenantId: uuid } as never} />);
    expect(q('studio-start-approval-notice')?.textContent).toContain('요청 뒤 승인과'); expect(q('studio-start-approval-notice')?.textContent).not.toMatch(GUESS);
    reply = mode('single-operator');
    await pass(2_000);
    expect(q('studio-start-approval-notice')?.textContent).toContain('운영자의 승인과');
  });

  it('says nowhere how many people approve, and still lets a stop be asked for', async () => {
    reply = down;
    other['/v1/operations/kill-switch'] = { nodeId: null, version: 1, killSwitchActive: false, nodeStatus: null, activeLeases: 0, pendingDeliveries: 0, unsettledRuns: 0, settled: true };
    other['/v1/operations/containment-approvals'] = { items: [], truncated: false };
    await watch();
    await show(<><ContainmentApprovalPanel nodes={[]} nodesCurrent actor="me" preset={null} onApproval={vi.fn()} onResult={vi.fn()} /><ModelRunPanel projectId={project} /></>);
    expect(host.textContent).not.toMatch(GUESS); expect(prepareAgainText(undefined)).not.toMatch(GUESS);
    expect(q('containment-propose')?.textContent).toContain('승인 요청'); expect((q('containment-propose') as HTMLButtonElement).disabled).toBe(false);
    reply = mode('independent-two');
    await pass(2_000);
    expect(host.textContent).toContain('요청한 사람을 뺀 두 명이'); expect(host.textContent).toContain('요청한 사람이 아닌 두 사람이 승인하고');
  });
});
