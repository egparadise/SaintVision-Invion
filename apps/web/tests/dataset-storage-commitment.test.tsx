// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { DatasetAndStorageCommitmentPanel } from '../src/features/mlops/DatasetAndStorageCommitmentPanel';
import { ModelLineageView } from '../src/features/mlops/ModelLineageView';
import {
  isDatasetCreateResponse,
  isDatasetVersionRegisterResponse,
  isStoredCommitmentResponse,
} from '../src/shared/api/datasetStorageCommitment';

const PROJECT_ID = 'prj_01JAAAAAAAAAAAAAAAAAAAAAAA';
const DATASET_ID = 'dst_01JBBBBBBBBBBBBBBBBBBBBBBB';
const DATASET_VER_ID = 'dsv_01JCCCCCCCCCCCCCCCCCCCCCCC';
const MODEL_ID = 'mdl_01JDDDDDDDDDDDDDDDDDDDDDDD';
const RUN_ID = 'run_01JEEEEEEEEEEEEEEEEEEEEEEE';
const MEASUREMENT_ID = '3c3ec8ee-0fb7-457f-a112-978ca4845ee6';
const SHA_64 = 'a'.repeat(64);
const TRACE_ID = '0123456789abcdef0123456789abcdef';

function jsonResponse(body: unknown, status = 201, contentType = 'application/json'): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': contentType },
  });
}

function problemResponse(status: number, code: string, detail: string, title = 'Request rejected'): Response {
  return jsonResponse(
    {
      type: `https://saintvision.invenio/problems/${code.toLowerCase()}`,
      title,
      status,
      code,
      category: code.split('-')[0],
      detail,
      retryable: status >= 500,
      traceId: TRACE_ID,
      causeRef: null,
      evidenceId: null,
    },
    status,
    'application/problem+json',
  );
}

function setInputValue(el: HTMLInputElement | HTMLSelectElement, value: string): void {
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
  setter?.call(el, value);
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('Dataset registration and stored model commitment UI (a3308066 contract)', () => {
  let container: HTMLDivElement;
  let root: Root;
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it('says that the storage comparison covers recorded metadata, not the stored file', async () => {
    globalThis.fetch = vi.fn(async () => jsonResponse({ items: [], nextCursor: null }, 200)) as unknown as typeof fetch;
    await act(async () => {
      root.render(<DatasetAndStorageCommitmentPanel projectId={PROJECT_ID} canRequest canApprove />);
    });
    const guidance = container.querySelector('[data-testid="dataset-declared-guidance"]')!.textContent;
    expect(guidance).toContain('저장소에 기록된 해시·크기와 일치하는지만 나타내며, 저장된 파일을 읽어 확인한 결과가 아닙니다');
    expect(guidance).not.toContain('실물 일치');
  });

  it('validates strict fail-closed response guards and rejects extra or falsified fields', () => {
    const validDataset = {
      datasetId: DATASET_ID,
      projectId: PROJECT_ID,
      name: 'corpus-a',
      sensitivity: 'internal',
    };
    expect(isDatasetCreateResponse(validDataset)).toBe(true);
    expect(isDatasetCreateResponse({ ...validDataset, extra: 1 })).toBe(false);

    const validVersion = {
      datasetId: DATASET_ID,
      projectId: PROJECT_ID,
      datasetVersionId: DATASET_VER_ID,
      version: '1.0.0',
      contentSha256: SHA_64,
      byteSize: 1024,
      recordCount: 10,
      uri: 's3://bucket/data.parquet',
      metadataSource: 'declared',
      storageMetadataMatched: true,
    };
    expect(isDatasetVersionRegisterResponse(validVersion)).toBe(true);
    expect(isDatasetVersionRegisterResponse({ ...validVersion, metadataSource: 'verified' })).toBe(false);
    expect(isDatasetVersionRegisterResponse({ ...validVersion, unknownField: true })).toBe(false);

    const validCommit = {
      modelId: MODEL_ID,
      version: '1.0.0',
      sourceRunId: RUN_ID,
      manifestHash: SHA_64,
      measurementId: MEASUREMENT_ID,
      committed: true,
      evidenceKind: 'stored-object-v1',
      provesNodeReadiness: false,
      executionVerified: false,
    };
    expect(isStoredCommitmentResponse(validCommit)).toBe(true);
    expect(isStoredCommitmentResponse({ ...validCommit, measurementId: 'mvm_01JFFFFFFFFFFFFFFFFFFFFFFF' })).toBe(false);
    expect(isStoredCommitmentResponse({ ...validCommit, provesNodeReadiness: true })).toBe(false);
    expect(isStoredCommitmentResponse({ ...validCommit, executionVerified: true })).toBe(false);
    expect(isStoredCommitmentResponse({ ...validCommit, evidenceKind: 'node-verified-v1' })).toBe(false);
  });

  it('creates a dataset and registers a version with declared-metadata notice and exact storageMetadataMatched', async () => {
    const calls: Array<{ url: string; method: string; body: Record<string, unknown>; idemp: string | null }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      const url = String(input);
      calls.push({
        url,
        method: init?.method || 'GET',
        body: JSON.parse(String(init?.body || '{}')),
        idemp: headers.get('Idempotency-Key'),
      });
      if (url.endsWith('/datasets')) {
        return jsonResponse({
          datasetId: DATASET_ID,
          projectId: PROJECT_ID,
          name: 'vision-corpus',
          sensitivity: 'restricted',
          description: 'clinical sample',
        });
      }
      return jsonResponse({
        datasetId: DATASET_ID,
        projectId: PROJECT_ID,
        datasetVersionId: DATASET_VER_ID,
        version: '1.2.0',
        contentSha256: SHA_64,
        byteSize: 4096,
        recordCount: 120,
        uri: 's3://saintvision-objects/corpus.tar',
        metadataSource: 'declared',
        storageMetadataMatched: false,
      });
    }) as typeof fetch;

    await act(async () => {
      root.render(
        <DatasetAndStorageCommitmentPanel
          projectId={PROJECT_ID}
          canRequest={true}
          canApprove={false}
        />,
      );
    });

    const nameInput = container.querySelector('[data-testid="input-dataset-name"]') as HTMLInputElement;
    const sensSelect = container.querySelector('[data-testid="select-dataset-sensitivity"]') as HTMLSelectElement;
    const descInput = container.querySelector('[data-testid="input-dataset-description"]') as HTMLInputElement;
    const createBtn = container.querySelector('[data-testid="btn-create-dataset"]') as HTMLButtonElement;

    await act(async () => {
      setInputValue(nameInput, 'vision-corpus');
      setInputValue(sensSelect, 'restricted');
      setInputValue(descInput, 'clinical sample');
    });
    await act(async () => {
      createBtn.click();
    });

    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(`/v1/projects/${PROJECT_ID}/datasets`);
    expect(calls[0].idemp).toBeTruthy();
    expect(calls[0].body).toEqual({
      name: 'vision-corpus',
      sensitivity: 'restricted',
      description: 'clinical sample',
    });
    expect(container.querySelector('[data-testid="created-dataset-id"]')?.textContent).toBe(DATASET_ID);

    // Dataset ID is auto-filled into version registration form
    const verDatasetInput = container.querySelector('[data-testid="input-dataset-version-dataset-id"]') as HTMLInputElement;
    expect(verDatasetInput.value).toBe(DATASET_ID);

    await act(async () => {
      setInputValue(container.querySelector('[data-testid="input-dataset-version-tag"]') as HTMLInputElement, '1.2.0');
      setInputValue(container.querySelector('[data-testid="input-dataset-version-bytes"]') as HTMLInputElement, '4096');
      setInputValue(container.querySelector('[data-testid="input-dataset-version-records"]') as HTMLInputElement, '120');
      setInputValue(container.querySelector('[data-testid="input-dataset-version-sha256"]') as HTMLInputElement, SHA_64);
      setInputValue(container.querySelector('[data-testid="input-dataset-version-uri"]') as HTMLInputElement, 's3://saintvision-objects/corpus.tar');
    });
    await act(async () => {
      (container.querySelector('[data-testid="btn-register-dataset-version"]') as HTMLButtonElement).click();
    });

    expect(calls).toHaveLength(2);
    expect(calls[1].url).toBe(`/v1/projects/${PROJECT_ID}/datasets/${DATASET_ID}/versions`);
    expect(calls[1].idemp).toBeTruthy();
    expect(calls[1].body).toEqual({
      version: '1.2.0',
      contentSha256: SHA_64,
      byteSize: 4096,
      recordCount: 120,
      uri: 's3://saintvision-objects/corpus.tar',
    });

    expect(container.querySelector('[data-testid="dataset-version-declared-notice"]')?.textContent).toContain(
      '등록한 사람이 신고한 값입니다 (metadataSource=declared)',
    );
    expect(container.querySelector('[data-testid="dataset-version-storage-matched"]')?.textContent).toContain('false');
  });

  it('commits a stored model and clearly displays that stored-object-v1 does not prove node readiness or execution', async () => {
    const keys: string[] = [];
    let attempt = 0;
    globalThis.fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      attempt += 1;
      const headers = new Headers(init?.headers);
      keys.push(headers.get('Idempotency-Key') || '');
      if (attempt === 1) {
        return problemResponse(502, 'NET-0502', 'Upstream gateway lost response');
      }
      return jsonResponse({
        modelId: MODEL_ID,
        version: '2.0.0',
        sourceRunId: RUN_ID,
        manifestHash: SHA_64,
        measurementId: MEASUREMENT_ID,
        committed: true,
        evidenceKind: 'stored-object-v1',
        provesNodeReadiness: false,
        executionVerified: false,
      });
    }) as typeof fetch;

    await act(async () => {
      root.render(
        <DatasetAndStorageCommitmentPanel
          projectId={PROJECT_ID}
          initialModelId={MODEL_ID}
          initialVersion="2.0.0"
          canRequest={false}
          canApprove={true}
        />,
      );
    });

    // canRequest=false blocks dataset actions while canApprove=true allows commitment
    expect((container.querySelector('[data-testid="btn-create-dataset"]') as HTMLButtonElement).disabled).toBe(true);
    expect(container.querySelector('[data-testid="dataset-create-permission-banner"]')).not.toBeNull();

    await act(async () => {
      setInputValue(container.querySelector('[data-testid="input-commitment-license"]') as HTMLInputElement, 'Apache-2.0');
      setInputValue(container.querySelector('[data-testid="select-commitment-classification"]') as HTMLSelectElement, 'internal');
    });

    const commitBtn = container.querySelector('[data-testid="btn-commit-stored-model"]') as HTMLButtonElement;
    // First attempt returns 502 (lost response) -> preserves Idempotency-Key
    await act(async () => {
      commitBtn.click();
    });
    const firstErr = container.querySelector('[data-testid="storage-commitment-error"]');
    expect(firstErr?.getAttribute('data-error-category')).toBe('network_or_lost_response');

    // Retry sends the EXACT same Idempotency-Key
    await act(async () => {
      commitBtn.click();
    });
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBeTruthy();
    expect(keys[1]).toBe(keys[0]);

    const warning = container.querySelector('[data-testid="storage-commitment-truth-warning"]')?.textContent || '';
    expect(warning).toContain('저장된 파일 확인일 뿐 기기 설치나 실행 확인이 아닙니다');
    expect(warning).toContain('evidenceKind=stored-object-v1');
    expect(warning).toContain('provesNodeReadiness=false');
    expect(warning).toContain('executionVerified=false');
    expect(container.querySelector('[data-testid="commitment-measurement-id"]')?.textContent).toBe(MEASUREMENT_ID);
  });

  it('clearly distinguishes 403 permission denied, 409 missing measurement, and 409 content conflict errors', async () => {
    const queue: Response[] = [
      problemResponse(403, 'AUTH-PROJECT-SCOPE', 'Project approver permission required'),
      problemResponse(409, 'GRAPH-0002', 'Verified stored model file required.'),
      problemResponse(409, 'GRAPH-0002', 'Dataset location or stored metadata does not match.'),
    ];
    globalThis.fetch = vi.fn(async () => queue.shift() as Response) as typeof fetch;

    await act(async () => {
      root.render(
        <DatasetAndStorageCommitmentPanel
          projectId={PROJECT_ID}
          initialModelId={MODEL_ID}
          initialVersion="1.0.0"
          canRequest={true}
          canApprove={true}
        />,
      );
    });

    await act(async () => {
      setInputValue(container.querySelector('[data-testid="input-commitment-license"]') as HTMLInputElement, 'MIT');
    });

    const commitBtn = container.querySelector('[data-testid="btn-commit-stored-model"]') as HTMLButtonElement;
    // 1) 403 Permission Denied
    await act(async () => {
      commitBtn.click();
    });
    const err403 = container.querySelector('[data-testid="storage-commitment-error"]');
    expect(err403?.getAttribute('data-error-category')).toBe('permission_denied');
    expect(err403?.textContent).toContain('권한 없음');

    // 2) 409 Missing Measurement
    await act(async () => {
      commitBtn.click();
    });
    const errNoMeasurement = container.querySelector('[data-testid="storage-commitment-error"]');
    expect(errNoMeasurement?.getAttribute('data-error-category')).toBe('commitment_unconfirmed');
    expect(errNoMeasurement?.textContent).toContain('측정 기록이 없거나');
    expect(errNoMeasurement?.textContent).toContain('이미 확정');
    expect(errNoMeasurement?.textContent).toContain('측정값과 다를');

    // 3) 409 Content Conflict on dataset version registration
    await act(async () => {
      setInputValue(container.querySelector('[data-testid="input-dataset-version-dataset-id"]') as HTMLInputElement, DATASET_ID);
      setInputValue(container.querySelector('[data-testid="input-dataset-version-tag"]') as HTMLInputElement, '1.0.0');
      setInputValue(container.querySelector('[data-testid="input-dataset-version-bytes"]') as HTMLInputElement, '10');
      setInputValue(container.querySelector('[data-testid="input-dataset-version-records"]') as HTMLInputElement, '1');
      setInputValue(container.querySelector('[data-testid="input-dataset-version-sha256"]') as HTMLInputElement, SHA_64);
      setInputValue(container.querySelector('[data-testid="input-dataset-version-uri"]') as HTMLInputElement, 'inv://files/00000000-0000-0000-0000-000000000001/00000000-0000-0000-0000-000000000002');
    });
    await act(async () => {
      (container.querySelector('[data-testid="btn-register-dataset-version"]') as HTMLButtonElement).click();
    });
    const errConflict = container.querySelector('[data-testid="dataset-version-error"]');
    expect(errConflict?.getAttribute('data-error-category')).toBe('content_conflict');
    expect(errConflict?.textContent).toContain('내용 충돌');
  });

  it('mounts cleanly inside ModelLineageView tab and respects fail-closed canRequest/canApprove defaults', async () => {
    await act(async () => {
      root.render(<ModelLineageView projectId={PROJECT_ID} />);
    });
    const tabBtn = container.querySelector('[data-testid="tab-dataset-commitment"]') as HTMLButtonElement;
    expect(tabBtn).not.toBeNull();
    await act(async () => {
      tabBtn.click();
    });
    expect(container.querySelector('[data-testid="dataset-storage-commitment-panel"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="dataset-create-permission-banner"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="storage-commitment-permission-banner"]')).not.toBeNull();
  });

  it.each(['create', 'version', 'measure', 'commit'])('discards a late %s reply after switching projects', async (operation) => {
    let finish!: (response: Response) => void;
    globalThis.fetch = vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; })) as typeof fetch;
    const show = (id: string) => act(async () => {
      root.render(<DatasetAndStorageCommitmentPanel projectId={id} canRequest canApprove />);
    });
    const field = (id: string) => container.querySelector('[data-testid="' + id + '"]') as HTMLInputElement;
    await show(PROJECT_ID);
    const inputs = {
      'dataset-name': 'example', 'dataset-version-dataset-id': DATASET_ID, 'dataset-version-tag': '1.0.0',
      'dataset-version-sha256': SHA_64, 'dataset-version-bytes': '5', 'dataset-version-records': '1',
      'dataset-version-uri': 'https://example.invalid/data', 'commitment-model-id': MODEL_ID,
      'commitment-version': '1.0.0', 'commitment-license': 'internal',
      'measurement-uri': 'inv://files/00000000-0000-0000-0000-000000000001/00000000-0000-0000-0000-000000000002',
    };
    await act(async () => {
      for (const [name, value] of Object.entries(inputs)) setInputValue(field('input-' + name), value);
    });
    const target = operation === 'create' ? 'create-dataset' :
      operation === 'version' ? 'register-dataset-version' : operation === 'measure' ? 'measure-stored-model' : 'commit-stored-model';
    await act(async () => { field('btn-' + target).click(); });
    expect(globalThis.fetch).toHaveBeenCalledOnce();
    await show('prj_01JBBBBBBBBBBBBBBBBBBBBBBB');
    await act(async () => {
      finish(operation === 'create'
        ? jsonResponse({ datasetId: DATASET_ID, projectId: PROJECT_ID, name: 'example', sensitivity: 'internal' })
        : problemResponse(409, 'GRAPH-0002', 'Verified stored model file required.'));
    });
    for (const name of Object.keys(inputs)) expect(field('input-' + name).value).toBe('');
    expect(container.querySelector('[data-error-category], [data-testid$="-result"]')).toBeNull();
  });
});
