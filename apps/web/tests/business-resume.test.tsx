// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ResumeProgress } from '@/features/runs/ResumeProgress';
import { ResumeSource } from '@/features/runs/ResumeSource';
import * as client from '@/shared/api/client';
import { setSessionOwner } from '@/shared/api/sessionOwner';
import { releaseUnboundLock } from '@/shared/api/businessResume';
import { createWorkspaceResumeOperation, isSameResume, submitWorkspaceResume } from '@/shared/api/workspaceResume';

const RUN = 'run_1';
const input = { projectId: 'prj_1', runId: RUN, runVersion: 8, sourceAttempt: 2 };
const checkpoint = { sequence: 3, stepId: 'live-3', sha256: 'a'.repeat(64), uncollectedExcluded: true };
const refusal = (status: number, code: string) => new client.ApiError({
  type: 'about:blank', title: 'refused', status, code, category: 'test', detail: 'server detail',
  retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null,
} as any);

/** Answers like the server for one stopped business attempt and records every request that writes. */
let writes: { method: string; path: string; key?: string; body: any }[];
let cursor: any;
let previous: any;
let answer: ((method: string, path: string) => unknown) | null;
const source = () => ({
  resumeId: 'res_1', run: { runId: RUN, state: 'recovering' }, businessRun: true, bindingId: 'bnd_1', liveCheckpoint: checkpoint,
  approval: { approvalId: 'apr_1', status: 'dispatched' },
  workload: { projectId: 'prj_1', workspaceId: 'wsp_1', command: ['x'], workspaceResume: { stepId: 'second', sourceAttempt: 1 } },
});

const signIn = (id: string, tenantId = 'ten_1') => setSessionOwner({ id, tenantId });
beforeEach(() => {
  sessionStorage.clear();
  signIn('usr_a');
  writes = [];
  answer = null;
  cursor = { runId: RUN, version: 8, attempt: 2, sourceResumeId: 'res_1', preparedResumeId: null };
  previous = { bindingId: 'bnd_1', projectId: 'prj_1', runId: RUN, resumeId: 'res_1', releasedAt: null, releaseAllowed: true, approval: { status: 'approved' } };
  vi.spyOn(client, 'apiClient').mockImplementation(async (path: string, init: any = {}) => {
    const method = init.method ?? 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    if (method !== 'GET') writes.push({ method, path, key: init.idempotencyKey, body });
    const own = answer?.(method, path);
    if (own !== undefined) return own as never;
    if (path.endsWith('/resumptions/current')) return cursor;
    if (path.endsWith('/resumptions/res_1')) return source() as never;
    if (path.endsWith('/bindings/bnd_1/reconcile')) return (previous = { ...previous, releasedAt: '2026-12-31T00:00:00Z' });
    if (path.endsWith('/bindings/bnd_1')) return previous;
    if (path.endsWith('/edit-lock')) return { lockId: 'lck_1' } as never;
    if (path.endsWith('/bindings')) return {
      bindingId: 'bnd_2', runId: RUN, lockId: 'lck_1', resumeId: body.prepare.resumeId, approval: { approvalId: 'apr_2' }, run: { runId: RUN },
    } as never;
    return {} as never;
  });
});
afterEach(() => { setSessionOwner(null); vi.restoreAllMocks(); });
const short = () => writes.map(({ method, path }) => `${method} ${path.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, '*')}`);

describe('resuming a business run', () => {
  const steps = [
    'POST /v1/bindings/bnd_1/reconcile',
    'POST /v1/projects/prj_1/runs/run_1/restores/*',
    'POST /v1/projects/prj_1/runs/run_1/restores/*/checkouts/*',
    'POST /v1/workspaces/wsp_1/edit-lock',
    'POST /v1/runs/run_1/bindings',
  ];

  it('releases the old lock, restores the collected checkpoint, locks and binds', async () => {
    const operation = await createWorkspaceResumeOperation(input);
    await submitWorkspaceResume(operation);
    expect(short()).toEqual(steps);
    expect(writes[1]!.body.stepId).toBe('live-3');
    expect(writes[3]!.body).toEqual({ projectId: 'prj_1', runId: RUN, checkoutId: operation.checkoutId, expectedVersion: 8 });
    expect(writes[4]!.body).toEqual({ projectId: 'prj_1', lockId: 'lck_1', prepare: {
      checkoutId: operation.checkoutId, resumeId: operation.resumeId, stepId: operation.nextStepId, expectedVersion: 8,
      workload: { projectId: 'prj_1', workspaceId: 'wsp_1', command: ['x'] },
    } });
    const keys = [writes[0], writes[3], writes[4]].map((w) => w!.key);
    expect(new Set(keys).size).toBe(3);
    expect(keys.every(Boolean)).toBe(true);
    expect(sessionStorage.length).toBe(0);
  });

  it('uses the checkout the attempt already has and does not touch a released lock', async () => {
    cursor.checkoutId = 'chk_open';
    previous.releasedAt = '2026-12-31T00:00:00Z';
    await submitWorkspaceResume(await createWorkspaceResumeOperation(input));
    expect(short()).toEqual(steps.slice(3));
    expect(writes[0]!.body.checkoutId).toBe('chk_open');
  });

  it('writes nothing while the previous execution has not settled', async () => {
    previous.releaseAllowed = false;
    await expect(submitWorkspaceResume(await createWorkspaceResumeOperation(input))).rejects.toThrow();
    expect(writes).toEqual([]);
  });

  it('repeats the same request after a lost answer, also after a reload', async () => {
    const operation = await createWorkspaceResumeOperation(input);
    answer = (_method, path) => { if (path.endsWith('/bindings')) throw new TypeError('network'); };
    await expect(submitWorkspaceResume(operation)).rejects.toThrow('network');
    expect(writes.some((w) => w.method === 'DELETE')).toBe(false);
    const first = writes.slice(1);
    answer = null;
    writes = [];
    const again = await createWorkspaceResumeOperation(input);
    expect(again).toEqual(operation);
    await submitWorkspaceResume(again);
    expect(writes).toEqual(first);
  });

  it('unlocks editing and starts over after a definite refusal', async () => {
    const operation = await createWorkspaceResumeOperation(input);
    answer = (_method, path) => { if (path.endsWith('/bindings')) throw refusal(403, 'AUTH-0045'); };
    await expect(submitWorkspaceResume(operation)).rejects.toMatchObject({ problem: { code: 'AUTH-0045' } });
    expect(short().at(-1)).toBe('DELETE /v1/edit-locks/lck_1');
    expect(isSameResume(operation, input)).toBe(false);
    expect((await createWorkspaceResumeOperation(input)).resumeId).not.toBe(operation.resumeId);
  });

  it('keeps the request when the lock could not be released', async () => {
    const operation = await createWorkspaceResumeOperation(input);
    answer = (method, path) => {
      if (path.endsWith('/bindings')) throw refusal(409, 'GRAPH-0003');
      if (method === 'DELETE') throw new TypeError('network');
    };
    await expect(submitWorkspaceResume(operation)).rejects.toMatchObject({ problem: { code: 'GRAPH-0003' } });
    expect(isSameResume(operation, input)).toBe(true);
    expect((await createWorkspaceResumeOperation(input)).resumeId).toBe(operation.resumeId);
  });

  it('keeps an unfinished request for its own account while another person uses the tab', async () => {
    const mine = await createWorkspaceResumeOperation(input);
    answer = (_method, path) => { if (path.endsWith('/bindings')) throw new TypeError('network'); };
    await expect(submitWorkspaceResume(mine)).rejects.toThrow('network');
    // The same subject in another organization is another account.
    for (const [id, tenant] of [['usr_b', 'ten_1'], ['usr_a', 'ten_2']] as const) {
      signIn(id, tenant);
      expect(isSameResume(mine, input)).toBe(false);
      const theirs = await createWorkspaceResumeOperation(input);
      expect(theirs.resumeId).not.toBe(mine.resumeId);
      answer = (_method, path) => { if (path.endsWith('/edit-lock')) throw refusal(409, 'GRAPH-0003'); };
      await expect(submitWorkspaceResume(theirs)).rejects.toMatchObject({ problem: { code: 'GRAPH-0003' } });
    }
    signIn('usr_a');
    expect(await createWorkspaceResumeOperation(input)).toEqual(mine);
    expect(isSameResume(mine, input)).toBe(true);
  });

  /** Holds back one answer until the test lets it go. */
  const hold = (match: (method: string, path: string) => boolean, value: () => unknown = () => ({})) => {
    let open = () => {};
    const gate = new Promise<void>((resolve) => { open = resolve; });
    let reached = () => {};
    const arrived = new Promise<void>((resolve) => { reached = resolve; });
    answer = (method, path) => (match(method, path) ? (reached(), gate.then(value)) : undefined);
    return { open, arrived };
  };
  const changed = '로그인한 계정이 바뀌어';

  it.each([
    ['the cursor', '/resumptions/current', () => cursor], ['the source', '/resumptions/res_1', source],
  ])('makes no request when the account changes while %s is read', async (_name, path, value) => {
    const held = hold((_m, p) => p.endsWith(path), value);
    const pending = createWorkspaceResumeOperation(input);
    await held.arrived;
    signIn('usr_b');
    held.open();
    await expect(pending).rejects.toThrow(changed);
    expect(writes).toEqual([]);
    expect(sessionStorage.length).toBe(0);
  });

  it.each(steps.map((step, index) => [step, index] as const).slice(0, -1))(
    'sends nothing more after %s when the account changes, and leaves it to the first account', async (_step, index) => {
      const mine = await createWorkspaceResumeOperation(input);
      const ends = ['/reconcile', mine.restoreId, `/checkouts/${mine.checkoutId}`, '/edit-lock'][index]!;
      const held = hold((_m, p) => p.endsWith(ends), () => ({ lockId: 'lck_1' }));
      const pending = submitWorkspaceResume(mine);
      await held.arrived;
      signIn('usr_b');
      held.open();
      await expect(pending).rejects.toThrow(changed);
      expect(short()).toEqual(steps.slice(0, index + 1));
      answer = null;
      expect((await createWorkspaceResumeOperation(input)).resumeId).not.toBe(mine.resumeId);
      signIn('usr_a');
      expect(await createWorkspaceResumeOperation(input)).toEqual(mine);
    });

  it('does not release or forget as another account after a late refusal', async () => {
    const mine = await createWorkspaceResumeOperation(input);
    const held = hold((_m, p) => p.endsWith('/bindings'), () => { throw refusal(403, 'AUTH-0045'); });
    const pending = submitWorkspaceResume(mine);
    await held.arrived;
    signIn('usr_b');
    held.open();
    await expect(pending).rejects.toMatchObject({ problem: { code: 'AUTH-0045' } });
    expect(writes.some((w) => w.method === 'DELETE')).toBe(false);
    signIn('usr_a');
    expect(await createWorkspaceResumeOperation(input)).toEqual(mine);
  });

  it('forgets only the request of the account that released the lock', async () => {
    const lost = async (id: string) => {
      signIn(id);
      answer = (_method, path) => { if (path.endsWith('/bindings')) throw new TypeError('network'); };
      const operation = await createWorkspaceResumeOperation(input);
      await expect(submitWorkspaceResume(operation)).rejects.toThrow('network');
      return operation;
    };
    const theirs = await lost('usr_b');
    const mine = await lost('usr_a');
    const held = hold((method) => method === 'DELETE');
    const pending = releaseUnboundLock('lck_1', input);
    await held.arrived;
    signIn('usr_b');
    held.open();
    await pending;
    expect(await createWorkspaceResumeOperation(input)).toEqual(theirs);
    signIn('usr_a');
    answer = null;
    expect((await createWorkspaceResumeOperation(input)).resumeId).not.toBe(mine.resumeId);
  });

  it('keeps the request when the login ended', async () => {
    const mine = await createWorkspaceResumeOperation(input);
    answer = (_method, path) => { if (path.endsWith('/bindings')) throw refusal(401, 'AUTH-0001'); };
    await expect(submitWorkspaceResume(mine)).rejects.toMatchObject({ problem: { status: 401 } });
    expect(writes.some((w) => w.method === 'DELETE')).toBe(false);
    expect(await createWorkspaceResumeOperation(input)).toEqual(mine);
  });

  it('keeps and reads nothing without a confirmed login', async () => {
    setSessionOwner(null);
    const operation = await createWorkspaceResumeOperation(input);
    answer = (_method, path) => { if (path.endsWith('/bindings')) throw new TypeError('network'); };
    await expect(submitWorkspaceResume(operation)).rejects.toThrow('network');
    expect(sessionStorage.length).toBe(0);
    expect(isSameResume(operation, input)).toBe(true);
  });

  it('goes on with the lock this person already holds when the browser forgot the request', async () => {
    previous.releasedAt = '2026-12-31T00:00:00Z';
    cursor.checkoutId = 'chk_open';
    cursor.editLock = { lockId: 'lck_1', checkoutId: 'chk_open' };
    await submitWorkspaceResume(await createWorkspaceResumeOperation(input));
    expect(short()).toEqual(steps.slice(4));
    expect(writes[0]!.body).toMatchObject({ lockId: 'lck_1', prepare: { checkoutId: 'chk_open' } });
  });

  it('makes a new ordinary request after a refusal and repeats one without an answer', async () => {
    let fail: () => never = () => { throw new TypeError('network'); };
    answer = (_method, path) => {
      if (path.endsWith('/resumptions/res_1')) return { ...source(), businessRun: undefined, bindingId: undefined };
      return path.endsWith('/resume/prepare') ? fail() : undefined;
    };
    const operation = await createWorkspaceResumeOperation(input);
    await expect(submitWorkspaceResume(operation)).rejects.toThrow('network');
    expect(isSameResume(operation, input)).toBe(true);
    fail = () => { throw refusal(409, 'GRAPH-0003'); };
    await expect(submitWorkspaceResume(operation)).rejects.toMatchObject({ problem: { code: 'GRAPH-0003' } });
    expect(isSameResume(operation, input)).toBe(false);
  });

  it('continues an ordinary run with the checkout its attempt already has', async () => {
    cursor = { ...cursor, checkoutId: 'chk_open' };
    answer = (_method, path) => {
      if (path.endsWith('/resumptions/res_1')) return { ...source(), businessRun: undefined, bindingId: undefined };
      if (path.endsWith('/resume/prepare')) return { resumeId: writes.at(-1)!.body.resumeId, run: { runId: RUN }, approval: {} };
      return undefined;
    };
    await submitWorkspaceResume(await createWorkspaceResumeOperation(input));
    expect(short()).toEqual(['POST /v1/projects/prj_1/runs/run_1/resume/prepare']);
    expect(writes[0]!.body.checkoutId).toBe('chk_open');
  });

  it('leaves an ordinary run on its own route', async () => {
    answer = (_method, path) => {
      if (path.endsWith('/resumptions/res_1')) return { ...source(), businessRun: undefined, bindingId: undefined, liveCheckpoint: undefined };
      if (path.endsWith('/resume/prepare')) return { resumeId: writes.at(-1)!.body.resumeId, run: { runId: RUN } };
    };
    await submitWorkspaceResume(await createWorkspaceResumeOperation(input));
    expect(short()).toEqual([steps[1], steps[2], 'POST /v1/projects/prj_1/runs/run_1/resume/prepare']);
    expect(writes[0]!.body.stepId).toBe('second');
  });
});

describe('what the person sees', () => {
  let box: HTMLDivElement;
  let root: Root;
  const at = (id: string) => box.querySelector<HTMLElement>(`[data-testid="${id}"]`);
  const show = (node: React.ReactNode) => act(async () => root.render(node));
  beforeEach(() => { box = document.body.appendChild(document.createElement('div')); root = createRoot(box); });
  afterEach(async () => { await act(async () => root.unmount()); box.remove(); });
  const sourceOf = (state: string) => <ResumeSource projectId="prj_1" runId={RUN} state={state} attempt={2} version={8} />;

  it('names the last collected checkpoint and what it leaves out', async () => {
    await show(sourceOf('recovering'));
    expect(at('resume-live-checkpoint')?.textContent).toContain('3번 저장점');
    expect(at('resume-live-checkpoint')?.textContent).toContain('포함되지 않습니다');
    await show(sourceOf('running'));
    expect(box.textContent).toBe('');
  });

  it('gives only the measured reason of a failed run, and claims nothing without an answer', async () => {
    for (const [reason, text] of [
      ['no_checkpoint', '확정한 저장점이 없어'], ['checkpoint_unusable', '내용을 확인하지 못해'],
      ['unknown', '실패로 끝난 실행이라'], [undefined, '실패로 끝난 실행이라'], ['later-reason', '실패로 끝난 실행이라'],
    ] as const) {
      answer = (_method, path) => (path.endsWith('/resumptions/res_1')
        ? { ...source(), liveCheckpoint: undefined, resumeUnavailable: reason } : undefined);
      await show(<ResumeSource key={String(reason)} projectId="prj_1" runId={RUN} state="failed" attempt={2} version={8} />);
      expect(at('resume-unavailable')?.textContent).toContain(text);
      expect(at('resume-unavailable')?.textContent?.includes('저장점')).toBe(text.startsWith('실패') ? false : true);
    }
    answer = () => { throw refusal(404, 'RES-0004'); };
    await show(<ResumeSource key="other" projectId="prj_1" runId={RUN} state="failed" attempt={2} version={8} />);
    expect(at('resume-unavailable')).toBeNull();
  });

  it('shows the prepared resume as soon as the run moves on, also after a first try without one', async () => {
    cursor = { ...cursor, attempt: 1, sourceResumeId: null };
    await show(<ResumeProgress projectId="prj_1" runId={RUN} version={8} />);
    expect(at('resume-progress')).toBeNull();
    cursor = { ...cursor, version: 9, preparedResumeId: 'res_1' };
    await show(<ResumeProgress projectId="prj_1" runId={RUN} version={9} />);
    expect(at('resume-progress')?.textContent).toContain('재개 res_1');
    expect(box.querySelector('[role="alert"]')).toBeNull();
  });

  it('offers the release of an own leftover lock, also right after a preparation that failed', async () => {
    cursor = { ...cursor, attempt: 1, sourceResumeId: null, checkoutId: 'chk_open' };
    const progress = (preparing: boolean) => <ResumeProgress projectId="prj_1" runId={RUN} version={8} preparing={preparing} />;
    await show(progress(false));
    expect(at('resume-progress')).toBeNull();
    await show(progress(true));
    cursor = { ...cursor, editLock: { lockId: 'lck_1', checkoutId: 'chk_open' } };
    await show(progress(false));
    expect(at('resume-unbound-lock')?.textContent).toContain('내가 건 편집 잠금이 남아');
    answer = (method) => { if (method === 'DELETE') throw refusal(409, 'GRAPH-0003'); };
    await act(async () => at('resume-release-unbound-lock')!.click());
    expect(box.querySelector('[role="alert"]')).not.toBeNull();
    expect(at('resume-unbound-lock')).not.toBeNull();
    answer = null;
    cursor = { ...cursor, editLock: null };
    await act(async () => at('resume-release-unbound-lock')!.click());
    expect(short().at(-1)).toBe('DELETE /v1/edit-locks/lck_1');
    expect(at('resume-progress')).toBeNull();
  });

  it('forgets the request that named a lock its holder released', async () => {
    const operation = await createWorkspaceResumeOperation(input);
    answer = (_method, path) => { if (path.endsWith('/bindings')) throw new TypeError('network'); };
    await expect(submitWorkspaceResume(operation)).rejects.toThrow('network');
    cursor.editLock = { lockId: 'lck_1', checkoutId: operation.checkoutId };
    await show(<ResumeProgress projectId="prj_1" runId={RUN} version={8} />);
    await act(async () => at('resume-release-unbound-lock')!.click());
    expect(sessionStorage.length).toBe(0);
    expect(isSameResume(operation, input)).toBe(false);
  });

  it('starts the approved execution through its binding and releases the lock only when allowed', async () => {
    cursor.preparedResumeId = 'res_1';
    previous.releaseAllowed = false;
    answer = (_method, path) => (path.endsWith('/resumptions/res_1')
      ? { ...source(), run: { runId: RUN, state: 'succeeded' }, approval: { approvalId: 'apr_1', status: 'approved' } } : undefined);
    await show(<ResumeProgress projectId="prj_1" runId={RUN} />);
    expect(at('resume-edit-lock')?.textContent).toContain('반납되면');
    expect(at('resume-release-lock')).toBeNull();
    await act(async () => at('resume-enqueue')!.click());
    expect(short()).toEqual(['POST /v1/bindings/bnd_1/enqueue']);
    previous.releaseAllowed = true;
    await act(async () => { [...box.querySelectorAll('button')].find((b) => b.textContent === '재개 상태 다시 확인')!.click(); });
    await act(async () => at('resume-release-lock')!.click());
    expect(short().at(-1)).toBe('POST /v1/bindings/bnd_1/reconcile');
    expect(at('resume-edit-lock')).toBeNull();
  });
});
