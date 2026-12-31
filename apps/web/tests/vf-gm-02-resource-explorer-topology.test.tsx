// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { ResourceExplorer } from '../src/features/desktop/ResourceExplorer';
import { DesktopShell } from '../src/features/desktop/DesktopShell';
import * as fabricApi from '../src/features/desktop/fabricControlApi';
import { observedNode } from '../src/shared/api/nodeObservation';
import type { NodeItem } from '../src/contracts/types';

const GiB = 1024 ** 3;

const mixedFiveNodeFleet: NodeItem[] = [
  {
    id: 'nod_vf02_win_gpu',
    hostname: 'Node-01-WinGPU',
    ipAddress: '10.42.0.11',
    status: 'online',
    os: 'windows',
    cpuCores: 16,
    cpuUsagePercent: 25,
    memoryTotalBytes: 64 * GiB,
    memoryUsedBytes: 24 * GiB,
    allocatableCores: 12,
    allocatableMemoryBytes: 40 * GiB,
    schedulable: true,
    observationOnly: false,
    gpuName: 'NVIDIA RTX 4090',
    gpuCount: 1,
    gpuVramTotalBytes: 24 * GiB,
    gpuVramUsedBytes: 8 * GiB,
    storageTotalBytes: 2048 * GiB,
    storageUsedBytes: 512 * GiB,
    heartbeatAt: '2026-12-01T08:00:00Z',
  },
  {
    id: 'nod_vf02_lin_gpu',
    hostname: 'Node-02-LinuxGPU',
    ipAddress: '10.42.0.12',
    status: 'online',
    os: 'linux',
    cpuCores: 24,
    cpuUsagePercent: 50,
    memoryTotalBytes: 128 * GiB,
    memoryUsedBytes: 64 * GiB,
    allocatableCores: 20,
    allocatableMemoryBytes: 96 * GiB,
    schedulable: true,
    observationOnly: false,
    gpuName: 'NVIDIA L40S',
    gpuCount: 2,
    gpuVramTotalBytes: 96 * GiB,
    gpuVramUsedBytes: 32 * GiB,
    storageTotalBytes: 4096 * GiB,
    storageUsedBytes: 1024 * GiB,
    heartbeatAt: '2026-12-01T08:00:00Z',
  },
  {
    id: 'nod_vf02_lin_cpu',
    hostname: 'Node-03-LinuxCPU',
    ipAddress: '10.42.0.13',
    status: 'online',
    os: 'linux',
    cpuCores: 8,
    cpuUsagePercent: 25,
    memoryTotalBytes: 32 * GiB,
    memoryUsedBytes: 8 * GiB,
    allocatableCores: 6,
    allocatableMemoryBytes: 24 * GiB,
    schedulable: true,
    observationOnly: false,
    gpuCount: 0,
    storageTotalBytes: 1024 * GiB,
    storageUsedBytes: 256 * GiB,
    heartbeatAt: '2026-12-01T08:00:00Z',
  },
  {
    id: 'nod_vf02_obs_only',
    hostname: 'Node-04-ObserveBuild',
    ipAddress: '192.168.45.225',
    status: 'online',
    os: 'linux',
    cpuCores: 16,
    cpuUsagePercent: 50,
    memoryTotalBytes: 64 * GiB,
    memoryUsedBytes: 32 * GiB,
    // Deliberately non-zero raw wire values to prove ADR-041 clamping in ResourceExplorer
    allocatableCores: 14,
    allocatableMemoryBytes: 48 * GiB,
    schedulable: false,
    observationOnly: true,
    gpuCount: 0,
    storageTotalBytes: 2048 * GiB,
    storageUsedBytes: 1024 * GiB,
    heartbeatAt: '2026-12-01T08:00:00Z',
  },
  {
    id: 'nod_vf02_lost_node',
    hostname: 'Node-05-WinLost',
    ipAddress: '10.42.0.15',
    status: 'lost',
    os: 'windows',
    telemetryUnavailable: true,
    cpuCores: 12,
    cpuUsagePercent: 100,
    memoryTotalBytes: 32 * GiB,
    memoryUsedBytes: 32 * GiB,
    // Deliberately non-zero raw wire values to prove lost-node clamping
    allocatableCores: 10,
    allocatableMemoryBytes: 24 * GiB,
    schedulable: false,
    observationOnly: false,
    gpuCount: 0,
    storageTotalBytes: 1024 * GiB,
    storageUsedBytes: 512 * GiB,
    heartbeatAt: '2026-12-01T07:30:00Z',
  },
];

describe('VF-GM-02 ResourceExplorer logical total vs physical topology regressions', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    vi.spyOn(fabricApi, 'getStorageContributions').mockResolvedValue({ items: [], nextCursor: null });
    vi.spyOn(fabricApi, 'getStorageLocations').mockResolvedValue({ items: [], nextCursor: null });
    vi.spyOn(fabricApi, 'getPoolCapacity').mockResolvedValue({
      poolId: 'pool-default',
      name: 'Training',
      memberCount: 2,
      activeMemberCount: 1,
      totalOffered: { cpuMillicores: 38000, ramBytes: 160 * GiB, gpuDevices: 3 },
      largestSingleNode: { cpuMillicores: 20000, ramBytes: 96 * GiB, gpuDevices: 2 },
      spareNow: { cpuMillicores: 26000, ramBytes: 104 * GiB, gpuDevices: 2 },
      unmeasuredNodes: ['nod_01JVF02N000000000000000002'],
      nodes: [
        {
          nodeId: 'nod_01JVF02N000000000000000001',
          hostname: 'worker-contract-01',
          offered: { cpuMillicores: 20000, ramBytes: 96 * GiB, gpuDevices: 2 },
          used: { cpuMillicores: 12000, ramBytes: 32 * GiB, gpuDevices: 1 },
          spare: { cpuMillicores: 8000, ramBytes: 64 * GiB, gpuDevices: 1 },
          measured: true,
        },
        {
          nodeId: 'nod_01JVF02N000000000000000002',
          hostname: 'worker-unmeasured-02',
          offered: { cpuMillicores: 18000, ramBytes: 64 * GiB, gpuDevices: 1 },
          used: { cpuMillicores: 0, ramBytes: 0, gpuDevices: 0 },
          spare: { cpuMillicores: 0, ramBytes: 0, gpuDevices: 0 },
          measured: false,
        },
      ],
      units: { cpu: 'millicores', ram: 'bytes', disk: 'bytes', gpu: 'devices' },
      note: 'Total is the pool sum; a single task is limited by largestSingleNode.',
    });
    vi.spyOn(fabricApi, 'getNodeDetail').mockResolvedValue({
      node: {
        nodeId: 'nod_vf02_win_gpu',
        hostname: 'Node-01-WinGPU',
        osType: 'windows',
        osVersion: 'Windows 11',
        agentVersion: '0.1.0',
        status: 'active',
        heartbeatSequence: 42,
        lastHeartbeatAt: '2026-12-01T08:00:00Z',
        enrolledAt: '2026-12-01T00:00:00Z',
        labels: {},
      },
      capabilities: [
        { capabilityId: 'cap_cpu_1', kind: 'cpu', deviceIndex: null, vendor: 'AMD', model: 'EPYC', totalQuantity: 16, unit: 'cores', divisible: true },
        { capabilityId: 'cap_gpu_1', kind: 'gpu', deviceIndex: 0, vendor: 'NVIDIA', model: 'RTX 4090', totalQuantity: 1, unit: 'devices', divisible: false },
      ],
    });
    vi.spyOn(fabricApi, 'getNodeResourceUsage').mockResolvedValue({
      source: 'execution-kernel',
      nodeId: 'nod_vf02_win_gpu',
      stateAsOf: '2026-12-01T08:00:00Z',
      resources: [
        {
          resourceId: 'res_01',
          kind: 'cpu',
          unit: 'millicores',
          capacity: 16000,
          offered: 12000,
          reserved: 4000,
          spare: 8000,
          measured: true,
          observedAt: '2026-12-01T08:00:00Z',
        },
        {
          resourceId: 'res_02',
          kind: 'gpu',
          unit: 'devices',
          capacity: 2,
          offered: 1,
          reserved: null,
          spare: null,
          measured: false,
          observedAt: null,
        },
      ],
    });
    vi.spyOn(fabricApi, 'getDiscoveryCandidates').mockResolvedValue({ items: [] });
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it('distinguishes absent canonical inventory telemetry from measured zero for CPU, RAM, GPU, and VRAM', async () => {
    // Exact canonical NodeResponse shape (telemetry omitted by schema)
    const canonicalWorker = observedNode({
      nodeId: 'nod_contract_worker',
      hostname: 'worker-contract',
      osType: 'linux',
      osVersion: 'test-os',
      agentVersion: 'test-agent',
      status: 'active',
      enrolledAt: '2026-09-21T09:00:00Z',
      lastHeartbeatAt: '2026-09-21T09:05:00Z',
      heartbeatSequence: 12,
      labels: { pool: 'test' },
    });

    await act(async () => {
      root.render(<ResourceExplorer nodes={[canonicalWorker]} initialTab="overview" />);
    });

    // Canonical active node must count as online/active
    expect(container.textContent).toContain('온라인: 1 / 1 Nodes');

    // Absent telemetry MUST render explicit unknown labels, NEVER measured 0 Cores / 0장 / 0 B
    expect(container.querySelector('[data-testid="logical-vcpu-card"]')?.textContent).toContain('용량 미확인');
    expect(container.querySelector('[data-testid="logical-vcpu-allocatable"]')?.textContent).toBe('미확인');
    expect(container.querySelector('[data-testid="logical-ram-card"]')?.textContent).toContain('용량 미확인');
    expect(container.querySelector('[data-testid="logical-ram-allocatable"]')?.textContent).toBe('미확인');
    expect(container.querySelector('[data-testid="logical-gpu-card"]')?.textContent).toContain('장치 미확인');
    expect(container.querySelector('[data-testid="logical-gpu-card"]')?.textContent).not.toContain('없음 (0장)');
    expect(container.querySelector('[data-testid="logical-gpu-vram"]')?.textContent).toBe('미확인');
    expect(container.querySelector('[data-testid="logical-gpu-vram"]')?.textContent).not.toBe('0 B');
    expect(container.querySelector('[data-testid="node-cpu-nod_contract_worker"]')?.textContent).toBe('CPU: 용량 미확인 (가용 미확인)');

    // Contrast 1: measured 0 GPU renders '없음 (0장)' and '0 B'
    await act(async () => {
      root.render(
        <ResourceExplorer
          nodes={[{ ...mixedFiveNodeFleet[2], gpuCount: 0, gpuVramTotalBytes: 0 }]}
          initialTab="overview"
        />
      );
    });
    expect(container.querySelector('[data-testid="logical-gpu-card"]')?.textContent).toContain('없음 (0장)');
    expect(container.querySelector('[data-testid="logical-gpu-vram"]')?.textContent).toBe('0 B');

    // Contrast 2: GPU count > 0 with absent VRAM (NaN) renders '미확인' rather than '0 B'
    await act(async () => {
      root.render(
        <ResourceExplorer
          nodes={[{ ...mixedFiveNodeFleet[0], gpuCount: 2, gpuVramTotalBytes: Number.NaN }]}
          initialTab="overview"
        />
      );
    });
    expect(container.querySelector('[data-testid="logical-gpu-card"]')?.textContent).toContain('2 장 (독립)');
    expect(container.querySelector('[data-testid="logical-gpu-vram"]')?.textContent).toBe('미확인');
  });

  it('clamps allocatable capacity of observation-only and lost nodes to 0 while preserving exact physical totals', async () => {
    await act(async () => {
      root.render(<ResourceExplorer nodes={mixedFiveNodeFleet} initialTab="overview" />);
    });

    const vcpuCard = container.querySelector('[data-testid="logical-vcpu-card"]');
    expect(vcpuCard?.textContent).toContain('76 Cores');
    expect(vcpuCard?.textContent).toContain('스케줄 가용: 38 Cores');
    expect(container.querySelector('[data-testid="logical-vcpu-used"]')?.textContent).toBe('26 Cores');

    const ramCard = container.querySelector('[data-testid="logical-ram-card"]');
    expect(ramCard?.textContent).toContain('320 GB');
    expect(ramCard?.textContent).toContain('스케줄 가용: 160 GB');
    expect(container.querySelector('[data-testid="logical-ram-used"]')?.textContent).toBe('128 GB');

    const gpuCard = container.querySelector('[data-testid="logical-gpu-card"]');
    expect(gpuCard?.textContent).toContain('3 장 (독립)');
    expect(gpuCard?.textContent).toContain('총 VRAM: 120 GB');

    const storageCard = container.querySelector('[data-testid="logical-storage-card"]');
    expect(storageCard?.textContent).toContain('10 TB');

    expect(container.querySelector('[data-testid="node-cpu-nod_vf02_obs_only"]')?.textContent).toBe('CPU: 16C (0 가용)');
    expect(container.querySelector('[data-testid="node-cpu-nod_vf02_lost_node"]')?.textContent).toBe('CPU: 12C (0 가용)');
    expect(container.querySelector('[data-testid="node-cpu-nod_vf02_win_gpu"]')?.textContent).toBe('CPU: 16C (12 가용)');
  });

  it('renders documented Pool per-node breakdown and Kernel NodeResourceUsage observation with measured vs unmeasured distinction', async () => {
    await act(async () => {
      root.render(
        <ResourceExplorer
          nodes={mixedFiveNodeFleet}
          projectId="prj_01JVF02F000000000000000001"
          initialTab="pools"
        />
      );
    });

    await act(async () => {
      const input = container.querySelector<HTMLInputElement>('[data-testid="pool-id-input"]')!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'pool-default');
      input.dispatchEvent(new Event('input', { bubbles: true }));
      await new Promise((done) => setTimeout(done, 450));
    });

    expect(container.querySelector('[data-testid="pool-unmeasured-nodes-notice"]')?.textContent).toContain('nod_01JVF02N000000000000000002');
    const breakdownTable = container.querySelector('[data-testid="pool-node-breakdown-table"]');
    expect(breakdownTable?.textContent).toContain('worker-contract-01');
    expect(breakdownTable?.textContent).toContain('미측정 (measured: false)');

    // Switch to Nodes tab and verify kernel resource-usage observation
    const nodesTab = container.querySelector<HTMLButtonElement>('#tab-nodes');
    await act(async () => {
      nodesTab!.click();
    });

    const usageSection = container.querySelector('[data-testid="node-resource-usage-section"]');
    expect(usageSection).not.toBeNull();
    expect(usageSection?.textContent).toContain('execution-kernel');
    expect(container.querySelector('[data-testid="node-resource-row-cpu"]')?.textContent).toContain('실측 (measured)');
    expect(container.querySelector('[data-testid="node-resource-row-gpu"]')?.textContent).toContain('미측정 (unmeasured)');
  });

  it('forwards nodesState, nodesError, and onRefreshNodes retry into DesktopShell My Computer window, including error after prior success', async () => {
    const retrySpy = vi.fn().mockResolvedValue(undefined);
    const commonProps = {
      projectId: 'prj_01JVF02F000000000000000001',
      tenantId: 'ten_vf02_lab',
      runs: [],
      approvals: [],
      workspaces: [],
      currentReviewerId: 'usr_reviewer',
      onRefreshNodes: retrySpy,
      onApprove: vi.fn().mockResolvedValue(undefined),
      onReject: vi.fn().mockResolvedValue(undefined),
      onChangeUser: vi.fn(),
      onSwitchToPortalView: vi.fn(),
      currentTheme: 'dark' as const,
      onToggleTheme: vi.fn(),
      trust: null,
    };

    // 1) Start with initial success showing loaded nodes inside My Computer
    await act(async () => {
      root.render(
        <DesktopShell
          {...commonProps}
          nodes={mixedFiveNodeFleet}
          nodesState="success"
          nodesError={null}
        />
      );
    });
    expect(container.querySelector('[data-testid="node-card-nod_vf02_win_gpu"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="nodes-fetch-error-banner"]')).toBeNull();

    // 2) Transition to server error following prior success -> stale cards cleared, error banner + retry shown
    await act(async () => {
      root.render(
        <DesktopShell
          {...commonProps}
          nodes={[]}
          nodesState="error"
          nodesError="HTTP 500 inventory failure"
        />
      );
    });
    const errorBanner = container.querySelector('[data-testid="nodes-fetch-error-banner"]');
    expect(errorBanner).not.toBeNull();
    expect(errorBanner?.getAttribute('role')).toBe('alert');
    expect(errorBanner?.textContent).toContain('HTTP 500 inventory failure');
    expect(container.querySelector('[data-testid="nodes-empty-state"]')).toBeNull();
    expect(container.querySelector('[data-testid="node-card-nod_vf02_win_gpu"]')).toBeNull();

    const retryBtn = container.querySelector<HTMLButtonElement>('[data-testid="nodes-retry-btn"]');
    expect(retryBtn).not.toBeNull();
    await act(async () => {
      retryBtn!.click();
    });
    expect(retrySpy).toHaveBeenCalledTimes(1);
  });

  it('exposes aria-pressed on topology filter buttons and shows honest filter-empty reset state without claiming 0 registered nodes', async () => {
    const cpuOnlyNodes = mixedFiveNodeFleet.filter((n) => (n.gpuCount || 0) === 0 && !n.observationOnly);

    await act(async () => {
      root.render(<ResourceExplorer nodes={cpuOnlyNodes} initialTab="overview" />);
    });

    const filterGroup = container.querySelector('[role="group"][aria-label="물리 노드 토폴로지 필터"]');
    expect(filterGroup).not.toBeNull();

    const allBtn = container.querySelector<HTMLButtonElement>('[data-testid="filter-all-btn"]');
    const gpuBtn = container.querySelector<HTMLButtonElement>('[data-testid="filter-gpu-btn"]');
    expect(allBtn?.getAttribute('aria-pressed')).toBe('true');
    expect(gpuBtn?.getAttribute('aria-pressed')).toBe('false');

    await act(async () => {
      gpuBtn!.click();
    });

    expect(allBtn?.getAttribute('aria-pressed')).toBe('false');
    expect(gpuBtn?.getAttribute('aria-pressed')).toBe('true');

    const emptyNotice = container.querySelector('[data-testid="nodes-empty-state"]');
    expect(emptyNotice).not.toBeNull();
    expect(emptyNotice?.textContent).toContain(`전체 ${cpuOnlyNodes.length}대 중 0대 표시`);
    expect(emptyNotice?.textContent).not.toContain('등록된 물리 노드가 없습니다 (정상 조회 결과: 0대)');

    const resetBtn = container.querySelector<HTMLButtonElement>('[data-testid="reset-topology-filter-btn"]');
    expect(resetBtn).not.toBeNull();

    await act(async () => {
      resetBtn!.click();
    });

    expect(allBtn?.getAttribute('aria-pressed')).toBe('true');
    expect(container.querySelector(`[data-testid="node-card-${cpuOnlyNodes[0].id}"]`)).not.toBeNull();
  });

  it('supports WAI-ARIA roving keyboard navigation across all 5 ResourceExplorer tabs', async () => {
    await act(async () => {
      root.render(<ResourceExplorer nodes={mixedFiveNodeFleet} initialTab="overview" />);
    });

    const overviewTab = container.querySelector<HTMLButtonElement>('#tab-overview');
    expect(overviewTab?.getAttribute('aria-selected')).toBe('true');
    expect(overviewTab?.tabIndex).toBe(0);

    await act(async () => {
      overviewTab!.focus();
      overviewTab!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    });

    const storageTab = container.querySelector<HTMLButtonElement>('#tab-storage');
    expect(storageTab?.getAttribute('aria-selected')).toBe('true');
    expect(container.querySelector('#tabpanel-storage')).not.toBeNull();

    await act(async () => {
      storageTab!.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true }));
    });

    const discoveryTab = container.querySelector<HTMLButtonElement>('#tab-discovery');
    expect(discoveryTab?.getAttribute('aria-selected')).toBe('true');
    expect(container.querySelector('#tabpanel-discovery')).not.toBeNull();

    await act(async () => {
      discoveryTab!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true }));
    });

    expect(overviewTab?.getAttribute('aria-selected')).toBe('true');
    expect(container.querySelector('#tabpanel-overview')).not.toBeNull();
  });
});
