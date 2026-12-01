// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { ResourceExplorer } from '../src/features/desktop/ResourceExplorer';
import * as fabricApi from '../src/features/desktop/fabricControlApi';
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
      totalOffered: { cpuMillicores: 38000, ramBytes: 160 * GiB, gpuDevices: 3 },
      largestSingleNode: { cpuMillicores: 20000, ramBytes: 96 * GiB, gpuDevices: 2 },
      spareNow: { cpuMillicores: 26000, ramBytes: 104 * GiB, gpuDevices: 2 },
    });
    vi.spyOn(fabricApi, 'getNodeDetail').mockResolvedValue({
      node: {
        nodeId: 'nod_vf02_win_gpu',
        hostname: 'Node-01-WinGPU',
        osType: 'windows',
        status: 'online',
        heartbeatSequence: 42,
        lastHeartbeatAt: '2026-12-01T08:00:00Z',
        enrolledAt: '2026-12-01T00:00:00Z',
      },
      capabilities: [
        { capabilityId: 'cap_cpu_1', kind: 'cpu', vendor: 'AMD', model: 'EPYC', totalQuantity: 16, unit: 'cores', divisible: true },
        { capabilityId: 'cap_gpu_1', kind: 'gpu', vendor: 'NVIDIA', model: 'RTX 4090', totalQuantity: 1, unit: 'devices', divisible: false },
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

  it('clamps allocatable capacity of observation-only and lost nodes to 0 while preserving exact physical totals', async () => {
    await act(async () => {
      root.render(<ResourceExplorer nodes={mixedFiveNodeFleet} initialTab="overview" />);
    });

    // Total physical cores: 16 + 24 + 8 + 16 + 12 = 76 Cores
    // Schedulable allocatable cores: ONLY Node-01 (12) + Node-02 (20) + Node-03 (6) = 38 Cores
    // Node-04 (observationOnly) and Node-05 (lost) MUST NOT inflate allocatable cores.
    const vcpuCard = container.querySelector('[data-testid="logical-vcpu-card"]');
    expect(vcpuCard?.textContent).toContain('76 Cores');
    expect(vcpuCard?.textContent).toContain('스케줄 가용: 38 Cores');
    // Used cores exclude telemetryUnavailable Node-05: 4 + 12 + 2 + 8 = 26 Cores
    expect(container.querySelector('[data-testid="logical-vcpu-used"]')?.textContent).toBe('26 Cores');

    // Total RAM: 64 + 128 + 32 + 64 + 32 = 320 GB
    // Schedulable allocatable RAM: 40 + 96 + 24 = 160 GB
    // Used RAM excludes telemetryUnavailable Node-05: 24 + 64 + 8 + 32 = 128 GB
    const ramCard = container.querySelector('[data-testid="logical-ram-card"]');
    expect(ramCard?.textContent).toContain('320 GB');
    expect(ramCard?.textContent).toContain('스케줄 가용: 160 GB');
    expect(container.querySelector('[data-testid="logical-ram-used"]')?.textContent).toBe('128 GB');

    // Independent GPUs: 1 + 2 = 3 장 (독립), VRAM = 24 + 96 = 120 GB
    const gpuCard = container.querySelector('[data-testid="logical-gpu-card"]');
    expect(gpuCard?.textContent).toContain('3 장 (독립)');
    expect(gpuCard?.textContent).toContain('총 VRAM: 120 GB');

    // Storage: (2048 + 4096 + 1024 + 2048 + 1024) GiB = 10 TB
    const storageCard = container.querySelector('[data-testid="logical-storage-card"]');
    expect(storageCard?.textContent).toContain('10 TB');

    // Per-node card allocatable display must show 0 가용 for observation-only and lost nodes
    expect(container.querySelector('[data-testid="node-cpu-nod_vf02_obs_only"]')?.textContent).toBe('CPU: 16C (0 가용)');
    expect(container.querySelector('[data-testid="node-cpu-nod_vf02_lost_node"]')?.textContent).toBe('CPU: 12C (0 가용)');
    expect(container.querySelector('[data-testid="node-cpu-nod_vf02_win_gpu"]')?.textContent).toBe('CPU: 16C (12 가용)');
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
