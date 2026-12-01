// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ModelStudioView } from '../src/features/desktop/ModelStudioView';
import {
  computeBinarySha256Hex,
  isModelExecutionManifestObservation,
  isReplicaRepairPlanResponse,
  type ModelExecutionManifestObservation,
  type ReplicaRepairPlanResponse,
} from '../src/shared/api/modelExecutionObservation';
import type { ModelRetryPrepareResult, NodeItem } from '../src/contracts/types';

const PROJECT_ID = 'prj_01JVFGM0400000000000000001';
const MODEL_ID = 'mdl_01JVFGM0400000000000000001';
const MODEL_VERSION = '2.1.0';
const NODE_1_ID = 'nod_01JVFGM0400000000000000001';
const NODE_2_ID = 'nod_01JVFGM0400000000000000002';
const LOC_0_ID = 'dtl_01JVFGM0400000000000000000';
const LOC_1_ID = 'dtl_01JVFGM0400000000000000001';
const RUN_PARENT_ID = 'run_01JVFGM0400000000000000001';
const RUN_CHILD_ID = 'run_01JVFGM0400000000000000002';
const RUN_ROOT_ID = 'run_01JVFGM0400000000000000000';
const TENANT_ID = 'ten_01JVFGM0400000000000000001';
const MEASUREMENT_ID = 'mvm_01JVFGM0400000000000000001';
const TRACE_ID = '0123456789abcdef0123456789abcdef';
const SHA_A = 'a'.repeat(64);
const SHA_B = 'b'.repeat(64);
const SHA_MANIFEST = 'c'.repeat(64);

function makeProblem(status: number, code: string, category: string, detail: string, retryable = false) {
  return {
    type: 'about:blank',
    title: status >= 500 ? 'Service Unavailable' : status === 409 ? 'Conflict' : 'Forbidden',
    status,
    code,
    category,
    detail,
    retryable,
    traceId: TRACE_ID,
    causeRef: null,
    evidenceId: null,
  };
}

const CLUSTER_NODES: NodeItem[] = [
  {
    id: NODE_1_ID,
    hostname: 'Node-01-WinMain',
    status: 'online',
    cpuCores: 16,
    allocatableCores: 14,
    memoryBytes: 64 * 1024 ** 3,
    gpuName: 'RTX 4090',
    gpuVramTotalBytes: 24 * 1024 ** 3,
    gpuVramUsedBytes: 4 * 1024 ** 3,
    schedulable: true,
    observationOnly: false,
  },
  {
    id: NODE_2_ID,
    hostname: 'Node-02-WinWork',
    status: 'online',
    cpuCores: 16,
    allocatableCores: 12,
    memoryBytes: 64 * 1024 ** 3,
    gpuName: 'RTX 4080',
    gpuVramTotalBytes: 16 * 1024 ** 3,
    gpuVramUsedBytes: 2 * 1024 ** 3,
    schedulable: true,
    observationOnly: false,
  },
];

const EXECUTION_MANIFEST_DEGRADED: ModelExecutionManifestObservation = {
  projectId: PROJECT_ID,
  modelId: MODEL_ID,
  version: MODEL_VERSION,
  manifestHash: SHA_MANIFEST,
  observedAt: '2026-12-01T14:00:00Z',
  shards: [
    { index: 0, offset: 0, byteLength: 4096, sha256: SHA_A },
    { index: 1, offset: 4096, byteLength: 4096, sha256: SHA_B },
  ],
  shardLocations: [
    {
      shardIndex: 0,
      locationId: LOC_0_ID,
      locationVersion: 1,
      readyNodes: [NODE_1_ID],
      materialisable: true,
    },
    {
      shardIndex: 1,
      locationId: LOC_1_ID,
      locationVersion: 1,
      readyNodes: [],
      materialisable: false,
    },
  ],
  licensePolicy: 'internal-medical-v1',
  classification: 'restricted',
  materialisable: false,
  executionAuthorized: false,
  requiresExecutionRevalidation: true,
};

const EXECUTION_MANIFEST_HEALTHY: ModelExecutionManifestObservation = {
  ...EXECUTION_MANIFEST_DEGRADED,
  observedAt: '2026-12-01T14:05:00Z',
  shardLocations: [
    {
      shardIndex: 0,
      locationId: LOC_0_ID,
      locationVersion: 1,
      readyNodes: [NODE_1_ID, NODE_2_ID],
      materialisable: true,
    },
    {
      shardIndex: 1,
      locationId: LOC_1_ID,
      locationVersion: 1,
      readyNodes: [NODE_2_ID],
      materialisable: true,
    },
  ],
  materialisable: true,
};

const REPAIR_PLAN_DEGRADED: ReplicaRepairPlanResponse = {
  projectId: PROJECT_ID,
  observedAt: '2026-12-01T14:01:00Z',
  replicaFactor: 2,
  locations: 2,
  healthy: 0,
  underReplicated: 1,
  atRisk: 1,
  unreplicated: 1,
  items: [
    {
      locationId: LOC_0_ID,
      ready: 1,
      desired: 2,
      deficit: 1,
      classification: 'at_risk',
      sourceNodes: [NODE_1_ID],
      unusable: { stale: 1 },
    },
    {
      locationId: LOC_1_ID,
      ready: 0,
      desired: 2,
      deficit: 2,
      classification: 'unreplicated',
      sourceNodes: [],
      unusable: { corrupt: 1 },
    },
  ],
  truncated: false,
  repairPerformed: false,
};

const MODEL_RETRY_RESULT: ModelRetryPrepareResult = {
  rootRunId: RUN_ROOT_ID,
  parentRunId: RUN_PARENT_ID,
  generation: 2,
  run: {
    runId: RUN_CHILD_ID,
    tenantId: TENANT_ID,
    projectId: PROJECT_ID,
    state: 'planned',
    version: 1,
    attempt: 0,
  },
  placement: {
    runId: RUN_CHILD_ID,
    nodeId: NODE_1_ID,
    snapshotId: SHA_A,
    policyVersion: 'v1alpha1',
    leases: [
      {
        leaseId: 'lse_01JVFGM0400000000000000001',
        tenantId: TENANT_ID,
        runId: RUN_CHILD_ID,
        resourceId: 'res_01JVFGM0400000000000000001',
        amount: 8589934592,
        fencingToken: '33333333-3333-4333-8333-333333333333:1',
        grantedAt: '2026-12-01T14:15:00Z',
        expiresAt: '2026-12-01T15:00:00Z',
      },
    ],
  },
  requiresFrozenInputAndApproval: true,
};

function setInputValue(input: HTMLInputElement, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
}

function getHeaderCaseInsensitive(init: RequestInit | undefined, name: string): string | null {
  const headers = init?.headers;
  if (!headers) return null;
  if (headers instanceof Headers) return headers.get(name);
  if (Array.isArray(headers)) {
    const found = headers.find(([k]) => k.toLowerCase() === name.toLowerCase());
    return found ? found[1] : null;
  }
  const key = Object.keys(headers).find((k) => k.toLowerCase() === name.toLowerCase());
  return key ? (headers as Record<string, string>)[key] : null;
}

describe('VF-GM-04 Model Studio Shard/Replica & Import/Repair/Run Workbench', () => {
  let container: HTMLDivElement;
  let root: Root;
  let originalFetch: typeof globalThis.fetch;

  beforeEach(() => {
    (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    originalFetch = globalThis.fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it('rejects fail-closed contract violations for execution manifest and replica repair plan', () => {
    expect(isModelExecutionManifestObservation(EXECUTION_MANIFEST_DEGRADED)).toBe(true);
    expect(
      isModelExecutionManifestObservation({
        ...EXECUTION_MANIFEST_DEGRADED,
        executionAuthorized: true,
      })
    ).toBe(false);
    expect(
      isModelExecutionManifestObservation({
        ...EXECUTION_MANIFEST_DEGRADED,
        requiresExecutionRevalidation: false,
      })
    ).toBe(false);
    expect(
      isModelExecutionManifestObservation({
        ...EXECUTION_MANIFEST_DEGRADED,
        materialisable: true, // disagrees with shard 1 having 0 readyNodes
      })
    ).toBe(false);

    expect(isReplicaRepairPlanResponse(REPAIR_PLAN_DEGRADED)).toBe(true);
    expect(
      isReplicaRepairPlanResponse({
        ...REPAIR_PLAN_DEGRADED,
        repairPerformed: true,
      })
    ).toBe(false);
  });

  it('computes exact raw-byte SHA-256 for non-UTF-8 binary weights (0xFF 0x00 0x80 0x41)', async () => {
    const rawBytes = new Uint8Array([0xff, 0x00, 0x80, 0x41]);
    const file = new Blob([rawBytes], { type: 'application/octet-stream' });
    const hex = await computeBinarySha256Hex(file);
    expect(hex).toBe('b600fe4ff8c3ad2b50a235b441ddac056313063262356f1a008f4757b1d5f638');
  });

  it('observes degraded and recovered execution-manifest shards/replicas with 503 retry recovery', async () => {
    let callCount = 0;
    globalThis.fetch = vi.fn().mockImplementation((url: string) => {
      expect(url).toBe(
        `/v1/projects/${PROJECT_ID}/models/${MODEL_ID}/versions/${MODEL_VERSION}/execution-manifest`
      );
      callCount += 1;
      if (callCount === 1) {
        return Promise.resolve(
          new Response(
            JSON.stringify(makeProblem(503, 'MODEL-0007', 'MODEL', 'catalogue temporarily unavailable', true)),
            { status: 503, headers: { 'Content-Type': 'application/problem+json' } }
          )
        );
      }
      if (callCount === 2) {
        return Promise.resolve(
          new Response(JSON.stringify(EXECUTION_MANIFEST_DEGRADED), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          })
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify(EXECUTION_MANIFEST_HEALTHY), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );
    });

    await act(async () => {
      root.render(<ModelStudioView projectId={PROJECT_ID} clusterNodes={CLUSTER_NODES} />);
    });

    // Zero automatic fetch on mount
    expect(globalThis.fetch).not.toHaveBeenCalled();

    const mInput = container.querySelector<HTMLInputElement>('[data-testid="manifest-model-id-input"]')!;
    const vInput = container.querySelector<HTMLInputElement>('[data-testid="manifest-version-input"]')!;
    await act(async () => {
      setInputValue(mInput, MODEL_ID);
      setInputValue(vInput, MODEL_VERSION);
    });

    // 1st attempt -> 503 error alert
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="fetch-execution-manifest-btn"]')!.click();
    });
    const errEl = container.querySelector('[data-testid="execution-manifest-error"]');
    expect(errEl?.getAttribute('role')).toBe('alert');
    expect(errEl?.textContent).toContain('MODEL-0007');
    expect(container.querySelector('[data-testid="execution-manifest-result"]')).toBeNull();

    // 2nd attempt via retry button -> degraded manifest (shard 0 ready, shard 1 missing)
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="retry-execution-manifest-btn"]')!.click();
    });
    expect(container.querySelector('[data-testid="execution-manifest-error"]')).toBeNull();
    expect(container.querySelector('[data-testid="manifest-materialisable-badge"]')?.textContent).toContain(
      'materialisable: false'
    );
    expect(container.querySelector('[data-testid="manifest-non-authority-notice"]')?.textContent).toContain(
      'executionAuthorized: false'
    );
    expect(container.querySelector('[data-testid="manifest-shard-state-0"]')?.textContent).toContain('구체화 가능');
    expect(container.querySelector('[data-testid="manifest-shard-state-1"]')?.textContent).toContain('복제본 부재');
    expect(container.querySelector(`[data-testid="manifest-location-${LOC_0_ID}"]`)?.textContent).toContain(
      'Node-01-WinMain'
    );

    // 3rd attempt -> recovered healthy manifest
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="fetch-execution-manifest-btn"]')!.click();
    });
    expect(container.querySelector('[data-testid="manifest-materialisable-badge"]')?.textContent).toContain(
      'materialisable: true'
    );
    expect(container.querySelector('[data-testid="manifest-shard-state-1"]')?.textContent).toContain('구체화 가능');
  });

  it('fetches read-only replica repair plan (repairPerformed: false) and recovers from 503', async () => {
    let calls = 0;
    globalThis.fetch = vi.fn().mockImplementation((url: string) => {
      expect(url).toBe(`/v1/projects/${PROJECT_ID}/storage/replica-repair-plan?replicaFactor=2&limit=50`);
      calls += 1;
      if (calls === 1) {
        return Promise.resolve(
          new Response(
            JSON.stringify(makeProblem(503, 'STOR-0005', 'STOR', 'storage catalogue degraded', true)),
            { status: 503, headers: { 'Content-Type': 'application/problem+json' } }
          )
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify(REPAIR_PLAN_DEGRADED), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );
    });

    await act(async () => {
      root.render(<ModelStudioView projectId={PROJECT_ID} clusterNodes={CLUSTER_NODES} />);
    });

    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="workbench-tab-repair-plan"]')!.click();
    });

    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="fetch-repair-plan-btn"]')!.click();
    });
    expect(container.querySelector('[data-testid="repair-plan-error"]')?.getAttribute('role')).toBe('alert');
    expect(container.querySelector('[data-testid="repair-plan-error"]')?.textContent).toContain('STOR-0005');

    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="retry-repair-plan-btn"]')!.click();
    });
    expect(container.querySelector('[data-testid="repair-plan-error"]')).toBeNull();
    expect(container.querySelector('[data-testid="repair-plan-readonly-notice"]')?.textContent).toContain(
      'repairPerformed: false'
    );
    expect(container.querySelector(`[data-testid="repair-plan-row-${LOC_0_ID}"]`)?.textContent).toContain(
      'Node-01-WinMain'
    );
    expect(container.querySelector(`[data-testid="repair-plan-row-${LOC_1_ID}"]`)?.textContent).toContain(
      '생존 소스 노드 없음'
    );
  });

  it('completes VF-CL-03 register (with 503 same-key retry & post-commit guard), verify, pin, and release', async () => {
    const regKeys: string[] = [];
    let regPostCalls = 0;
    let verifyPostCalls = 0;
    let pinPostCalls = 0;
    let releasePostCalls = 0;

    globalThis.fetch = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      const key = getHeaderCaseInsensitive(init, 'Idempotency-Key') || '';
      if (url.endsWith(`/models/${MODEL_ID}/versions`)) {
        regPostCalls += 1;
        regKeys.push(key);
        if (regPostCalls === 1) {
          return Promise.resolve(
            new Response(
              JSON.stringify(makeProblem(503, 'GRAPH-0003', 'GRAPH', 'registry writer busy', true)),
              { status: 503, headers: { 'Content-Type': 'application/problem+json' } }
            )
          );
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
              modelVersionId: 'mdv_01JABCDEF1234567890ABCDEF',
              modelId: MODEL_ID,
              version: MODEL_VERSION,
              stage: 'draft',
              contentSha256: SHA_A,
              byteSize: 4096,
              uri: `inv://models/cxr-seg@${MODEL_VERSION}`,
              createdAt: '2026-12-01T14:10:00Z',
            }),
            { status: 201, headers: { 'Content-Type': 'application/json' } }
          )
        );
      }
      if (url.endsWith(`/versions/${MODEL_VERSION}/verify`)) {
        verifyPostCalls += 1;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              modelVersionId: 'mdv_01JABCDEF1234567890ABCDEF',
              modelId: MODEL_ID,
              version: MODEL_VERSION,
              stage: 'draft',
              verifiedAt: '2026-12-01T14:11:00Z',
              verifiedMeasurementId: MEASUREMENT_ID,
              contentSha256: SHA_A,
              newlyVerified: true,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
        );
      }
      if (url.endsWith(`/versions/${MODEL_VERSION}/retention-pin`)) {
        pinPostCalls += 1;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              modelVersionId: 'mdv_01JABCDEF1234567890ABCDEF',
              modelId: MODEL_ID,
              version: MODEL_VERSION,
              stage: 'draft',
              retentionPinnedUntil: '2027-06-30T23:59:59Z',
              extended: true,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
        );
      }
      if (url.endsWith(`/versions/${MODEL_VERSION}/release`)) {
        releasePostCalls += 1;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              modelVersionId: 'mdv_01JABCDEF1234567890ABCDEF',
              modelId: MODEL_ID,
              version: MODEL_VERSION,
              stage: 'released',
              contentSha256: SHA_A,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
        );
      }
      throw new Error(`Unexpected URL: ${url}`);
    });

    await act(async () => {
      root.render(<ModelStudioView projectId={PROJECT_ID} clusterNodes={CLUSTER_NODES} />);
    });

    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="workbench-tab-registry"]')!.click();
    });

    await act(async () => {
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="vf-cl-03-model-id-input"]')!, MODEL_ID);
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="vf-cl-03-version-input"]')!, MODEL_VERSION);
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="register-sha256-input"]')!, SHA_A);
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="register-bytesize-input"]')!, '4096');
    });

    const regBtn = container.querySelector<HTMLButtonElement>('[data-testid="register-model-version-btn"]')!;
    // 1st POST -> 503
    await act(async () => {
      regBtn.click();
    });
    expect(container.querySelector('[data-testid="registry-workflow-error"]')?.textContent).toContain('GRAPH-0003');

    // 2nd POST (retry unchanged) -> SAME Idempotency-Key -> 201
    await act(async () => {
      regBtn.click();
    });
    expect(regPostCalls).toBe(2);
    expect(regKeys[0]).toBeTruthy();
    expect(regKeys[1]).toBe(regKeys[0]);
    expect(container.querySelector('[data-testid="registered-version-receipt"]')?.textContent).toContain(
      `inv://models/cxr-seg@${MODEL_VERSION}`
    );

    // 3rd submit (post-commit unchanged) -> ZERO extra POST!
    await act(async () => {
      regBtn.click();
    });
    expect(regPostCalls).toBe(2);
    expect(container.querySelector('[data-testid="registry-workflow-notice"]')?.textContent).toContain('중복 POST를 차단');

    // Step B: Verify
    await act(async () => {
      setInputValue(
        container.querySelector<HTMLInputElement>('[data-testid="verify-measurement-id-input"]')!,
        MEASUREMENT_ID
      );
    });
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="verify-model-btn"]')!.click();
    });
    expect(verifyPostCalls).toBe(1);
    expect(container.querySelector('[data-testid="verified-version-receipt"]')?.textContent).toContain(MEASUREMENT_ID);

    // Step C: Retention Pin
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="pin-model-btn"]')!.click();
    });
    expect(pinPostCalls).toBe(1);
    expect(container.querySelector('[data-testid="pinned-version-receipt"]')?.textContent).toContain(
      '2027-06-30T23:59:59Z'
    );

    // Step D: Release
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="release-model-btn"]')!.click();
    });
    expect(releasePostCalls).toBe(1);
    expect(container.querySelector('[data-testid="released-version-receipt"]')?.textContent).toContain('stage=released');
  });

  it('prepares model retry with 409 MODEL-0003 error handling, success receipt, and post-commit guard', async () => {
    let postCalls = 0;
    globalThis.fetch = vi.fn().mockImplementation((url: string) => {
      expect(url).toBe(`/v1/projects/${PROJECT_ID}/runs/${RUN_PARENT_ID}/model-retries`);
      postCalls += 1;
      if (postCalls === 1) {
        return Promise.resolve(
          new Response(
            JSON.stringify(makeProblem(409, 'MODEL-0003', 'MODEL', 'active retry exists', false)),
            { status: 409, headers: { 'Content-Type': 'application/problem+json' } }
          )
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify(MODEL_RETRY_RESULT), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        })
      );
    });

    await act(async () => {
      root.render(<ModelStudioView projectId={PROJECT_ID} clusterNodes={CLUSTER_NODES} />);
    });

    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="workbench-tab-run-retry"]')!.click();
    });

    await act(async () => {
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="retry-parent-run-input"]')!, RUN_PARENT_ID);
    });

    const submitBtn = container.querySelector<HTMLButtonElement>('[data-testid="prepare-model-retry-btn"]')!;
    await act(async () => {
      submitBtn.click();
    });
    expect(container.querySelector('[data-testid="model-retry-error"]')?.getAttribute('role')).toBe('alert');
    expect(container.querySelector('[data-testid="model-retry-error"]')?.textContent).toContain('MODEL-0003');

    // Retry -> 201
    await act(async () => {
      submitBtn.click();
    });
    expect(postCalls).toBe(2);
    expect(container.querySelector('[data-testid="model-retry-error"]')).toBeNull();
    expect(container.querySelector('[data-testid="model-retry-result"]')?.textContent).toContain(RUN_CHILD_ID);
    expect(container.querySelector('[data-testid="model-retry-approval-gate-notice"]')?.textContent).toContain(
      'requiresFrozenInputAndApproval: true'
    );

    // Duplicate unchanged submit -> blocked client-side (0 extra POST)
    await act(async () => {
      submitBtn.click();
    });
    expect(postCalls).toBe(2);
  });

  it('keeps strict single role="alert" on commitment 403 for desktop-browser CI compatibility', async () => {
    const onQueryModel = vi.fn().mockRejectedValue({
      type: 'about:blank',
      title: 'Forbidden',
      status: 403,
      detail: 'project grant revoked',
      code: 'AUTH-0030',
    });

    await act(async () => {
      root.render(
        <ModelStudioView
          projectId={PROJECT_ID}
          clusterNodes={CLUSTER_NODES}
          onQueryModel={onQueryModel}
        />
      );
    });

    await act(async () => {
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="model-id-input"]')!, MODEL_ID);
      setInputValue(container.querySelector<HTMLInputElement>('[data-testid="model-version-input"]')!, MODEL_VERSION);
    });

    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="query-model-btn"]')!.click();
    });

    const alerts = container.querySelectorAll('[role="alert"]');
    expect(alerts.length).toBe(1);
    expect(alerts[0].textContent).toContain('프로젝트 권한');
  });
});
