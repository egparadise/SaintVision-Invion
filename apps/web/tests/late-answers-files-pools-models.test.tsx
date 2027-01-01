// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { InvFileExplorer } from '@/features/desktop/InvFileExplorer';
import { ResourceExplorer } from '@/features/desktop/ResourceExplorer';
import * as pools from '@/features/desktop/fabricControlApi';
import { ModelLineageView } from '@/features/mlops/ModelLineageView';
import * as adapters from '@/shared/api/adapterObservation';
import { fabricObservation } from '@/shared/api/fabricObservation';
import * as commitments from '@/shared/api/modelCommitmentObservation';
import * as edits from '@/shared/api/workspaceEditObservation';

/** What the registration panel tells the explorer after the server recorded a file. */
let catalogued: (location: any) => Promise<unknown>;
vi.mock('@/features/desktop/InvCatalogueUploadPanel', async (original) => {
  const { InvCatalogueUploadPanel: Panel } = await original<typeof import('@/features/desktop/InvCatalogueUploadPanel')>();
  return { InvCatalogueUploadPanel: (props: any) => { catalogued = props.onCatalogued; return <Panel {...props} />; } };
});

let host: HTMLDivElement;
let root: Root;
/** Requests that wait until the test answers them, by their target. */
let waiting: Map<string, { done: (value: any) => void; fail: (reason: Error) => void }>;
const wait = (target: string) => new Promise<any>((done, fail) => { waiting.set(target, { done, fail }); });
const answer = (target: string, value: unknown) => act(async () => { waiting.get(target)!.done(value); });
const refuse = (target: string, message: string) => act(async () => { waiting.get(target)!.fail(new Error(message)); });

beforeEach(() => {
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  waiting = new Map();
  vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response(JSON.stringify({ items: [], nextCursor: null }), {
    status: 200, headers: { 'Content-Type': 'application/json' },
  }));
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.restoreAllMocks();
});

const show = (element: React.ReactElement) => act(async () => { root.render(element); });
const at = <T extends HTMLElement = HTMLElement>(id: string) => host.querySelector<T>(`[data-testid="${id}"]`);
const click = (id: string) => act(async () => { at(id)!.click(); });
const press = (name: string) => act(async () => {
  [...host.querySelectorAll('button')].find((button) => button.textContent!.includes(name))!.click();
});
const type = (id: string, text: string, after = 0) => act(async () => {
  const input = at<HTMLInputElement>(id)!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, text);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  if (after) await new Promise((done) => setTimeout(done, after));
});

describe('the file explorer', () => {
  const file = (name: string, hash: string) => ({
    uri: `inv://models/${name}`, namespace: 'models', relativePath: name, name, type: 'file', sizeBytes: 1, version: '1',
    contentHash: hash.repeat(64), replicas: [], requiredReplicas: 1, content: 'x', source: 'kernel-checkout',
  }) as any;
  const [one, two] = [file('one.bin', 'a'), file('two.bin', 'b')];

  describe('checking a file', () => {
    const view = () => <InvFileExplorer initialFiles={[one, two]} onVerifyIntegrity={(chosen) => wait(chosen.name)} />;
    it('does not call the next file checked with the result of the one before', async () => {
      await show(view());
      await click('verify-integrity-btn');
      await click('file-row-inv://models/two.bin');
      await answer('one.bin', { calculatedHash: one.contentHash, matches: true });
      expect(at('expected-hash')!.textContent).toBe(two.contentHash);
      expect(at('integrity-status-verified')).toBeNull();
      expect(at('integrity-status-unverified')).not.toBeNull();
    });

    it('does not report the failure of the file before on the next one', async () => {
      await show(view());
      await click('verify-integrity-btn');
      await click('file-row-inv://models/two.bin');
      await refuse('one.bin', 'one.bin could not be read');
      expect(at('integrity-action-error')).toBeNull();
      expect(at('integrity-status-unverified')).not.toBeNull();
    });

    it('still reports the check of the file that stays chosen', async () => {
      await show(view());
      await click('verify-integrity-btn');
      await answer('one.bin', { calculatedHash: one.contentHash, matches: true });
      expect(at('integrity-status-verified')).not.toBeNull();
    });
  });

  describe('opening a checkout', () => {
    const files = (checkoutId: string) => ({
      checkoutId, revision: 1, sha256: 'e'.repeat(64),
      snapshot: { format: 'workspace-snapshot:1', workspaceId: 'wsp_1', files: [
        { path: `from-${checkoutId}.txt`, sizeBytes: 1, sha256: 'c'.repeat(64), dataBase64: 'eA==' },
      ] },
    });
    const view = (checkoutId?: string, more: object = {}) => (
      <InvFileExplorer projectId="prj_1" runId="run_1" checkoutId={checkoutId} {...more} />);
    beforeEach(() => {
      vi.spyOn(edits, 'fetchWorkspaceEditView').mockImplementation((_project, _run, checkoutId) => wait(checkoutId));
    });

    it('keeps the files of the checkout opened last', async () => {
      await show(view('cko_1'));
      await show(view('cko_2'));
      await answer('cko_2', files('cko_2'));
      expect(host.textContent).toContain('from-cko_2.txt');
      await answer('cko_1', files('cko_1'));
      expect(host.textContent).toContain('from-cko_2.txt');
      expect(host.textContent).not.toContain('from-cko_1.txt');
    });

    it('is still loading, without an error, when only the earlier one failed', async () => {
      await show(view('cko_1'));
      await show(view('cko_2'));
      await refuse('cko_1', 'cko_1 is gone');
      expect(at('checkout-error')).toBeNull();
      expect(at('checkout-loading')).not.toBeNull();
    });

    it('does not keep the check of the file shown before for the first file of the checkout', async () => {
      const more = { initialFiles: [one], onVerifyIntegrity: (chosen: any) => wait(chosen.name) };
      await show(view(undefined, more));
      await click('verify-integrity-btn');
      await answer('one.bin', { calculatedHash: one.contentHash, matches: true });
      expect(at('integrity-status-verified')).not.toBeNull();
      await show(view('cko_1', more));
      await answer('cko_1', files('cko_1'));
      expect(at('expected-hash')!.textContent).toBe('c'.repeat(64));
      expect(at('integrity-status-verified')).toBeNull();
    });
  });

  describe('after a file was recorded', () => {
    const place = (name: string) => ({
      projectId: 'prj_1', locationId: `loc_${name}`, contributionId: 'ctr_1', uri: `inv://models/${name}@1`, kind: 'model',
      relativePath: name, byteSize: 1, ready: true, checksumSha256: null,
    }) as any;
    const seen = (location: any) => ({
      locationId: location.locationId, observedAt: '2026-12-31T00:00:00Z', totalRecords: 0, currentAvailability: 'unknown',
      requiresExecutionRevalidation: true, recordedStates: { ready: 0, transferring: 0, stale: 0, corrupt: 0, evicted: 0 },
    });
    beforeEach(() => {
      vi.spyOn(fabricObservation, 'projectLocations').mockResolvedValue({ items: [place('opened')], nextCursor: null } as any);
      vi.spyOn(fabricObservation, 'resolveProjectLocation').mockResolvedValue(place('opened'));
      vi.spyOn(fabricObservation, 'projectReplicas').mockImplementation(async (_project, location) => (
        location.locationId === 'loc_recorded' ? wait('recorded') : seen(location)) as any);
    });
    const record = () => act(async () => { void catalogued(place('recorded')); });
    const open = async () => {
      await type('inv-canonical-uri-input', place('opened').uri);
      await click('inv-canonical-lookup-btn');
    };

    it('shows the recorded file when nothing else was opened', async () => {
      await show(<InvFileExplorer projectId="prj_1" />);
      await record();
      await answer('recorded', seen(place('recorded')));
      expect(at('inv-canonical-detail')!.textContent).toContain('inv://models/recorded@1');
    });

    for (const ended of ['answer', 'failure']) {
      it(`keeps the list of the kind chosen since when the ${ended} for the earlier list is late`, async () => {
        await show(<InvFileExplorer projectId="prj_1" />);
        vi.mocked(fabricObservation.projectLocations).mockImplementationOnce(() => wait('list'));
        let outcome: any;
        await act(async () => { void catalogued(place('recorded')).then((value) => { outcome = value; }); });
        vi.mocked(fabricObservation.projectLocations).mockResolvedValue({ items: [place('of-the-kind')], nextCursor: null } as any);
        await click('inv-kind-filter-model');
        if (ended === 'answer') await answer('list', { items: [place('of-all-kinds')], nextCursor: null });
        else await refuse('list', 'no answer');
        await answer('recorded', seen(place('recorded')));
        expect(at('inv-catalogue-list')!.textContent).toContain('of-the-kind');
        expect(at('inv-catalogue-list')!.textContent).not.toContain('of-all-kinds');
        expect(outcome).toEqual({});
      });
    }

    describe('when the server is still recording it', () => {
      const list = () => at('inv-catalogue-list')?.textContent ?? '';
      const uriInput = () => at<HTMLInputElement>('inv-canonical-uri-input')!.value;
      const recorded = (kind: string) => ({ ...place('recorded'), kind });
      /** Fills in the form and sends it; the server answers when the test says so. */
      const submit = async (kind = 'model') => {
        vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({
          items: [{ contributionId: 'ctr_1', nodeId: 'nod_1', normalizedPath: '/data', accessMode: 'read_write', status: 'active' }], nextCursor: null,
        } as any);
        vi.spyOn(fabricObservation, 'catalogueProjectLocation').mockImplementation(() => wait('post'));
        vi.mocked(fabricObservation.projectLocations).mockImplementation(async (_project, query) => (
          { items: [place(`list-of-${query?.kind ?? 'all'}`)], nextCursor: null }) as any);
        await show(<InvFileExplorer projectId="prj_1" />);
        await act(async () => {
          const select = at<HTMLSelectElement>('inv-upload-kind-select')!;
          select.value = kind;
          select.dispatchEvent(new Event('change', { bubbles: true }));
        });
        await type('inv-upload-path-input', 'recorded');
        await type('inv-upload-size-input', '1');
        await type('inv-upload-name-input', 'recorded');
        await act(async () => { at('inv-upload-form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
        expect(waiting.has('post')).toBe(true);
      };

      it('reads the list of the kind chosen since, not the earlier one', async () => {
        await submit();
        await click('inv-kind-filter-model');
        await answer('post', recorded('model'));
        expect(list()).toContain('list-of-model');
        expect(list()).not.toContain('list-of-all');
        // It is of that kind, so it is in the list; what was chosen since stays.
        expect(list()).toContain('inv://models/recorded@1');
        expect(uriInput()).toBe('');
        expect(at('inv-canonical-detail')).toBeNull();
        expect(at('inv-upload-success')!.textContent).toContain('inv://models/recorded@1');
      });

      it('does not list it under a kind it does not have', async () => {
        await submit('dataset');
        await click('inv-kind-filter-model');
        await answer('post', recorded('dataset'));
        expect(list()).toContain('list-of-model');
        expect(list()).not.toContain('recorded@1');
        expect(at('inv-upload-success')!.textContent).toContain('recorded@1');
      });

      it('leaves the file opened since, with its address, in place', async () => {
        await submit();
        await open();
        await answer('post', recorded('model'));
        expect(uriInput()).toBe(place('opened').uri);
        expect(at('inv-canonical-detail')!.textContent).toContain('inv://models/opened@1');
        expect(list()).toContain('inv://models/recorded@1');
        expect(at('inv-upload-success')).not.toBeNull();
      });

      it('leaves an address that is being typed', async () => {
        await submit();
        await type('inv-canonical-uri-input', 'inv://models/ty');
        await answer('post', recorded('model'));
        if (waiting.has('recorded')) await answer('recorded', seen(place('recorded')));
        expect(uriInput()).toBe('inv://models/ty');
        expect(at('inv-canonical-detail')).toBeNull();
      });

      it('leaves the failure of a file opened since', async () => {
        await submit();
        vi.mocked(fabricObservation.resolveProjectLocation).mockRejectedValue(new Error('not found'));
        await open();
        await answer('post', recorded('model'));
        expect(at('inv-catalogue-error')).not.toBeNull();
      });

      it('lists it even when the list of the kind chosen since was asked for before and arrives later', async () => {
        await submit();
        vi.mocked(fabricObservation.projectLocations).mockImplementationOnce(() => wait('early list'));
        await click('inv-kind-filter-model');
        await answer('post', recorded('model'));
        await answer('early list', { items: [place('list-before')], nextCursor: null });
        expect(list()).toContain('inv://models/recorded@1');
      });

      it('writes nothing into another project', async () => {
        await submit();
        await show(<InvFileExplorer projectId="prj_2" />);
        vi.mocked(fabricObservation.projectLocations).mockClear();
        await answer('post', recorded('model'));
        expect(list()).not.toContain('recorded@1');
        expect(uriInput()).toBe('');
        expect(fabricObservation.projectLocations).not.toHaveBeenCalled();
      });

      it('still opens it when nothing else was chosen', async () => {
        await submit();
        await answer('post', recorded('model'));
        await answer('recorded', seen(place('recorded')));
        expect(uriInput()).toBe('inv://models/recorded@1');
        expect(at('inv-canonical-detail')!.textContent).toContain('inv://models/recorded@1');
        expect(list()).toContain('recorded@1');
      });
    });

    it('does not list a recorded file of another kind than the one shown', async () => {
      await show(<InvFileExplorer projectId="prj_1" />);
      await click('inv-kind-filter-dataset');
      await record();
      await answer('recorded', seen(place('recorded')));
      expect(at('inv-catalogue-list')!.textContent).not.toContain('recorded@1');
      expect(at('inv-canonical-detail')!.textContent).toContain('inv://models/recorded@1');
    });

    it('does not cover the file opened in the meantime', async () => {
      await show(<InvFileExplorer projectId="prj_1" />);
      await record();
      await open();
      expect(at('inv-canonical-detail')!.textContent).toContain('inv://models/opened@1');
      await answer('recorded', seen(place('recorded')));
      expect(at('inv-canonical-detail')!.textContent).toContain('inv://models/opened@1');
    });

    it('does not cover it with a failure either', async () => {
      await show(<InvFileExplorer projectId="prj_1" />);
      await record();
      await open();
      await refuse('recorded', 'no answer');
      expect(at('inv-canonical-detail')!.textContent).toContain('inv://models/opened@1');
      expect(at('inv-replica-partial-error')).toBeNull();
    });
  });
});

describe('the pools on the resources screen', () => {
  const amounts = { cpuMillicores: 1000, ramBytes: 1024, gpuDevices: 0 };
  const capacity = (poolId: string) => ({
    poolId, name: poolId, memberCount: 1, activeMemberCount: 1, excludedNodes: {}, totalOffered: amounts, largestSingleNode: amounts,
    spareNow: amounts, unmeasuredNodes: [], units: {}, note: '',
    nodes: [{ nodeId: `nod_of_${poolId}`, hostname: `host-of-${poolId}`, offered: amounts, used: amounts, spare: amounts, measured: true }],
  }) as any;
  const preview = (poolId: string) => ({
    poolId, candidateCount: 4, candidates: [{ nodeId: 'nod_1', hostname: `candidate-of-${poolId}`, availableCpuMillicores: 1000, availableRamBytes: 1, availableGpuDevices: 0, eligible: true }],
  }) as any;
  const plan = (planId: string) => ({ planId, runId: 'run_1', shardCount: 1, strategy: 'sharded', units: {}, placements: [] }) as any;
  const nodes = [{ id: 'nod_1', hostname: 'host-1', status: 'online' }] as any;
  const message = () => (at('pool-action-success-banner-inline') ?? at('pool-action-error-banner-inline'))?.textContent ?? null;
  const choose = (poolId: string) => type('pool-id-input', poolId, 430);
  let read: string[];

  beforeEach(async () => {
    read = [];
    vi.spyOn(pools, 'getPoolCapacity').mockImplementation(async (poolId) => { read.push(poolId); return capacity(poolId); });
    vi.spyOn(pools, 'getNodeJudgements').mockResolvedValue(new Map([['nod_1', 'ready']]));
    vi.spyOn(pools, 'getPoolPlacementPreview').mockImplementation((poolId) => wait(`preview ${poolId}`));
    vi.spyOn(pools, 'createPoolPlan').mockImplementation((poolId) => wait(`plan ${poolId}`));
    vi.spyOn(pools, 'addPoolMember').mockImplementation((poolId) => wait(`add ${poolId}`));
    vi.spyOn(pools, 'removePoolMember').mockImplementation((poolId) => wait(`remove ${poolId}`));
    await show(<ResourceExplorer nodes={nodes} initialTab="pools" />);
    await choose('pool-a');
  });

  it('shows a preview with the pool it was asked for only', async () => {
    await press('적격 노드 순위 조회');
    await answer('preview pool-a', preview('pool-a'));
    expect(host.textContent).toContain('candidate-of-pool-a');
    await choose('pool-b');
    expect(at('placement-preview-results')).toBeNull();
    expect(message()).toBeNull();
  });

  it('does not show a preview that arrives after the pool was changed', async () => {
    await press('적격 노드 순위 조회');
    await choose('pool-b');
    await answer('preview pool-a', preview('pool-a'));
    expect(at('placement-preview-results')).toBeNull();
    expect(message()).toBeNull();
  });

  for (const ended of ['answer', 'failure']) {
    it(`keeps the preview asked for last when the ${ended} of an earlier one is late`, async () => {
      await press('적격 노드 순위 조회');
      const first = waiting.get('preview pool-a')!;
      await press('적격 노드 순위 조회');
      await answer('preview pool-a', { ...preview('pool-a'), candidateCount: 2 });
      expect(message()).toContain('2대');
      await act(async () => {
        if (ended === 'answer') first.done({ ...preview('pool-a'), candidateCount: 9, candidates: [] });
        else first.fail(new Error('too late'));
      });
      expect(message()).toContain('2대');
      expect(host.textContent).toContain('candidate-of-pool-a');
    });
  }

  it('keeps a plan with its own pool, where it can still be found', async () => {
    await type('plan-run-id-input', 'run_1');
    await press('계획 확정 및 샤드 할당');
    await choose('pool-b');
    await answer('plan pool-a', plan('pln_of_a'));
    expect(at('plan-result-message')).toBeNull();
    expect(message()).toBeNull();
    // The server made the plan, so the pool it was made for says so.
    await choose('pool-a');
    expect(at('plan-result-message')!.textContent).toContain('pln_of_a');
    expect(message()).toContain('pln_of_a');
  });

  it('does not report the failure of a plan on another pool', async () => {
    await type('plan-run-id-input', 'run_1');
    await press('계획 확정 및 샤드 할당');
    await choose('pool-b');
    await refuse('plan pool-a', 'refused for pool-a');
    expect(message()).toBeNull();
    await choose('pool-a');
    expect(message()).toContain('refused for pool-a');
  });

  for (const [name, target, start] of [
    ['adding', 'add pool-a', () => click('add-pool-member-btn')],
    ['removing', 'remove pool-a', () => click('remove-pool-member-nod_of_pool-a')],
  ] as const) {
    it(`still reads the capacity of the new pool when ${name} a member of the earlier one ends`, async () => {
      await start();
      await type('pool-id-input', 'pool-b');
      let capacityOfB!: () => void;
      vi.mocked(pools.getPoolCapacity).mockImplementation((poolId) => {
        read.push(poolId);
        return poolId === 'pool-b' ? new Promise((done) => { capacityOfB = () => done(capacity('pool-b')); }) : Promise.resolve(capacity(poolId));
      });
      await act(async () => { await new Promise((done) => setTimeout(done, 430)); });
      await answer(target, { poolId: 'pool-a', nodeId: 'nod_1' });
      await act(async () => { capacityOfB(); });
      expect(host.textContent).toContain('host-of-pool-b');
      expect(message()).toBeNull();
      await choose('pool-a');
      expect(message()).toContain('완료');
    });
  }

  it('reads the capacity again after a member was added to the pool that stays chosen', async () => {
    await click('add-pool-member-btn');
    await answer('add pool-a', { poolId: 'pool-a', nodeId: 'nod_1' });
    expect(read).toEqual(['pool-a', 'pool-a']);
    expect(message()).toContain('멤버 추가 완료');
  });
});

describe('the model screen', () => {
  const conformance = { status: 'NOT_OBSERVED', reason: 'reason of the first project', scope: 'control-plane-host', contractVersion: '1', adapters: [], checks: [], recordedAt: null } as any;
  const commitment = (hash: string) => ({
    projectId: 'p', modelId: 'm', version: '1', manifestHash: hash.repeat(64), sourceRunId: 'run_1', committedAt: '2026-12-31T00:00:00Z',
    commitRecoveryEpoch: 'e', format: 'x', totalBytes: 1, shardCount: 1, licensePolicy: 'x', classification: 'internal',
    committed: true, currentAvailability: 'unknown', requiresExecutionRevalidation: true,
  }) as any;
  const fetchButton = (id: string) => at<HTMLButtonElement>(id)!;
  beforeEach(async () => {
    vi.spyOn(adapters, 'fetchConformanceStatus').mockImplementation((project) => wait(`conformance ${project}`));
    vi.spyOn(commitments, 'fetchModelCommitment').mockImplementation((project, model, version) => wait(`commitment ${project} ${model} ${version}`));
    await show(<ModelLineageView projectId="prj_a" />);
  });

  it('does not show the conformance of the project typed before', async () => {
    await click('conformance-fetch-btn');
    await type('conformance-project-input', 'prj_b');
    expect(fetchButton('conformance-fetch-btn').disabled).toBe(false);
    await answer('conformance prj_a', conformance);
    expect(at('conformance-result-container')).toBeNull();
  });

  it('does not show the conformance failure of the project typed before', async () => {
    await click('conformance-fetch-btn');
    await type('conformance-project-input', 'prj_b');
    await refuse('conformance prj_a', 'refused for prj_a');
    expect(at('conformance-error-banner')).toBeNull();
  });

  it('drops the conformance of the earlier project when the screen moves to another', async () => {
    await click('conformance-fetch-btn');
    await show(<ModelLineageView projectId="prj_b" />);
    await answer('conformance prj_a', conformance);
    expect(at<HTMLInputElement>('conformance-project-input')!.value).toBe('prj_b');
    expect(at('conformance-result-container')).toBeNull();
  });

  it('takes the answer for one adapter away when the screen moves to another project', async () => {
    const single = { ...conformance, adapter: 'codex-cli' };
    vi.spyOn(adapters, 'fetchAdapterConformance').mockImplementation((project) => wait(`adapter ${project}`));
    await click('single-conformance-fetch-btn');
    await answer('adapter prj_a', single);
    expect(at('single-conformance-result-container')).not.toBeNull();
    await show(<ModelLineageView projectId="prj_b" />);
    expect(at('single-conformance-result-container')).toBeNull();
  });

  it('drops the late answer for one adapter of the earlier project', async () => {
    const single = { ...conformance, adapter: 'codex-cli' };
    vi.spyOn(adapters, 'fetchAdapterConformance').mockImplementation((project) => wait(`adapter ${project}`));
    await click('single-conformance-fetch-btn');
    await show(<ModelLineageView projectId="prj_b" />);
    expect(fetchButton('single-conformance-fetch-btn').disabled).toBe(false);
    await answer('adapter prj_a', single);
    expect(at('single-conformance-result-container')).toBeNull();
  });

  const fill = async (model = 'mdl_a', version = '1') => {
    await type('commitment-model-input', model);
    await type('commitment-version-input', version);
  };
  for (const [input, value] of [['commitment-project-input', 'prj_b'], ['commitment-model-input', 'mdl_b'], ['commitment-version-input', '2']]) {
    it(`does not show the commitment asked for before ${input} changed`, async () => {
      await fill();
      await click('commitment-fetch-btn');
      await type(input, value);
      expect(fetchButton('commitment-fetch-btn').disabled).toBe(false);
      await answer('commitment prj_a mdl_a 1', commitment('a'));
      expect(at('commitment-result-container')).toBeNull();
    });
  }

  it('takes a commitment away once another model is typed', async () => {
    await fill();
    await click('commitment-fetch-btn');
    await answer('commitment prj_a mdl_a 1', commitment('a'));
    expect(at('commitment-manifest-hash')!.textContent).toBe('a'.repeat(64));
    await type('commitment-model-input', 'mdl_b');
    expect(at('commitment-result-container')).toBeNull();
  });

  it('keeps the later commitment when the earlier failure arrives last', async () => {
    await fill();
    await click('commitment-fetch-btn');
    await type('commitment-model-input', 'mdl_b');
    await click('commitment-fetch-btn');
    await answer('commitment prj_a mdl_b 1', commitment('b'));
    await refuse('commitment prj_a mdl_a 1', 'refused for mdl_a');
    expect(at('commitment-error-banner')).toBeNull();
    expect(at('commitment-manifest-hash')!.textContent).toBe('b'.repeat(64));
  });
});
