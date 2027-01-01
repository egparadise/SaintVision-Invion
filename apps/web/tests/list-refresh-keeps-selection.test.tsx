// @vitest-environment happy-dom
// The app reads its lists again every five seconds; what the person chose must survive that.
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '@/app/App';
import { ApprovalCenter } from '@/features/approvals/ApprovalCenter';
import * as session from '@/features/auth/session';
import { TerminalSessionView } from '@/features/desktop/TerminalSessionView';
import * as client from '@/shared/api/client';
import * as projects from '@/shared/api/projectObservation';
import * as observed from '@/shared/api/runApprovalObservation';

vi.mock('@/features/terminal/RunTerminal', () => ({
  RunTerminal: ({ workspaceId }: any) => <output data-testid="terminal-of">{workspaceId}</output>,
}));
vi.mock('@/features/studio/DeveloperStudio', () => ({
  DeveloperStudio: ({ initialRunId, initialNodeId, initialWorkspaceId, onRunPrepared }: any) => (
    <button data-testid="studio" data-workspace={initialWorkspaceId ?? ''} onClick={() => { prepared = onRunPrepared; onRunPrepared('run_new'); }}>{`${initialRunId}/${initialNodeId}`}</button>
  ),
}));

let prepared: (runId: string) => void;
let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(() => { act(() => root.unmount()); host.remove(); vi.restoreAllMocks(); vi.useRealTimers(); });
const show = (element: React.ReactElement) => act(async () => { root.render(element); });
const at = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
const click = (id: string) => act(async () => { at(id)!.click(); });

describe('Approval center', () => {
  const item = (id: string) => ({ id, runId: `run-${id}`, actionType: 'deploy', status: 'pending', riskLevel: 'high',
    requestedBy: 'u', requestedAt: '2026-12-31T00:00:00Z', description: id, riskScore: 1, riskReasons: [] }) as any;
  const center = (...ids: string[]) => show(<ApprovalCenter approvals={ids.map(item)} currentUserId="me"
    onApprove={vi.fn()} onReject={vi.fn()} />);
  const chosen = () => [...host.querySelectorAll('[aria-pressed="true"]')].map((e) => e.getAttribute('data-testid'));

  it('keeps the item under review when an earlier one appears', async () => {
    await center();
    await center('b');
    expect(chosen()).toEqual(['approval-item-b']);
    await center('a', 'b');
    expect(chosen()).toEqual(['approval-item-b']);
  });

  it('does not put another item in place of one that left the list', async () => {
    await center('a', 'b');
    await click('approval-item-b');
    await center('a');
    expect(chosen()).toEqual([]);
    expect(host.textContent).toContain('목록에서 빠졌습니다');
    await click('approval-item-a');
    expect(chosen()).toEqual(['approval-item-a']);
  });
});

describe('Terminal tabs', () => {
  const node = (id: string) => ({ id, hostname: id, os: 'linux', role: 'worker', status: 'online',
    schedulable: true, observationOnly: false }) as any;
  const workspace = (id: string) => ({ id: `wsp_${id}`, projectId: 'p', name: id, targetNodeId: id, status: 'ready', allowedNext: [] }) as any;
  const tabs = () => [...host.querySelectorAll('[data-testid^="close-session-"]')].length;
  const view = () => show(<TerminalSessionView projectId="p" nodes={[node('n1'), node('n2')]}
    workspaces={[workspace('n1'), workspace('n2')]} />);

  it('does not reopen a tab the person closed', async () => {
    vi.spyOn(client, 'apiClient').mockResolvedValue({} as never);
    await view();
    await view();
    expect(tabs()).toBe(2);
    await act(async () => { (host.querySelectorAll('[data-testid^="close-session-"]')[1] as HTMLElement).click(); });
    expect(tabs()).toBe(0); // the only tab left has no close button
    await view();
    await view();
    expect(tabs()).toBe(0);
  });
});

describe('App', () => {
  const projectId = 'prj_01ARZ3NDEKTSV4RRFFQ69G5FAV';
  const otherId = 'prj_01ARZ3NDEKTSV4RRFFQ69G5FAW';
  const workspace = (name: string) => ({ workspaceId: `wsp_${name}`, projectId, name, nodeId: null, status: 'ready', allowedNext: [], createdAt: '2026-12-31T00:00:00Z' }) as any;
  const later = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  let list: any[];

  beforeEach(async () => {
    vi.useFakeTimers();
    list = [workspace('m')];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }));
    vi.spyOn(session, 'hasLoginCallback').mockReturnValue(true);
    vi.spyOn(session, 'completeLogin').mockImplementation(async () => ({
      token: 't', user: { id: 'u', name: 'U', role: 'r', tenantId: 'ten' }, expiresAt: Math.floor(Date.now() / 1000) + 1800,
    }) as any);
    vi.spyOn(session, 'commitSession').mockImplementation(() => {});
    vi.spyOn(client, 'onUnauthorized').mockImplementation((() => {}) as any);
    vi.spyOn(projects, 'fetchProjects').mockResolvedValue([projectId, otherId].map((id) => ({ id, name: id, tenantId: 'ten', createdAt: '2026-12-31T00:00:00Z' })) as any);
    vi.spyOn(projects, 'fetchProjectWorkspaces').mockImplementation(async () => list);
    vi.spyOn(observed, 'fetchObservedRuns').mockResolvedValue([]);
    vi.spyOn(observed, 'fetchObservedApprovals').mockResolvedValue([]);
    vi.spyOn(client, 'apiClient').mockResolvedValue({ items: [] } as never);
    await show(<App />);
    await later(0);
  });

  // Without a project no other list is read, so the page would stay empty until it is loaded again.
  it.each(['refused', 'unanswered'])('reads the projects again when the first read is %s', async (first) => {
    act(() => root.unmount());
    root = createRoot(host);
    const items = [{ id: projectId, name: projectId, createdAt: '2026-12-31T00:00:00Z' }] as any;
    const read = vi.mocked(projects.fetchProjects).mockReset().mockResolvedValue(items);
    read.mockImplementationOnce((options) => first === 'refused' ? Promise.reject(new Error('503'))
      : new Promise((_, reject) => { options!.signal!.addEventListener('abort', () => reject(new Error('aborted'))); }));
    vi.mocked(observed.fetchObservedRuns).mockClear();
    await show(<App />);
    await later(first === 'refused' ? 0 : 10000);
    expect(host.textContent).toContain('프로젝트 목록을 확인하지 못했습니다');
    expect(observed.fetchObservedRuns).not.toHaveBeenCalled();
    await later(5000);
    expect(host.textContent).not.toContain('프로젝트 목록을 확인하지 못했습니다');
    expect(vi.mocked(observed.fetchObservedRuns).mock.calls[0]?.[0]).toBe(projectId);
    expect(read).toHaveBeenCalledTimes(2);
    await later(20000);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it('keeps the project the person typed in while the list was missing', async () => {
    act(() => root.unmount());
    root = createRoot(host);
    vi.mocked(projects.fetchProjects).mockRejectedValueOnce(new Error('503'));
    await show(<App />);
    await later(0);
    const input = at('direct-project-input') as HTMLInputElement;
    await act(async () => {
      input.value = otherId;
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    });
    await later(5000);
    expect(vi.mocked(observed.fetchObservedRuns).mock.lastCall?.[0]).toBe(otherId);
  });

  it('keeps the terminal on its Workspace when another one sorts before it', async () => {
    await click('header-tab-terminal');
    await later(0);
    expect(at('terminal-of')!.textContent).toBe('wsp_m');
    list = [workspace('a'), workspace('m')];
    await later(11_000);
    expect(at('terminal-of')!.textContent).toBe('wsp_m');
    list = [workspace('a')];
    await later(6_000);
    expect(at('terminal-of')!.textContent).toBe('wsp_a');
  });

  it('comes back to the Run prepared in Studio, not to an earlier one', async () => {
    await click('header-tab-studio');
    expect(at('studio')!.textContent).toBe('null/null');
    await click('studio');
    await click('header-tab-terminal');
    await click('header-tab-studio');
    expect(at('studio')!.textContent).toBe('run_new/null');
  });

  // The Run may have been prepared in a Workspace picked inside Studio, so the one opened first is not repeated.
  it('leaves the Workspace to the Run that was prepared', async () => {
    await click('header-tab-workspaces');
    await later(0);
    await act(async () => { [...host.querySelectorAll('main button')].find((b) => b.textContent?.includes('Studio에서 열기'))!.dispatchEvent(new MouseEvent('click', { bubbles: true })); });
    expect(at('studio')!.dataset.workspace).toBe('wsp_m');
    await click('studio');
    await click('header-tab-terminal');
    await click('header-tab-studio');
    expect(at('studio')!.textContent).toBe('run_new/null');
    expect(at('studio')!.dataset.workspace).toBe('');
  });

  it('does not open in the next project a Run whose preparation ended after the change', async () => {
    await click('header-tab-studio');
    await click('studio');
    await act(async () => {
      const selector = at('project-selector') as HTMLSelectElement;
      selector.value = otherId;
      selector.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await act(async () => { prepared('run_late'); });
    await click('header-tab-terminal');
    await click('header-tab-studio');
    expect(at('studio')!.textContent).toBe('null/null');
  });
});
