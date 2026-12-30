/** @vitest-environment happy-dom */
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ContainmentApprovalControl } from '../src/features/admin/ContainmentApprovalControl';
import * as client from '../src/shared/api/client';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

describe('ContainmentApprovalControl screen sequence', () => {
  let container: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.restoreAllMocks();
  });

  it('creates a proposal, votes through challenge and executes only when approved', async () => {
    const nodeId = 'nod_0123456789ABCDEFGHJKMNPQRS';
    const approvalId = crypto.randomUUID();
    const base: any = {
      approvalId, operation: 'drain', nodeId, expectedVersion: 3, gateVersion: 1,
      reasonCode: 'maintenance', contentDigest: 'a'.repeat(64), expiresAt: '2026-12-30T00:05:00Z',
      requiredApprovals: 2,
    };
    const calls: string[] = [];
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      calls.push(url);
      if (url === '/v1/operations/containment-approvals') return { ...base, status: 'pending' };
      if (url.endsWith('/challenge')) return { nonce: 'n'.repeat(64), contentDigest: base.contentDigest };
      if (url.endsWith('/decision')) return { ...base, status: 'approved' };
      if (url.endsWith('/drain')) return { operation: 'drain', control: {} };
      throw new Error(`unexpected ${url}`);
    });
    const executed = vi.fn();
    await act(async () => {
      root.render(<ContainmentApprovalControl
        operation="drain" nodeId={nodeId} expectedVersion={3} reasonCode="maintenance"
        autoExecute onExecuted={executed}
      />);
    });
    const click = async (testId: string) => {
      await act(async () => {
        (container.querySelector(`[data-testid="${testId}"]`) as HTMLButtonElement).click();
        await Promise.resolve();
      });
    };
    await click(`containment-propose-drain:${nodeId}`);
    expect(container.querySelector(`[data-testid="containment-execute-drain:${nodeId}"]`)).toBeNull();
    await click(`containment-approve-drain:${nodeId}`);
    await click(`containment-execute-drain:${nodeId}`);
    expect(calls).toEqual([
      '/v1/operations/containment-approvals',
      expect.stringContaining('/challenge'),
      expect.stringContaining('/decision'),
      expect.stringContaining('/drain'),
    ]);
    expect(executed).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain('실제 정지·복구는 관측과 영수증으로 확인합니다');
  });
});
