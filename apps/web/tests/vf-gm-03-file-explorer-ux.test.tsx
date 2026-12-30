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

// Canonical VF-CL-01 pathsafe.build_uri format: inv://<plural>/<name>@<version>/<relativePath>
const LOC_V1: ProjectDataLocation = {
  locationId: 'loc_01JVFGM0300000000000000001',
  projectId: PROJECT_ID,
  contributionId: CONTRIB_ID,
  uri: 'inv://datasets/chest-xray-qa@1.0.0/splits/train.parquet',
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
  uri: 'inv://datasets/chest-xray-qa@2.0.0/nested/v2/train-v2.bin',
  kind: 'dataset',
  relativePath: 'nested/v2/train-v2.bin',
  byteSize: 4,
  checksumSha256: 'b'.repeat(64),
  ready: false,
  verifiedAt: null,
  retentionPinnedUntil: null,
};

const LOC_V21: ProjectDataLocation = {
  locationId: 'loc_01JVFGM0300000000000000003',
  projectId: PROJECT_ID,
  contributionId: CONTRIB_ID,
  uri: 'inv://datasets/chest-xray-qa@2.1.0/nested/v2/train-v2.bin',
  kind: 'dataset',
  relativePath: 'nested/v2/train-v2.bin',
  byteSize: 4,
  checksumSha256: null,
  ready: false,
  verifiedAt: null,
  retentionPinnedUntil: null,
};

const LOC_V22: ProjectDataLocation = {
  locationId: 'loc_01JVFGM0300000000000000004',
  projectId: PROJECT_ID,
  contributionId: CONTRIB_ID,
  uri: 'inv://datasets/chest-xray-qa@2.2.0/nested/v2/train-v2.bin',
  kind: 'dataset',
  relativePath: 'nested/v2/train-v2.bin',
  byteSize: 4,
  checksumSha256: null,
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

const ACTIVE_CONTRIBUTION = {
  contributionId: CONTRIB_ID,
  nodeId: 'nod_01JVFGM0300000000000000001',
  declaredPath: '/data/shared',
  normalizedPath: '/data/shared',
  mode: 'read_write' as const,
  status: 'active' as const,
  capacityBytes: 1000000,
  availableBytes: 500000,
  registeredAt: '2026-12-01T10:00:00Z',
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

  it('builds strict ProjectDataLocationRequest oneOf payloads and parses canonical VF-CL-01 name@version URIs', () => {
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

    // Reject '/' in version and '@' or '/' in name per pathsafe.build_uri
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
    expect(() =>
      buildProjectDataLocationPayload({
        contributionId: CONTRIB_ID,
        kind: 'dataset',
        relativePath: 'train.bin',
        byteSize: 100,
        name: 'bad@name',
        version: '1.0.0',
      })
    ).toThrow();

    // Canonical VF-CL-01 name@version URIs with nested paths and both namespaces
    expect(extractInvUriVersion('inv://datasets/chest-xray-qa@1.0.0/splits/train.parquet')).toBe('1.0.0');
    expect(extractInvUriVersion('inv://datasets/chest-xray-qa@2.0.0/train-v2.parquet')).toBe('2.0.0');
    expect(extractInvUriVersion('inv://models/pacs-cxr@2.3.0-rc1/pacs-cxr/shards/weights.safetensors')).toBe('2.3.0-rc1');
    expect(extractInvUriVersion('inv://models/pacs-cxr@3.0.0')).toBe('3.0.0');
    // Non-canonical slash-separated or trailing-slash or non-versioned namespaces return null
    expect(extractInvUriVersion('inv://datasets/chest-xray-qa/1.0.0/splits/train.parquet')).toBeNull();
    expect(extractInvUriVersion('inv://models/pacs-cxr@3.0.0/')).toBeNull();
    expect(extractInvUriVersion('inv://workspaces/wsp_01/main.py')).toBeNull();
    expect(extractInvUriVersion('inv://artifacts/run_01/art_01')).toBeNull();
  });

  it('hashes original raw binary bytes in the local file picker preview (FF 00 80 41)', async () => {
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({
      items: [ACTIVE_CONTRIBUTION],
      nextCursor: null,
    });
    vi.spyOn(fabricObservation, 'projectLocations').mockResolvedValue({
      items: [LOC_V1],
      nextCursor: null,
    });

    await act(async () => {
      root.render(<InvFileExplorer projectId={PROJECT_ID} />);
      await Promise.resolve();
    });

    const fileInput = container.querySelector<HTMLInputElement>('[data-testid="inv-upload-file-input"]')!;
    const binaryBytes = new Uint8Array([0xff, 0x00, 0x80, 0x41]);
    const binaryFile = new File([binaryBytes], 'raw-sample.bin', { type: 'application/octet-stream' });
    Object.defineProperty(fileInput, 'files', {
      value: [binaryFile],
      configurable: true,
    });

    await act(async () => {
      fileInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    // The bytes are digested off the main thread, so wait for the outcome instead of a fixed time.
    await vi.waitFor(async () => {
      await act(async () => {});
      expect(container.querySelector('[data-testid="inv-upload-local-sha256"]')).not.toBeNull();
    });

    expect(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-size-input"]')?.value).toBe('4');
    expect(container.querySelector('[data-testid="inv-upload-local-sha256"]')?.textContent).toBe(
      'b600fe4ff8c3ad2b50a235b441ddac056313063262356f1a008f4757b1d5f638'
    );
  });

  it('registers canonical versioned inv:// locations, reuses Idempotency-Key on pre-commit 503 retry, and rotates after 201 commit', async () => {
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({
      items: [ACTIVE_CONTRIBUTION],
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
      setInputValue(pathInput, 'nested/v2/train-v2.bin');
      setInputValue(sizeInput, '4');
      setInputValue(nameInput, 'chest-xray-qa');
      setInputValue(versionInput, '2.0.0');
    });

    // Attempt 1 -> 503 transient pre-commit failure
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    const errBanner = container.querySelector('[data-testid="inv-upload-error"]');
    expect(errBanner?.getAttribute('role')).toBe('alert');
    expect(errBanner?.textContent).toContain('503 NET-0503');

    // Attempt 2 -> identical pre-commit retry MUST reuse the exact same Idempotency-Key and succeed 201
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
    expect(receipt?.textContent).toContain('(v2.0.0)');
    expect(container.querySelector(`[data-testid="inv-location-version-${LOC_V1.locationId}"]`)?.textContent).toBe('v1.0.0');
    expect(container.querySelector(`[data-testid="inv-location-version-${LOC_V2.locationId}"]`)?.textContent).toBe('v2.0.0');
  });

  it('after confirmed 201 + refresh 503, retries only read-only GET on unchanged submit or refresh, clears warning, never sends a second POST, and allows intentional new version', async () => {
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({
      items: [ACTIVE_CONTRIBUTION],
      nextCursor: null,
    });
    const listSpy = vi
      .spyOn(fabricObservation, 'projectLocations')
      .mockResolvedValueOnce({ items: [LOC_V1], nextCursor: null })
      .mockRejectedValueOnce(makeProblem(503, 'NET-0503', 'List refresh timeout', 'Catalogue read replica lagging'))
      .mockResolvedValueOnce({ items: [LOC_V21, LOC_V1], nextCursor: null })
      .mockResolvedValueOnce({ items: [LOC_V22, LOC_V21, LOC_V1], nextCursor: null });

    const catalogueSpy = vi
      .spyOn(fabricObservation, 'catalogueProjectLocation')
      .mockResolvedValueOnce(LOC_V21)
      .mockResolvedValueOnce(LOC_V22);
    vi.spyOn(fabricObservation, 'projectReplicas').mockResolvedValue({
      ...REPLICA_OBS_V1,
      locationId: LOC_V21.locationId,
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
      setInputValue(pathInput, 'nested/v2/train-v2.bin');
      setInputValue(sizeInput, '4');
      setInputValue(nameInput, 'chest-xray-qa');
      setInputValue(versionInput, '2.1.0');
    });

    // 1) Initial submit -> POST 201 + refresh 503
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(catalogueSpy).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[data-testid="inv-upload-success"]')?.textContent).toContain(LOC_V21.uri);
    expect(container.querySelector('[data-testid="inv-upload-partial-warning"]')?.getAttribute('role')).toBe('alert');
    expect(container.querySelector('[data-testid="inv-upload-refresh-retry-btn"]')).not.toBeNull();

    // 2) Re-submitting unchanged form MUST retry ONLY GET refresh (no second POST, no 409) and clear warning on 200
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(catalogueSpy).toHaveBeenCalledTimes(1);
    expect(listSpy).toHaveBeenCalledTimes(3);
    expect(container.querySelector('[data-testid="inv-upload-partial-warning"]')).toBeNull();
    expect(container.querySelector('[data-testid="inv-upload-error"]')).toBeNull();

    // 3) Re-submitting unchanged form again after recovery MUST STILL not send a second POST
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(catalogueSpy).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[data-testid="inv-upload-error"]')).toBeNull();
    expect(container.querySelector('[data-testid="inv-upload-already-committed-status"]')?.getAttribute('role')).toBe('status');

    // 4) Intentional new submission (changing version to 2.2.0) MUST send a new POST with a rotated key
    await act(async () => {
      setInputValue(versionInput, '2.2.0');
    });
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(catalogueSpy).toHaveBeenCalledTimes(2);
    expect(catalogueSpy.mock.calls[1][2]).not.toBe(catalogueSpy.mock.calls[0][2]);
    expect(container.querySelector('[data-testid="inv-upload-success"]')?.textContent).toContain(LOC_V22.uri);
  });

  it('clears post-upload partial warning when the top-level catalogue refresh button succeeds and still blocks unchanged re-POST', async () => {
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({
      items: [ACTIVE_CONTRIBUTION],
      nextCursor: null,
    });
    vi.spyOn(fabricObservation, 'projectLocations')
      .mockResolvedValueOnce({ items: [LOC_V1], nextCursor: null })
      .mockRejectedValueOnce(makeProblem(503, 'NET-0503', 'List refresh timeout', 'Catalogue read replica lagging'))
      .mockResolvedValueOnce({ items: [LOC_V21, LOC_V1], nextCursor: null });
    const catalogueSpy = vi.spyOn(fabricObservation, 'catalogueProjectLocation').mockResolvedValueOnce(LOC_V21);
    vi.spyOn(fabricObservation, 'projectReplicas').mockResolvedValue({
      ...REPLICA_OBS_V1,
      locationId: LOC_V21.locationId,
    });

    await act(async () => {
      root.render(<InvFileExplorer projectId={PROJECT_ID} />);
      await Promise.resolve();
    });

    const form = container.querySelector<HTMLFormElement>('[data-testid="inv-upload-form"]')!;
    await act(async () => {
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-path-input"]')!, 'nested/v2/train-v2.bin');
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-size-input"]')!, '4');
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-name-input"]')!, 'chest-xray-qa');
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-version-input"]')!, '2.1.0');
    });
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });
    expect(container.querySelector('[data-testid="inv-upload-partial-warning"]')).not.toBeNull();

    // Clicking the separate top-level "목록 새로고침" restores list and clears the partial warning
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="inv-catalogue-refresh-btn"]')!.click();
      await Promise.resolve();
    });
    expect(container.querySelector('[data-testid="inv-upload-partial-warning"]')).toBeNull();

    // Unchanged submit afterward still issues ZERO second POST
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });
    expect(catalogueSpy).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[data-testid="inv-upload-error"]')).toBeNull();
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

    const detail = container.querySelector('[data-testid="inv-canonical-detail"]');
    expect(detail).not.toBeNull();
    expect(detail?.textContent).toContain(LOC_V1.uri);
    expect(container.querySelector('[data-testid="inv-detail-version-badge"]')?.textContent).toBe('v1.0.0');
    expect(container.querySelector('[data-testid="inv-detail-sha256"]')?.textContent).toBe(LOC_V1.checksumSha256);
    expect(container.querySelector('[data-testid="inv-detail-replica-counts"]')).toBeNull();

    const partialAlert = container.querySelector('[data-testid="inv-replica-partial-error"]');
    expect(partialAlert?.getAttribute('role')).toBe('alert');
    expect(partialAlert?.textContent).toContain('503 NET-0503');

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

  it('surfaces RFC 9457 409 GRAPH-0002 duplicate URI and 403 AUTH-0030 errors honestly without mutating list', async () => {
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({
      items: [ACTIVE_CONTRIBUTION],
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

    const form = container.querySelector<HTMLFormElement>('[data-testid="inv-upload-form"]')!;
    await act(async () => {
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-path-input"]')!, 'splits/train.parquet');
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-size-input"]')!, '4096');
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-name-input"]')!, 'chest-xray-qa');
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-version-input"]')!, '1.0.0');
    });

    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(container.querySelector('[data-testid="inv-upload-error"]')?.textContent).toContain('409 GRAPH-0002');
    expect(container.querySelector('[data-testid="inv-upload-success"]')).toBeNull();

    await act(async () => {
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="inv-upload-version-input"]')!, '3.0.0');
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
