// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntranetDeploymentView } from '@/features/deployment/IntranetDeploymentView';
import { ResourceExplorer } from '@/features/desktop/ResourceExplorer';
import { PlacementSimulator } from '@/features/placement/PlacementSimulator';
import { RunDetail } from '@/features/runs/RunDetail';
import * as kernel from '@/shared/api/kernelMutations';
import { setSessionOwner } from '@/shared/api/sessionOwner';
import * as shards from '@/shared/api/shardObservation';
import * as resume from '@/shared/api/workspaceResume';

const GIB = 1024 ** 3;
const amount = (cpuMillicores: number, ramBytes: number) => ({ cpuMillicores, ramBytes, gpuDevices: 0 });
const capacity = (poolId: string, spare: object, total: object, active = 1) => ({
  poolId, name: poolId, memberCount: 2, activeMemberCount: active, totalOffered: total, spareNow: spare,
  largestSingleNode: total, nodes: [], note: '', units: {}, unmeasuredNodes: [],
});
const release = (releaseId: string, version: string) => ({
  releaseId, version, componentCount: 1, manifestSha256: 'a'.repeat(64), createdAt: '2026-12-31T00:00:00Z',
  components: [{ name: `part-of-${version}`, kind: 'service', digest: 'b'.repeat(64) }],
  operatorSignOff: false, operatorSignOffBlockedBy: 'release-acceptance-prerequisites-unavailable',
  requiredDistinctOperatorCount: 2, confirmedOperatorCount: 0, matchingAcceptedUserCount: 0, acceptanceCount: 0,
});

let host: HTMLDivElement;
let root: Root;
let asked: string[];
/** Answers by path; a held path answers when the test lets it. */
let routes: Record<string, unknown>;
let held: Map<string, () => void>;
const hold = (path: string) => { held.set(path, () => undefined); };
const answer = (path: string) => act(async () => { held.get(path)!(); await Promise.resolve(); });

beforeEach(() => {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  asked = [];
  held = new Map();
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: any) => {
    const path = String(input).split('?')[0];
    asked.push(path);
    if (held.has(path)) await new Promise<void>((done) => held.set(path, done));
    const body = routes[path];
    return new Response(JSON.stringify(body ?? { title: 'x', status: 404, code: 'RES-0004', detail: 'none' }), {
      status: body ? 200 : 404, headers: { 'Content-Type': body ? 'application/json' : 'application/problem+json' },
    });
  });
});
afterEach(() => { act(() => root.unmount()); host.remove(); vi.restoreAllMocks(); });

const show = async (element: React.ReactElement) => { await act(async () => { root.render(element); }); };
const at = <T extends HTMLElement>(id: string) => host.querySelector(`[data-testid="${id}"]`) as T | null;
const press = (name: string) => act(async () => {
  [...host.querySelectorAll('button')].find((button) => button.textContent!.includes(name))!.click();
});

describe('the pool list on the placement tab', () => {
  beforeEach(() => {
    routes = {
      '/v1/pools': { count: 2, items: [
        { poolId: 'pol_1', projectId: 'prj_1', name: 'first', status: 'active', memberCount: 2 },
        { poolId: 'pol_2', projectId: 'prj_1', name: 'second', status: 'active', memberCount: 1 },
      ] },
      '/v1/pools/pol_1/capacity': capacity('pol_1', amount(3000, 4 * GIB), amount(8000, 16 * GIB)),
      '/v1/pools/pol_2/capacity': capacity('pol_2', amount(5000, 6 * GIB), amount(6000, 10 * GIB)),
    };
  });

  it('shows every pool the server lists and the capacity of the chosen one', async () => {
    await show(<PlacementSimulator nodes={[]} />);
    expect(asked).toContain('/v1/pools');
    expect(host.textContent).toContain('first (2 노드)');
    expect(host.textContent).toContain('second (1 노드)');
    expect(host.textContent).toContain('3 / 8 Cores');
    await press('second');
    expect(host.textContent).toContain('5 / 6 Cores');
    expect(host.textContent).not.toContain('3 / 8 Cores');
  });

  it('does not show the numbers of the pool chosen before while the new ones are read', async () => {
    await show(<PlacementSimulator nodes={[]} />);
    hold('/v1/pools/pol_2/capacity');
    await press('second');
    expect(at('pool-capacity-loading')).not.toBeNull();
    expect(host.textContent).not.toContain('3 / 8 Cores');
  });

  it('does not let a late answer for the first pool replace the second', async () => {
    hold('/v1/pools/pol_1/capacity');
    await show(<PlacementSimulator nodes={[]} />);
    await press('second');
    expect(host.textContent).toContain('5 / 6 Cores');
    await answer('/v1/pools/pol_1/capacity');
    expect(host.textContent).toContain('5 / 6 Cores');
    expect(host.textContent).not.toContain('3 / 8 Cores');
  });

  it('does not round what is left up to more than there is', async () => {
    routes['/v1/pools/pol_1/capacity'] = capacity('pol_1', amount(500, 0.5 * GIB), amount(1500, 1.5 * GIB));
    await show(<PlacementSimulator nodes={[]} />);
    expect(host.textContent).toContain('0.5 / 1.5 Cores');
    expect(host.textContent).toContain('0.5 / 1.5 GB');
    routes['/v1/pools/pol_2/capacity'] = capacity('pol_2', amount(1999, 2 * GIB - 1), amount(2000, 2 * GIB));
    await press('second');
    expect(host.textContent).toContain('1.99 / 2 Cores');
    expect(host.textContent).toContain('1.99 / 2 GB');
  });

  it('does not let a late failure for the first pool cover the second', async () => {
    delete routes['/v1/pools/pol_1/capacity'];
    hold('/v1/pools/pol_1/capacity');
    await show(<PlacementSimulator nodes={[]} />);
    await press('second');
    await answer('/v1/pools/pol_1/capacity');
    expect(at('pool-capacity-error')).toBeNull();
    expect(host.textContent).toContain('5 / 6 Cores');
  });

  it('keeps the preview of the pool that is chosen', async () => {
    const preview = (poolId: string, candidateCount: number) => ({ poolId, candidates: [], candidateCount, units: {} });
    routes['/v1/pools/pol_1/placement-preview'] = preview('pol_1', 7);
    routes['/v1/pools/pol_2/placement-preview'] = preview('pol_2', 3);
    await show(<PlacementSimulator nodes={[]} />);
    expect(host.textContent).toContain('적격 노드 7대 확인 (풀: pol_1)');
    hold('/v1/pools/pol_2/placement-preview');
    await press('second');
    expect(host.textContent).not.toContain('적격 노드 7대');
    await answer('/v1/pools/pol_2/placement-preview');
    held.clear();
    hold('/v1/pools/pol_1/placement-preview');
    await press('first');
    await press('second');
    await answer('/v1/pools/pol_1/placement-preview');
    expect(host.textContent).toContain('적격 노드 3대 확인 (풀: pol_2)');
  });
});

describe('the release list on the deployment tab', () => {
  const view = () => <IntranetDeploymentView currentUser={{ id: 'u', name: 'U', role: 'operator' }} />;
  beforeEach(() => {
    const [one, two, three] = [release('rel_1', '1.0'), release('rel_2', '2.0'), release('rel_3', '3.0')];
    routes = {
      '/v1/release-manifests': { items: [one, two, three], nextCursor: null },
      '/v1/release-manifests/rel_1': { release: one, acceptances: [] },
      '/v1/release-manifests/rel_2': { release: two, acceptances: [] },
      '/v1/release-manifests/rel_3': { release: three, acceptances: [] },
    };
  });
  const choose = (id: string) => act(async () => {
    const select = at<HTMLSelectElement>('deployment-release-selector')!;
    select.value = id;
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });

  it('lists every release and shows the parts of the chosen one', async () => {
    await show(view());
    expect(at<HTMLSelectElement>('deployment-release-selector')!.options.length).toBe(3);
    expect(at('server-release-version')!.textContent).toBe('1.0');
    await choose('rel_2');
    expect(at('server-release-version')!.textContent).toBe('2.0');
    expect(at('server-components-list')!.textContent).toContain('part-of-2.0');
  });

  it('keeps the release that is chosen when an earlier answer arrives late', async () => {
    await show(view());
    hold('/v1/release-manifests/rel_2');
    await choose('rel_2');
    await choose('rel_3');
    await answer('/v1/release-manifests/rel_2');
    expect(at<HTMLSelectElement>('deployment-release-selector')!.value).toBe('rel_3');
    expect(at('server-release-version')!.textContent).toBe('3.0');
  });

  it('clears the earlier release at once and drops its late failure', async () => {
    delete routes['/v1/release-manifests/rel_2'];
    await show(view());
    hold('/v1/release-manifests/rel_2');
    await choose('rel_2');
    expect(at('server-release-version')).toBeNull();
    await choose('rel_3');
    await answer('/v1/release-manifests/rel_2');
    expect(host.querySelector('[role="alert"]')).toBeNull();
    expect(at('server-release-version')!.textContent).toBe('3.0');
  });

  it('still says why when the chosen release cannot be read', async () => {
    delete routes['/v1/release-manifests/rel_2'];
    await show(view());
    await choose('rel_2');
    expect(host.querySelector('[role="alert"]')!.textContent).toContain('404 Not Found');
    expect(at('server-release-version')).toBeNull();
  });
});

describe('the inspected Node on the resources screen', () => {
  const node = (id: string) => ({ id, hostname: `host-${id}`, status: 'online', os: 'linux', schedulable: true }) as any;
  const view = (projectId: string | undefined = 'prj_1') => (
    <ResourceExplorer nodes={[node('nod_1'), node('nod_2')]} initialTab="nodes" projectId={projectId} />);
  const usagePath = (id: string) => `/v1/projects/prj_1/nodes/${id}/resource-usage`;
  const usage = (nodeId: string, capacity: number) => ({
    source: 'execution-kernel', nodeId, stateAsOf: null,
    resources: [{ resourceId: `res_${nodeId}`, kind: 'cpu', unit: 'millicores', capacity, offered: capacity, reserved: null, spare: null, measured: false, observedAt: null }],
  });
  const detail = (nodeId: string) => ({
    node: { nodeId, hostname: `detail-of-${nodeId}`, osType: 'linux', status: 'active', labels: {}, lastHeartbeatAt: null }, capabilities: [],
  });
  const choose = (id: string) => act(async () => {
    const select = at<HTMLSelectElement>('node-selector')!;
    select.value = id;
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });
  beforeEach(() => {
    routes = {
      '/v1/nodes/nod_1': detail('nod_1'), '/v1/nodes/nod_2': detail('nod_2'),
      [usagePath('nod_1')]: usage('nod_1', 1111), [usagePath('nod_2')]: usage('nod_2', 2222),
    };
  });

  it('does not put the late numbers of the first Node under the name of the second', async () => {
    hold(usagePath('nod_1'));
    await show(view());
    await choose('nod_2');
    expect(at('node-resource-row-cpu')!.textContent).toContain('2222');
    await answer(usagePath('nod_1'));
    expect(at('node-resource-usage-section')!.textContent).toContain('/nodes/nod_2/');
    expect(at('node-resource-row-cpu')!.textContent).toContain('2222');
  });

  it('does not let a late usage failure of the first Node cover the second', async () => {
    delete routes[usagePath('nod_1')];
    hold(usagePath('nod_1'));
    await show(view());
    await choose('nod_2');
    await answer(usagePath('nod_1'));
    expect(at('node-resource-usage-error')).toBeNull();
    expect(at('node-resource-row-cpu')!.textContent).toContain('2222');
  });

  it('keeps the detail of the chosen Node when the earlier one arrives late', async () => {
    hold('/v1/nodes/nod_1');
    await show(view());
    await choose('nod_2');
    expect(host.textContent).toContain('detail-of-nod_2');
    await answer('/v1/nodes/nod_1');
    expect(host.textContent).toContain('detail-of-nod_2');
    expect(host.textContent).not.toContain('detail-of-nod_1');
  });

  it('does not let a late detail failure of the first Node cover the second', async () => {
    delete routes['/v1/nodes/nod_1'];
    hold('/v1/nodes/nod_1');
    await show(view());
    await choose('nod_2');
    await answer('/v1/nodes/nod_1');
    expect(at('node-detail-error')).toBeNull();
    expect(host.textContent).toContain('detail-of-nod_2');
  });

  it('takes the earlier detail away while the next Node is read', async () => {
    await show(view());
    expect(host.textContent).toContain('detail-of-nod_1');
    hold('/v1/nodes/nod_2');
    await choose('nod_2');
    expect(at('node-detail-loading')).not.toBeNull();
    expect(host.textContent).not.toContain('detail-of-nod_1');
  });
});

describe('a request that ends after another Run was opened', () => {
  const run = (id: string, state = 'failed') => ({
    id, projectId: 'prj_1', state, status: state, version: 3, attempt: 1, createdAt: '2026-12-31T00:00:00Z',
    resourceRequest: { cpuMillis: 1000, memoryBytes: GIB },
  }) as any;
  const refreshed = vi.fn();
  const open = (id: string, state?: string) => show(<RunDetail run={run(id, state)} onBack={() => {}} onRefreshRun={refreshed} />);
  const click = (id: string) => act(async () => { at(id)!.click(); });
  const retryPath = '/v1/projects/prj_1/runs/run_1/model-retries';
  const retried = (parentRunId: string, runId: string) => ({
    rootRunId: parentRunId, parentRunId, generation: 1, run: { runId, tenantId: 'tnt', projectId: 'prj_1', state: 'planned', version: 1, attempt: 1 },
    placement: { runId, nodeId: 'nod_1', snapshotId: 'snp_1', policyVersion: 'model-retry:1', leases: [] }, requiresFrozenInputAndApproval: true,
  });
  beforeEach(() => { routes = {}; refreshed.mockClear(); });

  /** Holds every read of a path until it is answered, with what the routes say then. */
  const holdEvery = (path: string) => {
    const waiting: Array<() => void> = [];
    let holding = true;
    const fetched = vi.mocked(globalThis.fetch);
    const rest = fetched.getMockImplementation()!;
    fetched.mockImplementation(async (input: any, init?: any) => {
      if (holding && String(input).split('?')[0] === path) await new Promise<void>((done) => waiting.push(done));
      return rest(input, init);
    });
    return {
      stop: () => { holding = false; },
      answer: () => act(async () => { holding = false; expect(waiting.length).toBeGreaterThan(0); waiting.forEach((done) => done()); }),
    };
  };

  describe('model retry', () => {
    const button = () => at<HTMLButtonElement>('model-retry-prepare-btn')!;
    it('shows its child Run on the Run that asked, not on the one opened since', async () => {
      routes[retryPath] = retried('run_1', 'run_child_1');
      hold(retryPath);
      await open('run_1');
      await click('model-retry-prepare-btn');
      await open('run_2');
      expect(button().disabled).toBe(false);
      await answer(retryPath);
      expect(at('model-retry-success-banner')).toBeNull();
      // The server did it, so the lists are read again and the Run that asked still says so.
      expect(refreshed).toHaveBeenCalledTimes(1);
      await open('run_1');
      expect(at('model-retry-success-banner')!.textContent).toContain('run_child_1');
    });

    it('still says it is being prepared when that Run is opened again before the answer', async () => {
      routes[retryPath] = retried('run_1', 'run_child_1');
      hold(retryPath);
      await open('run_1');
      await click('model-retry-prepare-btn');
      await open('run_2');
      await open('run_1');
      expect(button().disabled).toBe(true);
      await answer(retryPath);
      expect(button().disabled).toBe(false);
      expect(at('model-retry-success-banner')!.textContent).toContain('run_child_1');
    });

    it('does not show the failure of one Run on another', async () => {
      hold(retryPath);
      await open('run_1');
      await click('model-retry-prepare-btn');
      await open('run_2');
      await answer(retryPath);
      expect(at('model-retry-error-alert')).toBeNull();
      await open('run_1');
      expect(at('model-retry-error-alert')).not.toBeNull();
    });
  });

  describe('resume', () => {
    let finish: Record<string, (value: any) => void>;
    let fail: Record<string, (reason: Error) => void>;
    let submitted: any[];
    beforeEach(() => {
      finish = {}; fail = {}; submitted = [];
      vi.spyOn(resume, 'createWorkspaceResumeOperation').mockImplementation(async (input: any) => ({ ...input, resumeId: `rsm_${input.runId}` }) as any);
      vi.spyOn(resume, 'submitWorkspaceResume').mockImplementation((operation: any) => new Promise((done, refuse) => {
        submitted.push(operation);
        finish[operation.runId] = done;
        fail[operation.runId] = refuse;
      }));
    });
    const button = () => at<HTMLButtonElement>('resume-prepare')!;
    const approved = (runId: string, approvalId: string) => act(async () => { finish[runId]({ approval: { approvalId } }); });

    it('shows the approval number on the Run it belongs to only', async () => {
      await open('run_1', 'recovering');
      await click('resume-prepare');
      await open('run_2', 'recovering');
      expect(button().disabled).toBe(false);
      await approved('run_1', 'apr_of_run_1');
      expect(host.textContent).not.toContain('apr_of_run_1');
      expect(refreshed).toHaveBeenCalledTimes(1);
      await open('run_1', 'recovering');
      expect(host.textContent).toContain('apr_of_run_1');
    });

    it('does not show the failure of one Run on another', async () => {
      await open('run_1', 'recovering');
      await click('resume-prepare');
      await open('run_2', 'recovering');
      await act(async () => { fail.run_1(new Error('refused for run_1')); });
      expect(host.textContent).not.toContain('refused for run_1');
      await open('run_1', 'recovering');
      expect(host.textContent).toContain('refused for run_1');
    });

    it('keeps each Run its own request when both are asked for', async () => {
      await open('run_1', 'recovering');
      await click('resume-prepare');
      await open('run_2', 'recovering');
      await click('resume-prepare');
      expect(submitted.map((one) => one.runId)).toEqual(['run_1', 'run_2']);
      await approved('run_1', 'apr_of_run_1');
      expect(button().disabled).toBe(true);
      await approved('run_2', 'apr_of_run_2');
      expect(button().disabled).toBe(false);
      expect(host.textContent).toContain('apr_of_run_2');
      expect(host.textContent).not.toContain('apr_of_run_1');
    });
  });

  describe('the shards', () => {
    const observed = (parentRunId: string) => ({ planId: `pln_${parentRunId}`, parentRunId, shards: [], allPhysicallyStopped: false }) as any;
    let refuse: (reason: Error) => void;
    beforeEach(() => {
      vi.spyOn(shards, 'fetchShardObservationIfSplit').mockImplementation(async (_project, runId) => observed(runId));
      vi.spyOn(kernel, 'cancelKernelRun').mockImplementation(() => new Promise((_done, fail) => { refuse = fail; }));
    });
    const named = (name: string) => [...host.querySelectorAll('button')].find((button) => button.textContent!.includes(name))!;

    it('reports a failed cancel of all shards on the Run it was asked for only', async () => {
      await open('run_1', 'running');
      await click('tab-shards');
      await press('전체 샤드 일괄 취소');
      await open('run_2', 'running');
      expect(named('일괄 취소').disabled).toBe(false);
      await act(async () => { refuse(new Error('refused for run_1')); });
      expect(host.textContent).not.toContain('refused for run_1');
      await open('run_1', 'running');
      expect(host.textContent).toContain('refused for run_1');
      await open('run_2', 'running');
      expect(host.textContent).not.toContain('refused for run_1');
    });

    it('does not report a failed shard refresh of the earlier Run', async () => {
      const pending = (id: string) => show(<RunDetail run={{ ...run(id, 'cancelled'), resourceReleasePending: true }} onBack={() => {}} />);
      await pending('run_1');
      vi.mocked(shards.fetchShardObservationIfSplit).mockImplementationOnce(() => new Promise((_done, fail) => { refuse = fail; }));
      await press('자원 회수 상태 동기화');
      await pending('run_2');
      expect(named('동기화').disabled).toBe(false);
      await act(async () => { refuse(new Error('no answer')); });
      expect(at('run-reclaim-notice')).toBeNull();
    });
  });

  describe('cancelling the Run', () => {
    let refuse: (reason: Error) => void;
    let accept: () => void;
    const cancel = vi.fn(() => new Promise<void>((done, fail) => { accept = done; refuse = fail; }));
    const openToCancel = (id: string, state = 'running') => show(
      <RunDetail run={run(id, state)} onBack={() => {}} onCancelRun={cancel} />);
    const ask = async () => {
      await press('Run 취소');
      await press('즉시 취소 실행');
    };
    const result = (id: string, state: string) => {
      routes[`/v1/projects/prj_1/runs/${id}/result`] = { runId: id, projectId: 'prj_1', state };
    };
    beforeEach(() => { cancel.mockClear(); });

    it('shows its failure on the Run it was asked for when that is opened again', async () => {
      result('run_1', 'running');
      await openToCancel('run_1');
      await ask();
      await openToCancel('run_2');
      await act(async () => { refuse(new Error('no answer')); });
      expect(host.textContent).not.toContain('취소를 확인하지 못했습니다');
      await openToCancel('run_1');
      expect(host.textContent).toContain('취소를 확인하지 못했습니다');
    });

    it('shows a failure that comes after the Run was opened again', async () => {
      result('run_1', 'running');
      await openToCancel('run_1');
      await ask();
      await openToCancel('run_2');
      await openToCancel('run_1');
      await act(async () => { refuse(new Error('no answer')); });
      expect(host.textContent).toContain('취소를 확인하지 못했습니다');
    });

    it('does not report a failure for a Run the server has cancelled', async () => {
      result('run_1', 'running');
      await openToCancel('run_1');
      await ask();
      result('run_1', 'cancelled');
      await openToCancel('run_2');
      await act(async () => { refuse(new Error('no answer')); });
      await openToCancel('run_1');
      expect(host.textContent).not.toContain('취소를 확인하지 못했습니다');
      expect(at('run-detail-status-badge')!.textContent).toBe('CANCELLED');
    });

    it('does not let the check of an earlier failure replace the answer to a newer cancel', async () => {
      result('run_1', 'running');
      await openToCancel('run_1');
      await ask();
      await openToCancel('run_2');
      await act(async () => { refuse(new Error('no answer')); });
      const reads = holdEvery('/v1/projects/prj_1/runs/run_1/result');
      await openToCancel('run_1');
      reads.stop();
      await ask();
      await act(async () => { accept(); });
      expect(host.textContent).toContain('Run (run_1) 취소 요청이 전달되었습니다');
      await reads.answer();
      expect(host.textContent).toContain('Run (run_1) 취소 요청이 전달되었습니다');
      expect(host.textContent).not.toContain('취소를 확인하지 못했습니다');
      await openToCancel('run_2');
      await openToCancel('run_1');
      expect(host.textContent).not.toContain('취소를 확인하지 못했습니다');
    });

    it('shows a failure on the detail that is open now when the Run was left during its check', async () => {
      result('run_1', 'running');
      await openToCancel('run_1');
      await ask();
      await openToCancel('run_2');
      await act(async () => { refuse(new Error('no answer')); });
      const reads = holdEvery('/v1/projects/prj_1/runs/run_1/result');
      await openToCancel('run_1');
      await openToCancel('run_2');
      await openToCancel('run_1');
      await reads.answer();
      expect(host.textContent).toContain('취소를 확인하지 못했습니다');
    });

    it('goes by the last check when an earlier one ends after it', async () => {
      result('run_1', 'running');
      await openToCancel('run_1');
      await ask();
      await openToCancel('run_2');
      await act(async () => { refuse(new Error('no answer')); });
      const reads = holdEvery('/v1/projects/prj_1/runs/run_1/result');
      await openToCancel('run_1');
      reads.stop();
      await openToCancel('run_2');
      result('run_1', 'cancelled');
      await openToCancel('run_1');
      result('run_1', 'running');
      await reads.answer();
      expect(host.textContent).not.toContain('취소를 확인하지 못했습니다');
    });

    it('does not let a failed cancel of all shards replace a Run cancel asked for after it', async () => {
      let refuseShards!: (reason: Error) => void;
      vi.spyOn(shards, 'fetchShardObservationIfSplit').mockResolvedValue(
        { planId: 'pln_1', parentRunId: 'run_1', shards: [], allPhysicallyStopped: false } as any);
      vi.spyOn(kernel, 'cancelKernelRun').mockImplementation(() => new Promise((_done, fail) => { refuseShards = fail; }));
      await openToCancel('run_1');
      await click('tab-shards');
      await press('전체 샤드 일괄 취소');
      await ask();
      await act(async () => { accept(); });
      await act(async () => { refuseShards(new Error('shards refused')); });
      expect(host.textContent).toContain('Run (run_1) 취소 요청이 전달되었습니다');
      expect(host.textContent).not.toContain('shards refused');
    });

    it('is still in progress when the Run is opened again, and says so when it was sent', async () => {
      await openToCancel('run_1');
      await ask();
      await openToCancel('run_2');
      await openToCancel('run_1');
      await press('Run 취소');
      expect([...host.querySelectorAll('button')].find((button) => button.textContent === '취소 처리 중...')?.disabled).toBe(true);
      await act(async () => { accept(); });
      expect(host.textContent).toContain('Run (run_1) 취소 요청이 전달되었습니다');
    });
  });

  describe('after the detail was closed', () => {
    const close = () => show(<p>list</p>);

    it('shows the retry on the Run that asked, with the state the server has now', async () => {
      routes[retryPath] = retried('run_1', 'run_child_1');
      hold(retryPath);
      await open('run_1');
      await click('model-retry-prepare-btn');
      await close();
      await open('run_1');
      expect(at<HTMLButtonElement>('model-retry-prepare-btn')!.disabled).toBe(true);
      await close();
      await answer(retryPath);
      await open('run_2');
      expect(at('model-retry-success-banner')).toBeNull();
      await close();
      routes['/v1/projects/prj_1/runs/run_child_1'] = { runId: 'run_child_1', projectId: 'prj_1', state: 'cancelled', version: 2, attempt: 1 };
      await open('run_1');
      expect(at('model-retry-success-banner')!.textContent).toContain('run_child_1');
      expect(at('model-retry-success-banner')!.textContent).toContain('CANCELLED');
      expect(at<HTMLButtonElement>('model-retry-prepare-btn')!.disabled).toBe(false);
    });

    it('says that the state of the new Run is unknown when the server does not answer', async () => {
      routes[retryPath] = retried('run_1', 'run_child_1');
      hold(retryPath);
      await open('run_1');
      await click('model-retry-prepare-btn');
      await close();
      await answer(retryPath);
      await open('run_1');
      expect(at('model-retry-success-banner')!.textContent).toContain('확인 못 함');
      expect(at('model-retry-success-banner')!.textContent).not.toContain('PLANNED');
    });

    it('does not let the check of an earlier retry replace the answer to a newer one', async () => {
      routes[retryPath] = retried('run_1', 'run_child_1');
      hold(retryPath);
      await open('run_1');
      await click('model-retry-prepare-btn');
      await close();
      await answer(retryPath);
      held.clear();
      const reads = holdEvery('/v1/projects/prj_1/runs/run_child_1');
      await open('run_1');
      routes[retryPath] = retried('run_1', 'run_child_2');
      await click('model-retry-prepare-btn');
      expect(at('model-retry-success-banner')!.textContent).toContain('run_child_2');
      await reads.answer();
      expect(at('model-retry-success-banner')!.textContent).toContain('run_child_2');
    });

    describe('a resume', () => {
      let done: (value: any) => void;
      let fail: (reason: Error) => void;
      const current = (preparedResumeId: string | null) => {
        routes['/v1/projects/prj_1/runs/run_1/resumptions/current'] = { runId: 'run_1', attempt: 1, version: 3, sourceResumeId: null, preparedResumeId };
      };
      beforeEach(async () => {
        vi.spyOn(resume, 'createWorkspaceResumeOperation').mockImplementation(async (input: any) => ({ ...input, resumeId: 'rsm_1' }) as any);
        vi.spyOn(resume, 'submitWorkspaceResume').mockImplementation(() => new Promise((yes, no) => { done = yes; fail = no; }));
        await open('run_1', 'recovering');
        await click('resume-prepare');
        await close();
      });

      it('shows the approval number that came in the meantime', async () => {
        current('rsm_1');
        await act(async () => { done({ approval: { approvalId: 'apr_1' } }); });
        await open('run_1', 'recovering');
        expect(host.textContent).toContain('준비 완료: 승인 apr_1');
      });

      it('gives it to the detail that is open when it comes', async () => {
        await open('run_1', 'recovering');
        expect(at<HTMLButtonElement>('resume-prepare')!.disabled).toBe(true);
        await act(async () => { done({ approval: { approvalId: 'apr_1' } }); });
        expect(host.textContent).toContain('준비 완료: 승인 apr_1');
        expect(at<HTMLButtonElement>('resume-prepare')!.disabled).toBe(false);
      });

      it('does not ask for the approval of a resume the server no longer holds', async () => {
        current(null);
        await act(async () => { done({ approval: { approvalId: 'apr_1' } }); });
        await open('run_1', 'recovering');
        expect(host.textContent).not.toContain('준비 완료: 승인 apr_1');
      });

      it('does not let the check of an earlier failure replace the answer to a newer request', async () => {
        current(null);
        await act(async () => { fail(new Error('connection lost')); });
        const reads = holdEvery('/v1/projects/prj_1/runs/run_1/resumptions/current');
        await open('run_1', 'recovering');
        await click('resume-prepare');
        await act(async () => { done({ approval: { approvalId: 'apr_2' } }); });
        expect(host.textContent).toContain('준비 완료: 승인 apr_2');
        await reads.answer();
        expect(host.textContent).toContain('준비 완료: 승인 apr_2');
        expect(host.textContent).not.toContain('connection lost');
      });

      it('shows a failure, unless the server did prepare it', async () => {
        current(null);
        await act(async () => { fail(new Error('connection lost')); });
        await open('run_1', 'recovering');
        expect(host.textContent).toContain('재개 준비 실패: connection lost');
      });

      it('does not call a resume failed that the server prepared', async () => {
        current('rsm_1');
        await act(async () => { fail(new Error('connection lost')); });
        await open('run_1', 'recovering');
        expect(host.textContent).not.toContain('재개 준비 실패');
      });

      it('does not show it to another account', async () => {
        await act(async () => { done({ approval: { approvalId: 'apr_1' } }); });
        setSessionOwner({ id: 'other', tenantId: 'tnt' });
        try {
          await open('run_1', 'recovering');
          expect(host.textContent).not.toContain('apr_1');
          await close();
        } finally { setSessionOwner(null); }
        await open('run_1', 'recovering');
        expect(host.textContent).toContain('apr_1');
      });
    });
  });

  describe('a result download', () => {
    const list = (runId: string) => ({
      source: 'execution-kernel', runId, projectId: 'prj_1', count: 1, verifiedCount: 1, completedAt: null, absentReason: null,
      artifacts: [{ path: 'out.txt', byteSize: 10, checksumSha256: 'a'.repeat(64), evidenceId: null }],
    });
    it('reports a failure only on the Run whose file it was', async () => {
      routes['/v1/projects/prj_1/runs/run_1/artifacts'] = list('run_1');
      routes['/v1/projects/prj_1/runs/run_2/artifacts'] = list('run_2');
      await open('run_1');
      await click('tab-artifacts');
      const before = asked.length;
      const real = vi.mocked(globalThis.fetch).getMockImplementation()!;
      let end = () => undefined as void;
      vi.mocked(globalThis.fetch).mockImplementationOnce(async (input: any) => {
        await new Promise<void>((done) => { end = done; });
        return real(input);
      });
      await click('download-artifact-out.txt');
      expect(asked.length).toBe(before);
      await open('run_2');
      expect(at<HTMLButtonElement>('download-artifact-out.txt')!.disabled).toBe(false);
      delete routes['/v1/projects/prj_1/runs/run_1/artifacts'];
      await act(async () => { end(); });
      expect(at('artifact-download-error')).toBeNull();
      routes['/v1/projects/prj_1/runs/run_1/artifacts'] = list('run_1');
      await open('run_1');
      expect(at('artifact-download-error')!.textContent).toContain('out.txt');
    });
  });
});
