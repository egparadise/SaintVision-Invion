// @vitest-environment happy-dom
// A Run opened from elsewhere brings its own Workspace, also after the page was loaded again for the approval login.
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '@/app/App';
import * as session from '@/features/auth/session';
import { TerminalSessionView } from '@/features/desktop/TerminalSessionView';
import { DeveloperStudio } from '@/features/studio/DeveloperStudio';
import * as client from '@/shared/api/client';
import * as projects from '@/shared/api/projectObservation';
import * as observed from '@/shared/api/runApprovalObservation';

vi.mock('@/features/terminal/RunTerminal', () => ({
  RunTerminal: ({ workspaceId, runId }: any) => <output data-testid="terminal-of">{`${runId}@${workspaceId}`}</output>,
}));
vi.mock('@/features/terminal/WebTerminal', async (original) => ({
  ...await original<object>(),
  WebTerminal: ({ workspaceId, commandId }: any) => <output data-testid="desktop-terminal-of">{`${commandId}@${workspaceId}`}</output>,
}));

const projectId = 'prj_01ARZ3NDEKTSV4RRFFQ69G5FAV';
const A = 'wsp_A'; const B = 'wsp_B';
const COMMAND = '66666666-6666-4666-8666-666666666666';
const run = (id: string, state = 'running') => ({ id, runId: id, projectId, state, version: 5, attempt: 1 }) as any;
const workspace = (id: string) => ({
  workspaceId: id, projectId, name: id, nodeId: null, status: 'ready', allowedNext: [], createdAt: '2026-12-31T00:00:00Z' }) as any;
const refused = (status: number) => Object.assign(new Error('x'), { problem: { status } });

let host: HTMLDivElement;
let root: Root;
/** What GET .../start answers for each Run. */
let starts: Record<string, any>;
let calls: string[];
/** While set, the reads of a start wait here until the test answers them. */
let held: { id: string; resolve: (view: any) => void; reject: (error: any) => void }[] | null;
beforeEach(() => {
  vi.useFakeTimers();
  starts = { run_A: { workspaceId: A, terminal: true }, run_B: { workspaceId: B, terminal: true } };
  calls = [];
  held = null;
  vi.spyOn(client, 'apiClient').mockImplementation((async (url: string) => {
    calls.push(url);
    const id = url.match(/\/runs\/([^/]+)/)?.[1];
    if (url.endsWith('/start')) {
      if (held) return new Promise((resolve, reject) => { held!.push({ id: id!, resolve, reject }); });
      if (starts[id!] instanceof Error) throw starts[id!];
      return { startId: 's', workload: starts[id!], approval: null, frozenFiles: [], run: run(id!) };
    }
    if (url.endsWith('/result')) return { runId: id, state: 'running', commandId: COMMAND, stopReceipt: null, output: null };
    if (id) return run(id);
    if (url.includes('readiness')) throw refused(503);
    return { items: [] };
  }) as any);
  vi.spyOn(projects, 'fetchProjectWorkspaces').mockResolvedValue([workspace(A), workspace(B)]);
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
  vi.useRealTimers();
});
const later = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const show = async (element: React.ReactElement) => { await act(async () => { root.render(element); }); await later(); };
const at = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
const press = async (text: string, within: ParentNode = host) => {
  const button = [...within.querySelectorAll('button')].find((item) => item.textContent?.includes(text));
  expect(button, text).toBeTruthy();
  await act(async () => { button!.click(); });
  await later();
};
const terminal = () => at('terminal-of')?.textContent ?? null;
const reason = () => at('studio-terminal-unavailable')?.textContent ?? null;

describe('App, portal', () => {
  const login = async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }));
    vi.spyOn(session, 'hasLoginCallback').mockReturnValue(true);
    vi.spyOn(session, 'completeLogin').mockImplementation(async () => ({
      token: 't', user: { id: 'u', name: 'U', role: 'r', tenantId: 'ten' }, expiresAt: Math.floor(Date.now() / 1000) + 1800,
    }) as any);
    vi.spyOn(session, 'commitSession').mockImplementation(() => {});
    vi.spyOn(client, 'onUnauthorized').mockImplementation((() => {}) as any);
    vi.spyOn(projects, 'fetchProjects').mockResolvedValue([{ id: projectId, name: 'P', tenantId: 'ten', createdAt: '2026-12-31T00:00:00Z' }] as any);
    vi.spyOn(observed, 'fetchObservedRuns').mockResolvedValue([run('run_A'), run('run_B')]);
    vi.spyOn(observed, 'fetchObservedApprovals').mockResolvedValue([]);
    await show(<App />);
  };
  const openRun = async (id: string) => {
    await act(async () => { at('header-tab-runs')!.click(); });
    await later();
    const row = [...host.querySelectorAll('main *')].reverse().find((item) => item.textContent?.includes(id)) as HTMLElement;
    await act(async () => { row.click(); });
    await later();
    await press('Developer Studio에서 열기', host.querySelector('main')!);
  };

  it('shows the terminal of a Run opened from Runs, and again after another login', async () => {
    await login();
    await openRun('run_B');
    expect(terminal()).toBe(`run_B@${B}`);
    act(() => root.unmount());
    root = createRoot(host);
    await show(<App />);
    await openRun('run_B');
    expect(terminal()).toBe(`run_B@${B}`);
  });

  it('takes the Workspace of each Run in turn, never the one before', async () => {
    await login();
    await openRun('run_B');
    await openRun('run_A');
    expect(terminal()).toBe(`run_A@${A}`);
  });

  it('opens the Workspace of the Run after another one was opened from the list', async () => {
    await login();
    await act(async () => { at('header-tab-workspaces')!.click(); });
    await later();
    await press('Studio', [...host.querySelectorAll('main *')].reverse().find((item) => item.textContent?.includes(A) && /Studio/.test(item.textContent) && item.querySelector('button'))!);
    expect(calls.some((url) => url.includes(`start-readiness?workspaceId=${A}`))).toBe(true);
    await openRun('run_B');
    expect(terminal()).toBe(`run_B@${B}`);
  });
});

describe('Studio', () => {
  const studio = (props: Partial<React.ComponentProps<typeof DeveloperStudio>> = {}) => show(<DeveloperStudio
    project={{ id: projectId, name: 'P', createdAt: '2026-12-31T00:00:00Z' }} nodes={[]} runs={[run('run_A'), run('run_B')]}
    currentUser={{ id: 'u', name: 'U', role: 'r', tenantId: 'ten' }} initialStep={4} initialRunId="run_B" {...props} />);

  it('reads the preparation of the Workspace it took from the Run', async () => {
    await studio();
    expect(terminal()).toBe(`run_B@${B}`);
    expect(calls.some((url) => url.includes(`start-readiness?workspaceId=${B}`))).toBe(true);
    expect(calls.some((url) => url.includes(A))).toBe(false);
  });

  it('never shows another reason on the way to the terminal', async () => {
    const seen = new Set<string | null>();
    await show(<React.Profiler id="studio" onRender={() => { seen.add(reason()); }}><DeveloperStudio
      project={{ id: projectId, name: 'P', createdAt: '2026-12-31T00:00:00Z' }} nodes={[]} runs={[]}
      currentUser={{ id: 'u', name: 'U', role: 'r', tenantId: 'ten' }} initialStep={4} initialRunId="run_B" /></React.Profiler>);
    expect(terminal()).toBe(`run_B@${B}`);
    expect([...seen]).toEqual(['이 실행의 작업공간과 터미널 정보를 읽는 중입니다.', null]);
  });

  it('opens no terminal when the server names no Workspace', async () => {
    starts.run_B = { workspaceId: '', terminal: true };
    await studio();
    expect(terminal()).toBeNull();
    expect(reason()).toContain('작업공간이 없어');
  });

  it('keeps a Workspace the person chose, says why there is no terminal and lets them change', async () => {
    await studio({ initialWorkspaceId: A });
    expect(terminal()).toBeNull();
    expect(reason()).toContain(B);
    expect(reason()).toContain(A);
    await later(20_000);
    expect(terminal()).toBeNull();
    await press('이 실행의 작업공간 고르기');
    expect(terminal()).toBe(`run_B@${B}`);
    expect(reason()).toBeNull();
  });

  it('does not attach edits without a Workspace to the Workspace of a Run', async () => {
    starts.run_B = refused(503);
    await studio();
    await act(async () => { at('studio-stepper-step-3')!.click(); });
    const input = at('studio-new-file-path') as HTMLInputElement;
    const warning = () => at('studio-draft-warning')!.textContent;
    expect(warning()).toContain('자동 저장되지 않습니다');
    expect(warning()).toContain('Studio를 떠나거나 새로고침하면 이 창의 편집 내용이 사라질 수 있습니다');
    expect(warning()).toContain('원본은 내 PC에 따로 보관하세요');
    expect(host.textContent).not.toContain('여기 있는 파일이 모두 서버로 보내집니다');
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'main.py');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    expect(warning()).toContain('실행 준비를 요청할 때 이 목록의 모든 파일을 서버로 보냅니다');
    expect(warning()).toContain('요청 뒤에 수정한 내용은 이미 보낸 파일에 반영되지 않습니다');
    starts.run_B = { workspaceId: B, terminal: true };
    await act(async () => { at('studio-stepper-step-4')!.click(); });
    await later();
    expect(terminal()).toBeNull();
    expect(reason()).toContain('보내지 않은 편집');
  });

  it('says that a Run was prepared without a terminal', async () => {
    starts.run_B = { workspaceId: B };
    await studio();
    expect(terminal()).toBeNull();
    expect(reason()).toContain('터미널 없이 준비한 실행');
  });

  it.each([[404, '준비한 기록이 없어'], [403, '볼 권한이 없어']])('explains a %i without offering to ask again', async (status, text) => {
    starts.run_B = refused(status);
    await studio();
    expect(reason()).toContain(text);
    expect(at('studio-terminal-unavailable')!.querySelector('button')).toBeNull();
  });

  describe('the next Run in the Workspace taken from the last one', () => {
    const readiness = (canPrepare: boolean) => ({
      projectId, workspaceId: B, canPrepare, blockedBy: canPrepare ? [] : ['resource_ceiling_reached'], objectiveRequired: true, approvalMode: 'two-person',
      profile: { name: 'p', version: 'p:1', nodeId: 'nod_1', commands: ['python3'], maxTimeoutSeconds: 60, renewable: false, allowTerminal: false, maxCpuMillis: 500, maxMemoryBytes: 1 << 27 },
    });
    let free: boolean;
    const reads = () => calls.filter((url) => url.includes(`start-readiness?workspaceId=${B}`)).length;
    beforeEach(async () => {
      free = false; // The Run on screen still holds what the project may use.
      const before = vi.mocked(client.apiClient).getMockImplementation()!;
      vi.mocked(client.apiClient).mockImplementation((async (url: string, ...rest: any[]) => {
        if (!url.includes('start-readiness')) return before(url, ...rest);
        calls.push(url);
        return readiness(free);
      }) as any);
      await studio();
      expect(reads()).toBe(1);
      free = true; // It ends.
    });

    it('is judged by what the server says after the Run, on any earlier step', async () => {
      await act(async () => { at('studio-stepper-step-3')!.click(); });
      await later();
      expect(reads()).toBe(2);
      expect(at('studio-start-readiness-blocked')).toBeNull();
    });

    it('is asked about again when the person picks the same Workspace', async () => {
      await act(async () => { at('studio-stepper-step-1')!.click(); });
      await later();
      const asked = reads();
      free = false;
      await act(async () => { (host.querySelector(`[aria-label="워크스페이스 ${B} 선택"]`) as HTMLElement).click(); });
      await later();
      expect(reads()).toBe(asked + 1);
      await act(async () => { at('studio-stepper-step-3')!.click(); });
      await later();
      expect(reads()).toBe(asked + 1);
      expect(at('studio-start-readiness-blocked')).not.toBeNull();
    });
  });

  it('asks again after a failed read', async () => {
    starts.run_B = refused(503);
    await studio();
    expect(reason()).toContain('읽지 못했습니다');
    starts.run_B = { workspaceId: B, terminal: true };
    await press('다시 확인');
    expect(terminal()).toBe(`run_B@${B}`);
  });

  it('never describes a Run that is not in the list with another one', async () => {
    vi.mocked(client.apiClient).mockRejectedValue(refused(503));
    await studio({ runs: [run('run_A', 'failed')] });
    expect(at('studio-execution-status-badge')!.textContent).not.toContain('FAILED');
  });
});

describe('a late answer about the start', () => {
  const view = (id: string, status = 'pending') => ({ startId: 's', workload: starts[id], frozenFiles: [],
    run: { ...run(id), state: 'awaiting_approval' }, approval: { approvalId: `apr_${id}`, status } });
  const studio = (initialRunId: string) => show(<DeveloperStudio
    project={{ id: projectId, name: 'P', createdAt: '2026-12-31T00:00:00Z' }} nodes={[]}
    runs={['run_A', 'run_B'].map((id) => run(id, 'awaiting_approval'))}
    approvals={['run_A', 'run_B'].map((id) => ({ id: `apr_${id}`, runId: id, status: 'pending' }) as any)}
    currentUser={{ id: 'u', name: 'U', role: 'r', tenantId: 'ten' }} initialStep={4} initialRunId={initialRunId} />);
  const answer = async (read: number, result: any) => {
    await act(async () => { if (result instanceof Error) held![read].reject(result); else held![read].resolve(result); });
    await later();
  };
  const refresh = async () => { await act(async () => { at('studio-start-approval-refresh')!.click(); }); await later(); };
  beforeEach(() => {
    held = [];
    vi.mocked(client.apiClient).mockImplementation(((real) => async (url: string, ...rest: any[]) => {
      const id = url.match(/\/runs\/([^/]+)$/)?.[1];
      return id ? { ...run(id), state: 'awaiting_approval' } : (real as any)(url, ...rest);
    })(vi.mocked(client.apiClient).getMockImplementation()!) as any);
  });

  it.each([['an answer', () => view('run_A')], ['a refusal', () => refused(503)]])(
    'for the Run before (%s) leaves the Run shown now alone', async (_name, late) => {
      await studio('run_A');
      await answer(0, view('run_A'));
      await refresh();
      await studio('run_B');
      await answer(2, view('run_B'));
      expect(terminal()).toBe(`run_B@${B}`);
      await answer(1, late());
      expect(held!.map((read) => read.id)).toEqual(['run_A', 'run_A', 'run_B']);
      expect(terminal()).toBe(`run_B@${B}`);
      expect(host.textContent).not.toContain('승인 상태를 확인하지 못했습니다');
    });

  it.each([['an answer', () => view('run_B')], ['a refusal', () => refused(503)]])(
    'that was asked first (%s) does not replace the newer one', async (_name, late) => {
      await studio('run_B');
      await answer(0, view('run_B'));
      await refresh();
      await refresh();
      await answer(2, view('run_B', 'approved'));
      await answer(1, late());
      expect(at('studio-start-approval-status')!.textContent).toContain('approved');
      expect(terminal()).toBe(`run_B@${B}`);
      expect(host.textContent).not.toContain('승인 상태를 확인하지 못했습니다');
    });

  it.each([['before', false], ['after', true]])(
    'about a start request of the Run before, lost %s the Run shown now was read, does not stop that read', async (_name, readFirst) => {
      const real = vi.mocked(client.apiClient).getMockImplementation()!;
      let lose: (error: any) => void = () => undefined;
      vi.mocked(client.apiClient).mockImplementation((async (url: string, options: any) => url.endsWith('/start/enqueue')
        ? new Promise((_resolve, reject) => { lose = reject; }) : (real as any)(url, options)) as any);
      await studio('run_A');
      await answer(0, view('run_A', 'approved'));
      await act(async () => { at('studio-start-enqueue-button')!.click(); });
      await later();
      await answer(1, view('run_A', 'approved'));
      await studio('run_B');
      if (readFirst) await answer(2, view('run_B'));
      await act(async () => { lose(refused(503)); });
      await later();
      expect(held!.map((read) => read.id)).toEqual(['run_A', 'run_A', 'run_B', 'run_A']);
      if (!readFirst) await answer(2, view('run_B'));
      expect(terminal()).toBe(`run_B@${B}`);
      await answer(3, view('run_A', 'approved'));
      expect(terminal()).toBe(`run_B@${B}`);
      expect(reason()).toBeNull();
    });

  it('still says when the last read failed, and keeps what was known', async () => {
    await studio('run_B');
    await answer(0, view('run_B'));
    await refresh();
    await answer(1, refused(503));
    expect(host.textContent).toContain('승인 상태를 확인하지 못했습니다');
    expect(terminal()).toBe(`run_B@${B}`);
  });
});

describe('Web Desktop', () => {
  it('opens the terminal of the running Run in the Workspace of that Run after every login', async () => {
    const view = <TerminalSessionView projectId={projectId} runs={[run('run_A', 'succeeded'), run('run_B')]}
      nodes={[{ id: 'n', hostname: 'n', os: 'linux', role: 'worker', status: 'online', schedulable: true, observationOnly: false } as any]}
      workspaces={[A, B].map((id) => ({ id, projectId, name: id, targetNodeId: null, status: 'ready', allowedNext: [] }) as any)} />;
    for (const _login of ['first', 'second']) {
      await show(view);
      expect(at('desktop-terminal-of')!.textContent).toBe(`${COMMAND}@${B}`);
      act(() => root.unmount());
      root = createRoot(host);
    }
  });
});
