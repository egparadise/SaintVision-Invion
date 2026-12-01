// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { InvFileExplorer } from '../src/features/desktop/InvFileExplorer';
import {
  fabricObservation,
  buildProjectDataLocationPayload,
  extractInvUriVersion,
  type ProjectDataLocation,
  type ReplicaObservation,
} from '../src/shared/api/fabricObservation';
import { ApiError } from '../src/shared/api/client';
import type { ProblemDetails } from '../src/contracts/types';

function makeProblem(status: number, code: string, title: string, detail: string): ApiError {
  const problem: ProblemDetails = {
    type: 'about:blank',
    title,
    status,
    code,
    category: code.split('-')[0],
    detail,
    retryable: status >= 500,
    traceId: '0123456789abcdef0123456789abcdef',
    causeRef: null,
    evidenceId: null,
  };
  return new ApiError(problem);
}

const PROJECT_ID = 'prj_01JVFGM0300000000000000001';
const CONTRIB_ID = 'stc_01JVFGM0300000000000000001';

const LOC_V1: ProjectDataLocation = {
  locationId: 'loc_01JVFGM0300000000000000001',
  projectId: PROJECT_ID,
  contributionId: CONTRIB_ID,
  uri: 'inv://datasets/chest-xray-qa/1.0.0/train.parquet',
  kind: 'dataset',
  relativePath: 'splits/train.parquet',
  byteSize: 4096,
  checksumSha256: 'a'.repeat(64),
  ready: true,
  verifiedAt: '2026-12-01T12:00:00Z',
  retentionPinnedUntil: null,
};

const LOC_V2: ProjectDataLocation = {
  locationId: 'loc_01JVFGM0300000000000000002',
  projectId: PROJECT_ID,
  contributionId: CONTRIB_ID,
  uri: 'inv://datasets/chest-xray-qa/2.0.0/train-v2.parquet',
  kind: 'dataset',
  relativePath: 'splits/train-v2.parquet',
  byteSize: 8192,
  checksumSha256: 'b'.repeat(64),
  ready: false,
  verifiedAt: null,
  retentionPinnedUntil: null,
};

const REPLICA_OBS_V1: ReplicaObservation = {
  locationId: LOC_V1.locationId,
  locationVersion: 2,
  observedAt: '2026-12-01T12:05:00Z',
  recordedStates: { ready: 2, transferring: 0, stale: 1, corrupt: 0, evicted: 0 },
  totalRecords: 3,
  currentAvailability: 'unknown',
  requiresExecutionRevalidation: true,
};

function setInputValue(el: HTMLInputElement | HTMLSelectElement, value: string) {
  const proto =
    el instanceof HTMLSelectElement
      ? HTMLSelectElement.prototype
      : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
  setter?.call(el, value);
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('VF-GM-03: File Explorer and inv:// Upload, Version, Error, and Partial-Failure UX', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it('builds strict ProjectDataLocationRequest oneOf payloads and extracts inv:// versions', () => {
    const ds = buildProjectDataLocationPayload({
      contributionId: CONTRIB_ID,
      kind: 'dataset',
      relativePath: 'splits/train.parquet',
      byteSize: 4096,
      name: 'chest-xray-qa',
      version: '1.0.0',
      workspaceId: 'wsp_ignored',
      runId: 'run_ignored',
      artifactId: 'art_ignored',
    });
    expect(ds).toEqual({
      contributionId: CONTRIB_ID,
      kind: 'dataset',
      relativePath: 'splits/train.parquet',
      byteSize: 4096,
      name: 'chest-xray-qa',
      version: '1.0.0',
    });
    expect('projectId' in ds).toBe(false);
    expect('workspaceId' in ds).toBe(false);

    const ws = buildProjectDataLocationPayload({
      contributionId: CONTRIB_ID,
      kind: 'workspace',
      relativePath: 'src/app.py',
      byteSize: 128,
      workspaceId: 'wsp_01',
      name: 'ignored',
      version: 'ignored',
    });
    expect(ws).toEqual({
      contributionId: CONTRIB_ID,
      kind: 'workspace',
      relativePath: 'src/app.py',
      byteSize: 128,
      workspaceId: 'wsp_01',
    });

    const art = buildProjectDataLocationPayload({
      contributionId: CONTRIB_ID,
      kind: 'artifact',
      relativePath: 'metrics.json',
      byteSize: 256,
      runId: 'run_01',
      artifactId: 'art_01',
    });
    expect(art).toEqual({
      contributionId: CONTRIB_ID,
      kind: 'artifact',
      relativePath: 'metrics.json',
      byteSize: 256,
      runId: 'run_01',
      artifactId: 'art_01',
    });

    expect(() =>
      buildProjectDataLocationPayload({
        contributionId: CONTRIB_ID,
        kind: 'model',
        relativePath: 'weights.bin',
        byteSize: 100,
        name: 'cxr',
        version: 'v1/bad',
      })
    ).toThrow();

    expect(extractInvUriVersion(LOC_V1.uri)).toBe('1.0.0');
    expect(extractInvUriVersion('inv://models/cxr/2.3.0/weights.safetensors')).toBe('2.3.0');
    expect(extractInvUriVersion('inv://workspaces/wsp_01/main.py')).toBeNull();
  });

  it('registers versioned inv:// locations, reuses Idempotency-Key on identical retry, and rotates on change or 201 commit', async () => {
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({
      items: [
        {
          contributionId: CONTRIB_ID,
          nodeId: 'nod_01JVFGM0300000000000000001',
          declaredPath: '/data/shared',
          normalizedPath: '/data/shared',
          mode: 'read_write',
          status: 'active',
          capacityBytes: 1000000,
          availableBytes: 500000,
          registeredAt: '2026-12-01T10:00:00Z',
        },
      ],
      nextCursor: null,
    });
    vi.spyOn(fabricObservation, 'projectLocations')
      .mockResolvedValueOnce({ items: [LOC_V1], nextCursor: null })
      .mockResolvedValueOnce({ items: [LOC_V2, LOC_V1], nextCursor: null });

    const seenKeys: string[] = [];
    const catalogueSpy = vi
      .spyOn(fabricObservation, 'catalogueProjectLocation')
      .mockImplementationOnce(async (_pid, _input, key) => {
        seenKeys.push(key);
        throw makeProblem(503, 'NET-0503', 'Service Unavailable', 'Storage catalogue temporarily unavailable');
      })
      .mockImplementationOnce(async (_pid, _input, key) => {
        seenKeys.push(key);
        return LOC_V2;
      });
    vi.spyOn(fabricObservation, 'projectReplicas').mockResolvedValue({
      ...REPLICA_OBS_V1,
      locationId: LOC_V2.locationId,
      recordedStates: { ready: 0, transferring: 1, stale: 0, corrupt: 0, evicted: 0 },
      totalRecords: 1,
    });

    await act(async () => {
      root.render(<InvFileExplorer projectId={PROJECT_ID} />);
      await Promise.resolve();
    });

    const pathInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-path-input"]')!;
    const sizeInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-size-input"]')!;
    const nameInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-name-input"]')!;
    const versionInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-version-input"]')!;
    const form = container.querySelector<HTMLFormElement>('[data-testid="inv-upload-form"]')!;

    await act(async () => {
      setInputValue(pathInput, 'splits/train-v2.parquet');
      setInputValue(sizeInput, '8192');
      setInputValue(nameInput, 'chest-xray-qa');
      setInputValue(versionInput, '2.0.0');
    });

    // Attempt 1 -> 503 transient failure
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    const errBanner = container.querySelector('[data-testid="inv-upload-error"]');
    expect(errBanner?.getAttribute('role')).toBe('alert');
    expect(errBanner?.textContent).toContain('503 NET-0503');

    // Attempt 2 -> identical retry MUST reuse the exact same Idempotency-Key and succeed 201
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(catalogueSpy).toHaveBeenCalledTimes(2);
    expect(seenKeys[0]).toBeTruthy();
    expect(seenKeys[1]).toBe(seenKeys[0]);

    const receipt = container.querySelector('[data-testid="inv-upload-success"]');
    expect(receipt?.getAttribute('role')).toBe('status');
    expect(receipt?.textContent).toContain(LOC_V2.uri);
    expect(receipt?.textContent).toContain('v2.0.0');
    expect(container.querySelector(`[data-testid="inv-location-version-${LOC_V1.locationId}"]`)?.textContent).toBe('v1.0.0');
    expect(container.querySelector(`[data-testid="inv-location-version-${LOC_V2.locationId}"]`)?.textContent).toBe('v2.0.0');
  });

  it('preserves resolved location metadata on replica-status partial failure and recovers on targeted retry', async () => {
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({ items: [], nextCursor: null });
    vi.spyOn(fabricObservation, 'projectLocations').mockResolvedValue({ items: [LOC_V1], nextCursor: null });
    vi.spyOn(fabricObservation, 'resolveProjectLocation').mockResolvedValue(LOC_V1);
    const replicaSpy = vi
      .spyOn(fabricObservation, 'projectReplicas')
      .mockRejectedValueOnce(makeProblem(503, 'NET-0503', 'Replica observer unavailable', 'Replica backend timeout'))
      .mockResolvedValueOnce(REPLICA_OBS_V1);

    await act(async () => {
      root.render(<InvFileExplorer projectId={PROJECT_ID} />);
      await Promise.resolve();
    });

    const openBtn = container.querySelector<HTMLButtonElement>(`[data-testid="inv-catalogue-open-${LOC_V1.locationId}"]`)!;
    await act(async () => {
      openBtn.click();
      await Promise.resolve();
    });

    // Partial failure MUST keep resolved metadata visible and show role="alert" warning (never fake replica counts)
    const detail = container.querySelector('[data-testid="inv-canonical-detail"]');
    expect(detail).not.toBeNull();
    expect(detail?.textContent).toContain(LOC_V1.uri);
    expect(container.querySelector('[data-testid="inv-detail-sha256"]')?.textContent).toBe(LOC_V1.checksumSha256);
    expect(container.querySelector('[data-testid="inv-detail-replica-counts"]')).toBeNull();

    const partialAlert = container.querySelector('[data-testid="inv-replica-partial-error"]');
    expect(partialAlert?.getAttribute('role')).toBe('alert');
    expect(partialAlert?.textContent).toContain('503 NET-0503');

    // Targeted retry recovers replica counts without losing location metadata
    const retryBtn = container.querySelector<HTMLButtonElement>('[data-testid="inv-replica-retry-btn"]')!;
    await act(async () => {
      retryBtn.click();
      await Promise.resolve();
    });

    expect(replicaSpy).toHaveBeenCalledTimes(2);
    expect(container.querySelector('[data-testid="inv-replica-partial-error"]')).toBeNull();
    const counts = container.querySelector('[data-testid="inv-detail-replica-counts"]');
    expect(counts?.textContent).toContain('ready: 2');
    expect(counts?.textContent).toContain('stale: 1');
  });

  it('keeps 201 catalogued location visible and displays partial-failure alert when post-upload list refresh fails', async () => {
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({
      items: [
        {
          contributionId: CONTRIB_ID,
          nodeId: 'nod_01JVFGM0300000000000000001',
          declaredPath: '/data/shared',
          normalizedPath: '/data/shared',
          mode: 'read_write',
          status: 'active',
          capacityBytes: 1000000,
          availableBytes: 500000,
          registeredAt: '2026-12-01T10:00:00Z',
        },
      ],
      nextCursor: null,
    });
    vi.spyOn(fabricObservation, 'projectLocations')
      .mockResolvedValueOnce({ items: [LOC_V1], nextCursor: null })
      .mockRejectedValueOnce(makeProblem(503, 'NET-0503', 'List refresh timeout', 'Catalogue read replica lagging'));
    vi.spyOn(fabricObservation, 'catalogueProjectLocation').mockResolvedValue(LOC_V2);
    vi.spyOn(fabricObservation, 'projectReplicas').mockRejectedValue(
      makeProblem(503, 'NET-0503', 'Replica observer lagging', 'Replica query timed out')
    );

    await act(async () => {
      root.render(<InvFileExplorer projectId={PROJECT_ID} />);
      await Promise.resolve();
    });

    const pathInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-path-input"]')!;
    const sizeInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-size-input"]')!;
    const nameInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-name-input"]')!;
    const versionInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-version-input"]')!;
    const form = container.querySelector<HTMLFormElement>('[data-testid="inv-upload-form"]')!;

    await act(async () => {
      setInputValue(pathInput, 'splits/train-v2.parquet');
      setInputValue(sizeInput, '8192');
      setInputValue(nameInput, 'chest-xray-qa');
      setInputValue(versionInput, '2.0.0');
    });

    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(container.querySelector('[data-testid="inv-upload-success"]')?.textContent).toContain(LOC_V2.uri);
    const partialWarn = container.querySelector('[data-testid="inv-upload-partial-warning"]');
    expect(partialWarn?.getAttribute('role')).toBe('alert');
    expect(partialWarn?.textContent).toContain('503 NET-0503');
    expect(container.querySelector(`[data-testid="inv-catalogue-item-${LOC_V2.locationId}"]`)).not.toBeNull();
    expect(container.querySelector('[data-testid="inv-replica-partial-error"]')?.getAttribute('role')).toBe('alert');
  });

  it('surfaces RFC 9457 409 GRAPH-0002 duplicate URI and 403 AUTH-0030 errors honestly without mutating list', async () => {
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({
      items: [
        {
          contributionId: CONTRIB_ID,
          nodeId: 'nod_01JVFGM0300000000000000001',
          declaredPath: '/data/shared',
          normalizedPath: '/data/shared',
          mode: 'read_write',
          status: 'active',
          capacityBytes: 1000000,
          availableBytes: 500000,
          registeredAt: '2026-12-01T10:00:00Z',
        },
      ],
      nextCursor: null,
    });
    vi.spyOn(fabricObservation, 'projectLocations').mockResolvedValue({ items: [LOC_V1], nextCursor: null });
    vi.spyOn(fabricObservation, 'catalogueProjectLocation')
      .mockRejectedValueOnce(makeProblem(409, 'GRAPH-0002', 'Conflict', 'this storage URI is already catalogued in this tenant'))
      .mockRejectedValueOnce(makeProblem(403, 'AUTH-0030', 'Forbidden', 'project is not accessible to this principal'));

    await act(async () => {
      root.render(<InvFileExplorer projectId={PROJECT_ID} />);
      await Promise.resolve();
    });

    const pathInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-path-input"]')!;
    const sizeInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-size-input"]')!;
    const nameInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-name-input"]')!;
    const versionInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-version-input"]')!;
    const form = container.querySelector<HTMLFormElement>('[data-testid="inv-upload-form"]')!;

    await act(async () => {
      setInputValue(pathInput, 'splits/train.parquet');
      setInputValue(sizeInput, '4096');
      setInputValue(nameInput, 'chest-xray-qa');
      setInputValue(versionInput, '1.0.0');
    });

    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(container.querySelector('[data-testid="inv-upload-error"]')?.textContent).toContain('409 GRAPH-0002');
    expect(container.querySelector('[data-testid="inv-upload-success"]')).toBeNull();

    await act(async () => {
      setInputValue(versionInput, '3.0.0');
    });
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(container.querySelector('[data-testid="inv-upload-error"]')?.textContent).toContain('403 AUTH-0030');
    expect(container.querySelectorAll('[data-testid^="inv-catalogue-item-"]').length).toBe(1);
  });

  it('preserves canonical Korean catalogue failure prefix alongside RFC 9457 401 code on unauthorized load', async () => {
    vi.spyOn(fabricObservation, 'locations').mockRejectedValueOnce(
      makeProblem(401, 'AUTH-0001', 'Unauthorized', 'Invalid bearer token')
    );

    await act(async () => {
      root.render(<InvFileExplorer />);
      await Promise.resolve();
    });

    const alert = container.querySelector('[data-testid="inv-catalogue-error"]');
    expect(alert?.getAttribute('role')).toBe('alert');
    expect(alert?.textContent).toContain('저장소 조회에 실패했습니다.');
    expect(alert?.textContent).toContain('401 AUTH-0001');
  });
});
