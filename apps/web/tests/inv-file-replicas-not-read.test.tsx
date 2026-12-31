// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { InvFileExplorer } from '../src/features/desktop/InvFileExplorer';
import { mapWorkspaceFilesToInvItems } from '../src/shared/api/workspaceEditObservation';

const [checkedOut] = mapWorkspaceFilesToInvItems({
  checkoutId: '55555555-5555-4555-8555-555555555555', revision: 1, sha256: 'e'.repeat(64),
  snapshot: { format: 'workspace-snapshot:1', workspaceId: 'wsp_0123456789ABCDEFGHJKMNPQRS', directories: [], files: [
    { path: 'main.py', executable: false, sha256: 'f'.repeat(64), sizeBytes: 15, dataBase64: 'cHJpbnQoJ2hlbGxvJykK' }] },
} as any);
const copy = (nodeId: string, status: string) => ({ nodeId, nodeHostname: nodeId, status, localPath: '/x', updatedAt: '2026-09-21T00:00:00Z' });

describe('copies of a file in the explorer', () => {
  let container: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => { act(() => root.unmount()); container.remove(); });

  const byId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
  async function show(more: object = {}) {
    const file = { ...checkedOut, ...more } as any;
    await act(async () => { root.render(<InvFileExplorer initialNamespace="workspaces" initialUri="inv://workspaces" initialFiles={[file]} />); });
    return byId(`file-row-${file.uri}`)!;
  }

  it('claims neither missing copies nor temporary storage when nobody read them', async () => {
    const row = await show();
    const detail = byId('file-detail-pane')!;
    for (const claim of ['저하', '0/1', '임시 저장', 'Degraded', 'Healthy', 'internal']) {
      expect(row.textContent + detail.textContent!).not.toContain(claim);
    }
    expect(byId('replica-degradation-badge')).toBeNull();
    expect(byId('replica-healthy-badge')).toBeNull();
    expect(row.textContent).toContain('복제본 확인하지 않음');
    expect(row.querySelector('[aria-label="복제본 상태: 확인하지 않음"]')).not.toBeNull();
    expect(byId('replica-not-read')!.textContent).toBe('확인하지 않음 (Not checked)');
    expect(detail.textContent).toContain('고정 여부 확인하지 않음');
  });

  it('still shows copies that were read and are too few', async () => {
    const row = await show({ replicas: [copy('a', 'healthy'), copy('b', 'unreachable')], requiredReplicas: 2, isPinned: false });
    expect(row.textContent).toContain('1/2 복제본 (저하)');
    expect(byId('replica-degradation-badge')!.textContent).toContain('1/2 Replicas Available (Degraded)');
    expect(byId('file-detail-pane')!.textContent).toContain('임시 저장');
  });

  it('counts a read empty list as missing copies', async () => {
    expect((await show({ replicas: [], requiredReplicas: 1 })).textContent).toContain('0/1 복제본 (저하)');
  });

  it('still shows copies that were read and are enough', async () => {
    const row = await show({ replicas: [copy('a', 'healthy'), copy('b', 'healthy')], requiredReplicas: 2, isPinned: true });
    expect(row.textContent).toContain('2/2 복제본 (정상)');
    expect(byId('replica-healthy-badge')!.textContent).toContain('2/2 Replicas Healthy');
    expect(byId('file-detail-pane')!.textContent).toContain('고정(Pinned');
  });
});
