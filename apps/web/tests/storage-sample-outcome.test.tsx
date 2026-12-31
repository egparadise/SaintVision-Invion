// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ResourceExplorer } from '../src/features/desktop/ResourceExplorer';
import * as fabricApi from '../src/features/desktop/fabricControlApi';
import * as storageObsApi from '../src/shared/api/storageObservation';

const PROJECT = 'prj_0123456789ABCDEFGHJKMNPQRS';
const RUN = 'run_0123456789ABCDEFGHJKMNPQRS';
const REQUEST = '66666666-6666-4666-8666-666666666666';

const recorded = (change: object = {}) => ({
  requestId: REQUEST, tenantId: '00000000-0000-4000-8000-000000000001', projectId: PROJECT, runId: RUN,
  contributionId: 'stc_0123456789ABCDEFGHJKMNPQRS', status: 'recorded', createdAt: '2026-09-21T12:00:00Z',
  expiresAt: 1790000000, currentHealth: 'unknown', operationalAcceptanceAssessed: false,
  observation: {
    evidenceId: 'evd_0123456789ABCDEFGHJKMNPQRS', checkId: 'chk_0123456789ABCDEFGHJKMNPQRS', observedAt: 1790000000,
    integrityVerified: true, sampleHealthy: true, sampled: 10, mismatches: 0, unverifiable: 0, examined: 10, unsampled: 0,
    ...change,
  },
}) as any;

describe('storage sample outcome', () => {
  let container: HTMLDivElement;
  let root: Root;
  let answer: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    vi.spyOn(fabricApi, 'getStorageContributions').mockResolvedValue([] as any);
    answer = vi.spyOn(storageObsApi, 'fetchStorageObservation');
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.restoreAllMocks();
  });

  const byId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
  const render = (runId = RUN) => act(async () => {
    root.render(<ResourceExplorer nodes={[]} initialTab="storage" projectId={PROJECT} runId={runId} initialSampleRequestId={REQUEST} />);
  });
  const press = () => act(async () => { byId('fetch-storage-observation-btn')!.click(); });
  const read = async (value: any) => { answer.mockResolvedValue(value); await render(); await press(); };
  const green = () => [byId('storage-observation-outcome'), byId('storage-observation-container')]
    .some((part) => part?.outerHTML.includes('--color-status-online'));

  it('shows a verified record with a healthy sample as a match', async () => {
    await read(recorded());
    expect(byId('storage-observation-integrity')!.textContent).toBe('확인됨 (Evidence verified)');
    expect(byId('storage-observation-sample')!.textContent).toBe('표본 정상 (Sample matches)');
    expect(byId('storage-observation-sample')!.outerHTML).toContain('--color-status-online');
  });

  it('never shows a verified record of a failed sample in green', async () => {
    await read(recorded({ sampleHealthy: false, mismatches: 3 }));
    expect(byId('storage-observation-container')!.textContent).toContain('불일치 3건 있음 (Mismatch found: 3)');
    expect(byId('storage-observation-integrity')!.textContent).toBe('확인됨 (Evidence verified)');
    expect(container.textContent).not.toContain('표본 정상');
    expect(green()).toBe(false);
  });

  it('does not call a sample good when its record is not verified', async () => {
    await read(recorded({ integrityVerified: false }));
    expect(byId('storage-observation-integrity')!.textContent).toBe('확인되지 않음 (Evidence not verified)');
    expect(byId('storage-observation-sample')!.textContent).toBe('정상인지 확인되지 않음 (Sample not confirmed)');
    expect(green()).toBe(false);
  });

  it.each([
    ['no health value', { sampleHealthy: undefined }],
    ['an unknown health value', { sampleHealthy: 'yes' }],
    ['no mismatch count', { mismatches: undefined }],
    ['files that could not be compared', { sampleHealthy: false, unverifiable: 2 }],
    ['nothing compared', { sampleHealthy: false, sampled: 0, examined: 0 }],
  ])('does not call a sample good with %s', async (_name, change) => {
    await read(recorded(change));
    expect(byId('storage-observation-sample')!.dataset.outcome).toBe('unknown');
    expect(green()).toBe(false);
  });

  it('shows no result as unknown', async () => {
    await read({ ...recorded(), status: 'pending', observation: null });
    expect(byId('storage-observation-outcome')!.textContent).toContain('관측 결과가 없어 알 수 없음 (No sample result)');
    expect(green()).toBe(false);
  });

  it('announces the outcome through a live region that is there before the answer', async () => {
    await render();
    const live = byId('storage-observation-outcome')!;
    expect(live.getAttribute('role')).toBe('status');
    expect(live.getAttribute('aria-live')).toBe('polite');
    expect(live.textContent).toBe('');
    answer.mockResolvedValue(recorded({ sampleHealthy: false, mismatches: 1 }));
    await press();
    expect(byId('storage-observation-outcome')).toBe(live);
    expect(live.textContent).toBe('표본 상태: 불일치 1건 있음 (Mismatch found: 1) · 증거 기록: 확인됨 (Evidence verified)');
  });

  it('removes the earlier good answer when the evidence is refused on the next read', async () => {
    await read(recorded());
    expect(green()).toBe(true);
    answer.mockRejectedValue(new Error('Stored sample evidence is invalid'));
    await press();
    expect(byId('storage-observation-error')!.textContent).toContain('Stored sample evidence is invalid');
    expect(byId('storage-observation-container')).toBeNull();
    expect(byId('storage-observation-outcome')!.textContent).toBe('');
  });

  it('drops an answer about the Run that was open before', async () => {
    let arrive!: (value: any) => void;
    answer.mockReturnValue(new Promise((resolve) => { arrive = resolve; }) as any);
    await render();
    await press();
    await render('run_9999999999ABCDEFGHJKMNPQRS');
    await act(async () => arrive(recorded()));
    expect(byId('storage-observation-container')).toBeNull();
  });

  it('does not show the online count in green while the Node list is not current', async () => {
    await render();
    expect(byId('online-node-count')!.textContent).toContain('지금 상태는 미확인');
    expect(byId('online-node-count')!.outerHTML).not.toContain('--color-status-online');
  });
});
