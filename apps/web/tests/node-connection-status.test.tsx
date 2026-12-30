// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { NodeItem } from '../src/contracts/types';
import { DesktopShell } from '../src/features/desktop/DesktopShell';
import { countConnectedNodes, nodeReportText, observedNode } from '../src/shared/api/nodeObservation';
import { Header } from '../src/shared/ui/Header';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const OBSERVED = '2026-12-31T00:01:00.000000+00:00';
const row = (n: number, secondsAgo: number, over: object = {}) => ({
  nodeId: `nod_01ARZ3NDEKTSV4RRFFQ69G5FA${n}`, status: 'online', heartbeatAuthenticated: true,
  lastHeartbeatAt: new Date(Date.parse(OBSERVED) - secondsAgo * 1000).toISOString(), ...over,
});
const list = (rows: object[], observedAt: unknown = OBSERVED) => rows.map((value) => observedNode(value, observedAt));
const NOW = Date.parse('2030-01-01T00:00:00Z'); // The browser clock is years off on purpose.
const read = (over: object = {}) => ({ failed: false, at: new Date(NOW), ...over });

describe('connected Node count', () => {
  it('counts only authenticated heartbeats that are fresh by the server clock', () => {
    const nodes = list([row(1, 2), row(2, 15), row(3, 16), row(4, 1, { heartbeatAuthenticated: false }), row(5, 1, { status: 'draining' })]);
    expect(countConnectedNodes(nodes, read(), NOW)).toEqual({ connected: 3, total: 5 });
    expect(countConnectedNodes([], read(), NOW)).toEqual({ connected: 0, total: 0 });
  });

  it('says nothing when the read failed, is old, or had no server clock', () => {
    const nodes = list([row(1, 2)]);
    expect(countConnectedNodes(nodes, read({ failed: true }), NOW)).toBeNull();
    expect(countConnectedNodes(nodes, read({ at: null }), NOW)).toBeNull();
    expect(countConnectedNodes(nodes, read(), NOW + 30_001)).toBeNull();
    expect(countConnectedNodes(list([row(1, 2)], null), read(), NOW)).toBeNull();
    expect(countConnectedNodes(list([row(1, -3)]), read(), NOW)).toBeNull();
  });

  it('counts a Node that has never reported as not connected and keeps the others', () => {
    const nodes = list([row(1, 2), row(2, 3), row(3, 0, { lastHeartbeatAt: null, heartbeatAuthenticated: false })]);
    expect(countConnectedNodes(nodes, read(), NOW)).toEqual({ connected: 2, total: 3 });
    expect(nodeReportText(nodes[2], true)).toBe('연결 안 됨 · 아직 상태를 보고한 적이 없음');
    expect(countConnectedNodes(nodes, read({ failed: true }), NOW)).toBeNull();
    expect(countConnectedNodes(nodes, read(), NOW + 30_001)).toBeNull();
  });

  it('describes one Node without calling an unauthenticated or old report a connection', () => {
    const [fresh, old, unproven] = list([row(1, 2), row(2, 90), row(3, 1, { heartbeatAuthenticated: false })]);
    expect(nodeReportText(fresh, true)).toMatch(/^연결됨 · 마지막 인증된 상태 보고 20/);
    expect(nodeReportText(old, true)).toMatch(/^연결 끊김/);
    expect(nodeReportText(unproven, true)).toMatch(/^연결 확인 안 됨/);
    expect(nodeReportText(fresh, false)).toMatch(/^지금 연결됐는지 확인할 수 없음/);
  });
});

describe('desktop and portal top bars', () => {
  let container: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    localStorage.clear();
    container = document.body.appendChild(document.createElement('div'));
    root = createRoot(container);
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('offline'));
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.restoreAllMocks();
  });
  const shell = (nodes: NodeItem[], over: object = {}) => act(async () => {
    root.render(<DesktopShell projectId="prj_1" nodes={nodes} nodesState="success" lastNodesFetchedAt={new Date()} runs={[]} approvals={[]}
      workspaces={[]} currentReviewerId="subject-1" onRefreshNodes={async () => undefined} onApprove={async () => undefined}
      onReject={async () => undefined} onChangeUser={() => undefined} onSwitchToPortalView={() => undefined}
      currentTheme="dark" onToggleTheme={() => undefined} {...over} />);
  });
  const shown = () => container.querySelector('[data-testid="desktop-node-connection"]')!.textContent;

  it('shows the real count, and says so when it cannot be told', async () => {
    const nodes = list([row(1, 2), row(2, 60)]);
    await shell(nodes);
    expect(shown()).toBe('기기 2대 중 1대 연결됨');
    expect(container.querySelector('header')!.textContent).not.toMatch(/RTT|Schedulable/);
    await shell(nodes, { nodesState: 'error' });
    expect(shown()).toBe('기기 연결을 확인할 수 없음');
    await shell([], { nodesState: 'loading', lastNodesFetchedAt: null });
    expect(shown()).toBe('기기 연결 확인 중');
  });

  it('lets the signed-in operator use the console window of the desktop', async () => {
    await shell(list([row(1, 2)]));
    await act(async () => {
      container.querySelector<HTMLButtonElement>('button[aria-label="실행 또는 활성화: 보안 설정"]')!.click();
    });
    expect(container.querySelector('[data-testid="containment-approval-panel"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="admin-auth-required-notice"]')).toBeNull();
    expect(container.querySelector<HTMLButtonElement>('[data-testid="containment-propose"]')!.disabled).toBe(false);
  });

  it('offers files in the portal menu and reports an unreadable Node list', async () => {
    const select = vi.fn();
    await act(async () => {
      root.render(<Header currentTheme="dark" onToggleTheme={() => undefined} activeTab="dashboard" onSelectTab={select} nodesUnavailable />);
    });
    expect(container.textContent).toContain('클러스터: 확인할 수 없음 Node 가동 중');
    await act(async () => { container.querySelector<HTMLButtonElement>('[data-testid="header-tab-files"]')!.click(); });
    expect(select).toHaveBeenCalledWith('files');
  });
});
