/** @vitest-environment happy-dom */
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DesktopShell } from '../src/features/desktop/DesktopShell';
import { observedNode } from '../src/shared/api/nodeObservation';
import type { NodeItem, RunItem, WorkspaceItem } from '../src/contracts/types';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const [A, B] = ['nod_0123456789ABCDEFGHJKMNPQRS', 'nod_1123456789ABCDEFGHJKMNPQRS'];
const RUN = 'run_0123456789ABCDEFGHJKMNPQRS';
const COMMAND = '22222222-2222-4222-8222-222222222222';
const NEXT = 'run_1123456789ABCDEFGHJKMNPQRS';
const NEXT_COMMAND = '44444444-4444-4444-8444-444444444444';
const OTHER = 'wsp_9123456789ABCDEFGHJKMNPQRS';
const SESSION = '33333333-3333-4333-8333-333333333333';
const WORKSPACE = 'wsp_0123456789ABCDEFGHJKMNPQRS';
const TICKETS = `/v1/workspaces/${WORKSPACE}/terminal-tickets`;
/** What the server's list really carries: no metrics, no operating system, no `schedulable`. */
const listed = (nodeId = A, secondsAgo = 2) => observedNode({
  nodeId, status: 'online', lastHeartbeatAt: new Date(Date.parse('2026-12-31T00:01:00Z') - secondsAgo * 1000).toISOString(),
  heartbeatAuthenticated: true,
}, '2026-12-31T00:01:00Z');
const ready = (nodeId = A): NodeItem => ({ ...listed(nodeId), availabilityReason: 'ready', killSwitchEngaged: false });
/** A Workspace the server made is bound to no Node. */
const workspace = { id: WORKSPACE, projectId: 'prj_1', name: 'w', status: 'ready', allowedPaths: [], prohibitedPaths: [] } as unknown as WorkspaceItem;
const run = { id: RUN, state: 'running', title: 'r', createdAt: '2026-12-31T00:00:00Z' } as unknown as RunItem;

let host: HTMLDivElement; let root: Root; let posts: string[]; let asked: string[]; let sockets: Socket[]; let ticket: () => Response; let start: () => Response;
class Socket {
  static OPEN = 1;
  readyState = 1;
  onopen?: () => void; onmessage?: (event: { data: string }) => void; onclose?: (event: object) => void;
  constructor(public url: string) { sockets.push(this); queueMicrotask(() => this.onopen?.()); }
  send(frame: string) {
    if (!('ticket' in JSON.parse(frame))) return;
    const sessionId = decodeURIComponent(/terminals\/([^/?#]+)/.exec(this.url)![1]!);
    queueMicrotask(() => this.onmessage?.({ data: JSON.stringify({
      sessionId, sequence: 0, cursor: 0, text: 'hello from the node\n', outputMode: 'redacted-complete-lines' }) }));
  }
  close() { this.readyState = 3; }
}
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

beforeEach(() => {
  localStorage.clear();
  host = document.body.appendChild(document.createElement('div')); root = createRoot(host);
  posts = []; asked = []; sockets = [];
  ticket = () => json({ ticket: 'a'.repeat(64), sessionId: SESSION, websocketPath: `/v1/workspaces/${WORKSPACE}/terminals/${SESSION}`,
    expiresAt: new Date(Date.now() + 30_000).toISOString() }, 201);
  start = () => json({}, 404);
  vi.stubGlobal('WebSocket', Socket);
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST') { posts.push(url); asked.push(JSON.parse(String(init.body)).commandId); return ticket(); }
    if (url.endsWith(`/runs/${RUN}/start`)) return start();
    if (url.endsWith(`/runs/${NEXT}/start`)) return json({ run: { runId: NEXT }, workload: { workspaceId: OTHER } });
    if (url.endsWith(`/runs/${NEXT}/result`)) return json({ runId: NEXT, state: 'running', commandId: NEXT_COMMAND });
    return url.endsWith(`/runs/${RUN}/result`) ? json({ runId: RUN, state: 'running', commandId: COMMAND }) : json({}, 404);
  }));
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

const byId = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`);
const settle = () => act(async () => { await new Promise((done) => setTimeout(done, 60)); });
const show = async (nodes: NodeItem[], over: object = {}) => {
  await act(async () => {
    root.render(<DesktopShell projectId="prj_1" nodes={nodes} nodesState="success" lastNodesFetchedAt={new Date()} runs={[run]} approvals={[]}
      workspaces={[workspace]} currentReviewerId="subject-1" onRefreshNodes={async () => undefined} onApprove={async () => undefined}
      onReject={async () => undefined} onChangeUser={() => undefined} onSwitchToPortalView={() => undefined}
      currentTheme="dark" onToggleTheme={() => undefined} {...over} />);
  });
  await settle();
};
const open = async (app: string) => { await act(async () => byId(`desktop-dock-tile-${app}`)!.click()); await settle(); };

describe('the terminal of the desktop', () => {
  it.each([['a ready Node', [ready()]], ['a Node the server said nothing about', [listed()]]])(
    'attaches to the running approved Run on %s', async (_name, nodes) => {
      await show(nodes);
      await open('terminal');
      expect(byId('terminal-binding-unavailable')).toBeNull();
      expect(posts).toEqual([TICKETS]);
      expect(sockets).toHaveLength(1);
      expect(byId('web-terminal-container')?.textContent).toContain('hello from the node');
    });

  it.each([
    ['quarantined', { availabilityReason: 'quarantined' }, '격리됨'],
    ['kill switch', { killSwitchEngaged: true }, '비상 정지'],
    ['draining', { status: 'draining', isDraining: true, availabilityReason: undefined }, '작업을 비우는 중'],
    ['observation only', { observationOnly: true, availabilityReason: undefined }, '관측 전용'],
    ['not schedulable', { schedulable: false, availabilityReason: undefined }, '배정을 막음'],
    ['stale from the start', { availabilityReason: 'heartbeat-stale' }, '최근 15초'],
  ])('asks for nothing when the server blocked the Node: %s', async (_name, over, reason) => {
    await show([{ ...ready(), ...over }]);
    await open('terminal');
    expect(byId('terminal-binding-unavailable')?.textContent).toContain(reason);
    expect(byId(`option-node-${A}`)?.textContent).toContain(reason);
    expect((byId(`option-node-${A}`) as HTMLOptionElement).disabled).toBe(true);
    expect(posts).toEqual([]);
  });

  it('offers only a Node that a ready Workspace can use, and asks for nothing on another', async () => {
    await show([ready(A), listed(B)], { workspaces: [{ ...workspace, targetNodeId: A }] });
    await open('terminal');
    const option = (id: string) => byId(`option-node-${id}`) as HTMLOptionElement;
    expect([option(A).disabled, option(B).disabled]).toEqual([false, true]);
    expect(option(B).textContent).toContain('준비된 워크스페이스가 없음');
    expect(posts).toEqual([TICKETS]);
    await show([ready(A), listed(B)], { workspaces: [] });
    expect([option(A).disabled, option(B).disabled]).toEqual([true, true]);
    await show([ready(A), listed(B)]);
    expect([option(A).disabled, option(B).disabled]).toEqual([false, false]);
  });

  it('shows the refusal of the server and opens no connection', async () => {
    ticket = () => json({ type: 'about:blank', title: 'x', status: 403, code: 'AUTH-0403', detail: 'x' }, 403);
    await show([ready()]);
    await open('terminal');
    expect(posts).toEqual([TICKETS]);
    expect(sockets).toEqual([]);
    expect(byId('terminal-error-alert')).not.toBeNull();
  });

  it('keeps an open terminal over one late report, but not over a real stop', async () => {
    await show([ready()]);
    await open('terminal');
    await show([{ ...ready(), availabilityReason: 'heartbeat-stale' }]);
    expect(byId('web-terminal-container')?.textContent).toContain('hello from the node');
    expect(posts).toHaveLength(1);
    await show([{ ...ready(), killSwitchEngaged: true }]);
    expect(byId('terminal-binding-unavailable')?.textContent).toContain('비상 정지');
  });

  it('attaches in the Workspace of the Run when there are several', async () => {
    const other = { ...workspace, id: OTHER };
    start = () => json({ run: { runId: RUN }, workload: { workspaceId: WORKSPACE } });
    await show([ready()], { workspaces: [other, workspace] });
    await open('terminal');
    expect(posts).toEqual([TICKETS]);
    expect(byId('web-terminal-container')?.textContent).toContain('hello from the node');
  });

  it('leaves the answer to the server when the Workspace of the Run is not told', async () => {
    await show([ready()], { workspaces: [workspace, { ...workspace, id: OTHER }] });
    await open('terminal');
    expect(posts).toEqual([TICKETS]);
  });

  it.each([['several Workspaces', true], ['one Workspace', false]])(
    'never asks again with the command of the earlier Run after another is picked: %s', async (_name, several) => {
      start = () => json({ run: { runId: RUN }, workload: { workspaceId: WORKSPACE } });
      await show([ready()], { runs: [{ ...run, id: NEXT, state: 'succeeded' }, run],
        workspaces: several ? [{ ...workspace, id: OTHER }, workspace] : [workspace] });
      await open('terminal');
      expect(asked).toEqual([COMMAND]);
      await act(async () => {
        const picker = byId('terminal-run-select') as HTMLSelectElement;
        picker.value = NEXT;
        picker.dispatchEvent(new Event('change', { bubbles: true }));
      });
      await settle();
      expect(asked).toEqual([COMMAND, NEXT_COMMAND]);
      expect(posts[1]).toBe(`/v1/workspaces/${several ? OTHER : WORKSPACE}/terminal-tickets`);
    });

  it('keeps the open terminal when a second Workspace appears', async () => {
    await show([ready()]);
    await open('terminal');
    await show([ready()], { workspaces: [workspace, { ...workspace, id: OTHER }] });
    expect(asked).toEqual([COMMAND]);
    expect(byId('web-terminal-container')?.textContent).toContain('hello from the node');
  });

  it('names no single Node when the server decides where the Run is', async () => {
    await show([ready(A), ready(B)]);
    await open('terminal');
    expect(byId('active-node-hostname')?.textContent).toBe('서버가 배정한 기기');
    expect(posts).toEqual([TICKETS]);
  });
});

describe('the approval counts', () => {
  it.each([[['approved', 'dispatched', 'pending'], '2건'], [['pending', 'rejected', 'expired'], '0건'], [[], '0건']])(
    'counts an approval whose Run has started as approved: %j', async (statuses, shown) => {
      await show([ready()], { approvals: statuses.map((status, n) => ({ id: `apr_${n}`, runId: RUN, projectId: 'prj_1', status,
        requestedBy: 'someone', requiredApprovals: 2, expiresAt: '2026-12-31T00:10:00Z' })) });
      await open('approvals');
      expect(byId('approved-count')?.textContent).toBe(shown);
    });
});

describe('the cluster overview of the desktop', () => {
  // The portal reads the resources of each Node separately; here nothing was measured.
  const seen = (secondsAgo = 2): NodeItem => ({ ...listed(A, secondsAgo),
    resourceObservation: { projectId: 'prj_1', usage: null, issues: [] } as unknown as NodeItem['resourceObservation'] });
  const badge = () => byId(`node-status-badge-${A}`)!.textContent;

  it('shows the state the list carries', async () => {
    await show([seen()]);
    await open('cluster-overview');
    expect(badge()).toContain('ONLINE');
    expect(badge()).not.toContain('UNKNOWN');
  });

  it('says unknown when the list was never read, and offline when the reports stopped', async () => {
    await show([seen()], { nodesState: 'loading', lastNodesFetchedAt: null });
    await open('cluster-overview');
    expect(badge()).toContain('UNKNOWN');
    await show([seen(90)]);
    expect(badge()).toContain('OFFLINE');
  });

  it('shows why the list could not be read, and claims nothing', async () => {
    await show([seen()], { nodesState: 'error', nodesError: 'the list was refused' });
    await open('cluster-overview');
    expect(byId('cluster-stale-warning')?.textContent).toContain('the list was refused');
    expect(badge()).toContain('UNKNOWN');
  });
});
