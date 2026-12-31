import { beforeEach, expect, it, vi } from 'vitest';
import type { ShardObservation } from '../src/contracts/types';
import { apiClient } from '../src/shared/api/client';
import { fetchShardObservation, fetchShardObservationIfSplit, shardRows, shardRefreshNotice } from '../src/shared/api/shardObservation';

vi.mock('../src/shared/api/client', () => ({ apiClient: vi.fn() }));
const api = vi.mocked(apiClient);
beforeEach(() => { api.mockReset(); });
const view = (): ShardObservation => ({
  planId: 'plan', parentRunId: 'parent', rootPlanId: 'plan', sourcePlanId: null,
  generation: 0, parentState: 'running', aggregateManifestSha256: null,
  shardCount: 1, allPhysicallyStopped: false, allSucceeded: false,
  resultManifest: null, resultManifestSha256: null,
  shards: [{ index: 0, runId: 'child', nodeId: 'node', state: 'running', phase: 'uncertain', evidenceId: null }],
});

it('refreshes through the scoped observation endpoint', async () => {
  api.mockResolvedValue(view());
  expect((await fetchShardObservation('project', 'parent')).shards).toHaveLength(1);
  expect(api).toHaveBeenCalledExactlyOnceWith('/v1/projects/project/runs/parent/shards');
});
it('does not infer attempts or resource release from a stop phase', () => {
  const v = view(); v.shards[0] = { ...v.shards[0], phase: 'stopped', state: 'failed', evidenceId: 'evidence' };
  const row = shardRows(v)[0];
  expect(row.physicallyStopped).toBe(true);
  expect(row.verified).toBe(false);
  expect(row.attempt).toBeUndefined();
  expect(row.resourceReleasePending).toBeUndefined();
});
it('uses canonical shards even when a legacy items array disagrees', () => {
  const v = view(); v.items = []; expect(shardRows(v)).toHaveLength(1);
});
it('represents a new empty observation without retaining old rows', () => {
  const v = view(); expect(shardRows(v)).toHaveLength(1);
  v.shards = []; expect(shardRows(v)).toEqual([]);
});
it('does not report receipt arrival or complete resource return from refresh alone', () => {
  expect(shardRefreshNotice(view())).toContain('아직');
  expect(shardRefreshNotice({ ...view(), allPhysicallyStopped: true })).toContain('Run에서 확인');
});
it.each(['different-parent', null])('rejects mismatched parent %s', async parentRunId => {
  api.mockResolvedValue({ ...view(), parentRunId });
  await expect(fetchShardObservation('project', 'parent')).rejects.toThrow();
});
it('does not fallback or report success after denied access', async () => {
  api.mockRejectedValue(new Error('403'));
  await expect(fetchShardObservation('project', 'parent')).rejects.toThrow('403');
  expect(api).toHaveBeenCalledTimes(1);
});
const notSplit = { problem: { status: 404, code: 'RES-0004', detail: 'Shard parent not found' } };
it('takes the shard 404 as an ordinary Run only after reading that Run', async () => {
  api.mockRejectedValueOnce(notSplit).mockResolvedValueOnce({ runId: 'parent', projectId: 'project' });
  await expect(fetchShardObservationIfSplit('project', 'parent')).resolves.toBeNull();
  expect(api.mock.calls.map(([path]) => path)).toEqual(['/v1/projects/project/runs/parent/shards', '/v1/projects/project/runs/parent']);
});
it.each([
  ['a refused Run', { problem: { status: 403, code: 'AUTH-0030', detail: 'Project permission is unavailable' } }],
  ['a Run that is not shown here', { problem: { status: 404, code: 'RES-0004', detail: 'Run not found' } }],
  ['a server fault', { problem: { status: 500, code: 'SYS-0001', detail: 'x' } }],
])('keeps the failure when the Run read gives %s', async (_name, error) => {
  api.mockRejectedValueOnce(notSplit).mockRejectedValueOnce(error);
  await expect(fetchShardObservationIfSplit('project', 'parent')).rejects.toBe(error);
});
it('keeps the 404 when another Run is answered', async () => {
  api.mockRejectedValueOnce(notSplit).mockResolvedValueOnce({ runId: 'other', projectId: 'project' });
  await expect(fetchShardObservationIfSplit('project', 'parent')).rejects.toBe(notSplit);
});
it.each([
  { problem: { status: 403, code: 'AUTH-0030', detail: 'Shard parent not found' } },
  { problem: { status: 500, code: 'SYS-0001', detail: 'Shard parent not found' } },
  { problem: { status: 404, code: 'RES-0004', detail: 'Shard plan not found' } },
  { problem: { status: 404, code: 'HTTP-404', detail: 'Not Found' } },
  new TypeError('Failed to fetch'),
])('never excuses another shard failure (%#)', async (error) => {
  api.mockRejectedValue(error);
  await expect(fetchShardObservationIfSplit('project', 'parent')).rejects.toBe(error);
  expect(api).toHaveBeenCalledTimes(1);
});
it('does not invent a project identifier', async () => {
  await expect(fetchShardObservation('', 'parent')).rejects.toThrow();
  expect(api).not.toHaveBeenCalled();
});
