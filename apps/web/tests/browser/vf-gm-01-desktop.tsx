/**
 * VF-GM-01 Mock-Contract Browser Harness.
 *
 * Mounts the real DesktopShell component against deterministic mock contract props
 * (per ROADMAP-VIRTUAL-COMPUTER-001 VF-GM-01 dependency "API mock contract") so real
 * headless Chromium can measure responsive bounding boxes, keyboard focus transitions,
 * WCAG 2.2 AA computed contrast, theme toggling, and localStorage layout persistence.
 *
 * Scope boundary: mock-contract shell verification only; not live physical-node or
 * authenticated operator acceptance.
 */
import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import '../../src/index.css';
import { DesktopShell } from '../../src/features/desktop/DesktopShell';
import type { DesktopNotification } from '../../src/contracts/virtualFabric';
import type { ApprovalItem, NodeItem, RunItem, WorkspaceItem } from '../../src/contracts/types';

const MOCK_NODES: NodeItem[] = [
  {
    id: 'nod_01ARZ3NDEKTSV4RRFFQ69G5FAV',
    hostname: 'Node-01-WinMain',
    os: 'windows',
    cpuCores: 16,
    cpuUsagePercent: 25,
    memoryTotalBytes: 64 * 1024 ** 3,
    memoryUsedBytes: 24 * 1024 ** 3,
    allocatableCores: 12,
    allocatableMemoryBytes: 40 * 1024 ** 3,
    gpuName: 'NVIDIA RTX 4090',
    gpuCount: 1,
    gpuVramTotalBytes: 24 * 1024 ** 3,
    gpuVramUsedBytes: 6 * 1024 ** 3,
    storageTotalBytes: 2000 * 1024 ** 3,
    storageUsedBytes: 600 * 1024 ** 3,
    status: 'online',
    labels: { tier: 'general' },
    observationOnly: false,
    schedulable: true,
    heartbeatAt: '2026-12-01T05:00:00Z',
  },
  {
    id: 'nod_01ARZ3NDEKTSV4RRFFQ69G5FAW',
    hostname: 'Node-04-ObsOnly',
    os: 'linux',
    cpuCores: 8,
    cpuUsagePercent: 12,
    memoryTotalBytes: 32 * 1024 ** 3,
    memoryUsedBytes: 8 * 1024 ** 3,
    allocatableCores: 0,
    allocatableMemoryBytes: 0,
    gpuCount: 0,
    storageTotalBytes: 1000 * 1024 ** 3,
    storageUsedBytes: 250 * 1024 ** 3,
    status: 'online',
    labels: { tier: 'observation' },
    observationOnly: true,
    schedulable: false,
    heartbeatAt: '2026-12-01T05:00:00Z',
  },
];

const MOCK_RUNS: RunItem[] = [];
const MOCK_APPROVALS: ApprovalItem[] = [];
const MOCK_WORKSPACES: WorkspaceItem[] = [
  {
    id: 'wsp_vf_gm_01_mock',
    name: 'vf-gm-01-mock-workspace',
    status: 'ready',
  } as WorkspaceItem,
];

const MOCK_NOTIFICATIONS: DesktopNotification[] = [
  {
    id: 'notif-info-1',
    title: 'Mock Fabric Online',
    message: 'VF-GM-01 mock contract active.',
    level: 'info',
    timestamp: '2026-12-01T05:00:00Z',
    read: false,
  },
  {
    id: 'notif-warn-2',
    title: 'Observation-Only Node',
    message: 'Node-04-ObsOnly excluded from scheduling.',
    level: 'warning',
    timestamp: '2026-12-01T05:01:00Z',
    read: true,
  },
];

const VfGm01DesktopHarness: React.FC = () => {
  const [theme, setTheme] = useState<'light' | 'dark'>('dark');
  const [viewMode, setViewMode] = useState<'desktop' | 'portal'>('desktop');
  const pendingFocusRef = React.useRef<'desktop' | 'portal' | null>(null);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  useEffect(() => {
    const target = pendingFocusRef.current;
    if (!target) return;
    pendingFocusRef.current = null;
    if (target === 'portal' && viewMode === 'portal') {
      document.querySelector<HTMLElement>('[data-testid="vf-gm-01-return-desktop"]')?.focus();
    } else if (target === 'desktop' && viewMode === 'desktop') {
      document.getElementById('desktop-start-menu-trigger')?.focus();
    }
  }, [viewMode]);

  if (viewMode === 'portal') {
    return (
      <div
        data-testid="vf-gm-01-portal-fallback"
        style={{
          minHeight: '100vh',
          backgroundColor: 'var(--color-bg-canvas)',
          color: 'var(--color-text-primary)',
          padding: '24px',
        }}
      >
        <h1>Classic Portal View (Mock Harness)</h1>
        <button
          type="button"
          data-testid="vf-gm-01-return-desktop"
          onClick={() => {
            pendingFocusRef.current = 'desktop';
            setViewMode('desktop');
          }}
        >
          Web Desktop으로 복귀
        </button>
      </div>
    );
  }

  return (
    <DesktopShell
      projectId="prj_vf_gm_01_mock"
      nodes={MOCK_NODES}
      runs={MOCK_RUNS}
      approvals={MOCK_APPROVALS}
      workspaces={MOCK_WORKSPACES}
      currentReviewerId="usr_vf_gm_01_mock"
      onRefreshNodes={async () => {}}
      onApprove={async () => {}}
      onReject={async () => {}}
      onChangeUser={() => {}}
      onSwitchToPortalView={() => {
        pendingFocusRef.current = 'portal';
        setViewMode('portal');
      }}
      currentTheme={theme}
      onToggleTheme={() => setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'))}
      notifications={MOCK_NOTIFICATIONS}
      trust={null}
    />
  );
};

createRoot(document.getElementById('root')!).render(<VfGm01DesktopHarness />);
