import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as client from '../src/shared/api/client';
import {
  decideContainmentApproval,
  executeContainmentApproval,
  proposeContainmentApproval,
} from '../src/shared/api/containmentApprovals';
import type { ContainmentApprovalView } from '../../../packages/contracts-ts/src';

const approval: ContainmentApprovalView = {
  approvalId: crypto.randomUUID(), operation: 'drain', nodeId: 'nod_0123456789ABCDEFGHJKMNPQRS',
  expectedVersion: 3, gateVersion: 1, reasonCode: 'maintenance', contentDigest: 'a'.repeat(64),
  status: 'approved', expiresAt: '2026-12-30T00:05:00Z', requiredApprovals: 2,
};

describe('containment two-person approval API', () => {
  beforeEach(() => vi.restoreAllMocks());

  it('proposes the exact operation, node, version and reason', async () => {
    const api = vi.spyOn(client, 'apiClient').mockResolvedValue(approval);
    await proposeContainmentApproval({
      operation: 'drain', nodeId: approval.nodeId, expectedVersion: 3, reasonCode: 'maintenance',
    }, 'proposal-key');
    expect(api).toHaveBeenCalledWith('/v1/operations/containment-approvals', expect.objectContaining({
      method: 'POST', expectedStatus: 201, idempotencyKey: 'proposal-key',
      body: JSON.stringify({
        operation: 'drain', nodeId: approval.nodeId, expectedVersion: 3, reasonCode: 'maintenance',
      }),
    }));
  });

  it('binds a fresh challenge nonce and content digest to the decision', async () => {
    const api = vi.spyOn(client, 'apiClient')
      .mockResolvedValueOnce({ nonce: 'n'.repeat(64), contentDigest: approval.contentDigest })
      .mockResolvedValueOnce(approval);
    await decideContainmentApproval(approval.approvalId, 'approve', 'vote-key');
    expect(api.mock.calls[0][0]).toContain('/challenge');
    expect(api.mock.calls[0][1]).toMatchObject({ method: 'POST', body: '{}' });
    expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({
      decision: 'approve', contentDigest: approval.contentDigest, nonce: 'n'.repeat(64),
    });
  });

  it.each([
    ['kill', 202], ['clear', 200], ['drain', 202], ['resume', 200], ['quarantine', 202],
  ] as const)('executes %s with HTTP %s and the approved scope', async (operation, status) => {
    const current: ContainmentApprovalView = {
      ...approval, operation, nodeId: operation === 'kill' || operation === 'clear' ? null : approval.nodeId,
      ...(operation === 'quarantine' ? { quarantine: {
        mode: 'quarantine-before-revoke', certificate: 'b'.repeat(64), channelVersion: 4,
        stoppedInterval: 'after-container-stop-without-floor',
      } } : {}),
    };
    const api = vi.spyOn(client, 'apiClient').mockResolvedValue({ operation });
    await executeContainmentApproval(current, 'execute-key', current.quarantine);
    const [url, options] = api.mock.calls[0];
    expect(options).toMatchObject({ method: 'POST', expectedStatus: status, idempotencyKey: 'execute-key' });
    expect(url).toBe(operation === 'kill' ? '/v1/operations/kill-switch'
      : operation === 'clear' ? '/v1/operations/kill-switch/clear'
      : `/v1/nodes/${approval.nodeId}/${operation}`);
    expect(JSON.parse(String(options?.body))).toMatchObject({
      expectedVersion: 3, reasonCode: 'maintenance', approvalId: approval.approvalId,
    });
    if (operation === 'quarantine') expect(JSON.parse(String(options?.body)).quarantine).toEqual(current.quarantine);
  });
});
