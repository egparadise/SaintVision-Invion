// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { DesktopShell, DESKTOP_SHORTCUTS } from '../src/features/desktop/DesktopShell';
import { App } from '../src/app/App';
import { fitDesktopWindowToViewport } from '../src/features/desktop/desktopLayout';
import * as sessionModule from '../src/features/auth/session';
import * as clientModule from '../src/shared/api/client';
import * as projectObsModule from '../src/shared/api/projectObservation';
import * as runApprovalObsModule from '../src/shared/api/runApprovalObservation';
import * as nodeCertObsModule from '../src/shared/api/nodeCertificateObservation';
import * as fabricApi from '../src/features/desktop/fabricControlApi';
import * as storageObsApi from '../src/shared/api/storageObservation';
import type { DesktopNotification, DesktopWindow } from '../src/contracts/virtualFabric';
import type { NodeItem, RunItem, ApprovalItem, WorkspaceItem } from '../src/contracts/types';

const MOCK_NODES: NodeItem[] = [
  {
    id: 'nod_01ARZ3NDEKTSV4RRFFQ69G5FAV',
    hostname: 'Node-01-WinMain',
    os: 'windows',
    cpuCores: 16,
    cpuUsagePercent: 24,
    memoryTotalBytes: 64 * 1024 ** 3,
    memoryUsedBytes: 20 * 1024 ** 3,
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
    id: 'wsp_vf_gm_01',
    name: 'vf-gm-01-workspace',
    status: 'ready',
  } as WorkspaceItem,
];

const MOCK_NOTIFICATIONS: DesktopNotification[] = [
  {
    id: 'notif-1',
    title: 'Fabric Info',
    message: 'Mock API contract bound.',
    level: 'info',
    timestamp: '2026-12-01T05:00:00Z',
    read: false,
  },
  {
    id: 'notif-2',
    title: 'Warning Event',
    message: 'Observation-only node excluded from scheduling.',
    level: 'warning',
    timestamp: '2026-12-01T05:01:00Z',
    read: true,
  },
];

function setViewportSize(width: number, height: number) {
  Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: width });
  Object.defineProperty(window, 'innerHeight', { writable: true, configurable: true, value: height });
  window.dispatchEvent(new Event('resize'));
}

describe('VF-GM-01: Web Desktop Shell Responsive Layout & Accessibility Suite', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    vi.useFakeTimers();
    localStorage.clear();
    setViewportSize(1280, 800);
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    localStorage.clear();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  const baseProps = () => ({
    projectId: 'prj_vf_gm_01',
    nodes: MOCK_NODES,
    runs: MOCK_RUNS,
    approvals: MOCK_APPROVALS,
    workspaces: MOCK_WORKSPACES,
    currentReviewerId: 'usr_vf_gm_01_operator',
    onRefreshNodes: vi.fn().mockResolvedValue(undefined),
    onApprove: vi.fn().mockResolvedValue(undefined),
    onReject: vi.fn().mockResolvedValue(undefined),
    onChangeUser: vi.fn(),
    onSwitchToPortalView: vi.fn(),
    currentTheme: 'dark' as const,
    onToggleTheme: vi.fn(),
    notifications: MOCK_NOTIFICATIONS,
    trust: null,
  });

  it.each([
    { name: 'wide desktop', width: 1920, height: 1080 },
    { name: 'standard desktop', width: 1280, height: 800 },
    { name: 'tablet landscape', width: 1024, height: 768 },
    { name: 'tablet portrait', width: 768, height: 1024 },
    { name: 'mobile narrow', width: 390, height: 844 },
  ])('fitDesktopWindowToViewport keeps window strictly within $name ($widthx$height) canvas', ({ width, height }) => {
    const sampleWindow: DesktopWindow = {
      id: 'win_settings',
      appId: 'settings',
      title: '보안 및 감사 콘솔',
      icon: '⚙️',
      isOpen: true,
      isMinimized: false,
      isMaximized: false,
      zIndex: 10,
      position: { x: 180, y: 120 },
      size: { width: 860, height: 540 },
    };

    const fitted = fitDesktopWindowToViewport(sampleWindow, width, height);
    expect(fitted.position.x).toBeGreaterThanOrEqual(16);
    expect(fitted.position.y).toBeGreaterThanOrEqual(40);
    expect(fitted.size.width).toBeLessThanOrEqual(width - 32);
    expect(fitted.position.x + fitted.size.width).toBeLessThanOrEqual(width - 16);
    expect(fitted.size.height).toBeLessThanOrEqual(height - 152);
  });

  it('DesktopShell adapts open window geometry live on viewport resize and preserves responsive containment styles', async () => {
    const props = baseProps();
    await act(async () => {
      root.render(<DesktopShell {...props} />);
    });

    const header = container.querySelector('header') as HTMLElement;
    const dock = container.querySelector('[data-testid="desktop-taskbar"]') as HTMLElement;
    const shortcutsGrid = container.querySelector('[data-testid="desktop-shortcuts-grid"]') as HTMLElement;
    const dialog = container.querySelector('[role="dialog"][aria-labelledby="window-title-win_my_computer"]') as HTMLElement;

    expect(header).not.toBeNull();
    expect(header.style.overflowX).toBe('auto');
    expect(dock).not.toBeNull();
    expect(dock.style.maxWidth).toBe('calc(100vw - 16px)');
    expect(dock.style.overflowX).toBe('auto');
    expect(shortcutsGrid).not.toBeNull();
    expect(shortcutsGrid.style.gridTemplateColumns).toBe('repeat(auto-fill, 84px)');
    expect(shortcutsGrid.style.width).toBe('100%');
    expect(shortcutsGrid.style.zIndex).toBe('');
    expect(dialog).not.toBeNull();
    expect(dialog.style.width).toBe('920px');

    // Focusing a desktop shortcut elevates ONLY that shortcut above open windows (WCAG 2.4.11)
    const securityShortcut = Array.from(shortcutsGrid.querySelectorAll<HTMLElement>('[role="button"]')).find(
      (el) => el.textContent?.includes('보안 설정')
    )!;
    expect(securityShortcut).toBeDefined();
    expect(Number(securityShortcut.style.zIndex)).toBe(1);
    await act(async () => {
      securityShortcut.focus();
    });
    expect(Number(securityShortcut.style.zIndex)).toBeGreaterThan(Number(dialog.style.zIndex));
    await act(async () => {
      securityShortcut.blur();
    });
    expect(Number(securityShortcut.style.zIndex)).toBe(1);

    // Resize down to mobile narrow viewport (390x844)
    await act(async () => {
      setViewportSize(390, 844);
      vi.advanceTimersByTime(50);
    });

    const dialogNarrow = container.querySelector('[role="dialog"][aria-labelledby="window-title-win_my_computer"]') as HTMLElement;
    expect(dialogNarrow.style.width).toBe('358px');
    expect(dialogNarrow.style.left).toBe('16px');
  });

  it('exposes complete landmarks, theme toggle ARIA state, portal switcher, and all 8 desktop shortcuts', async () => {
    const props = baseProps();
    await act(async () => {
      root.render(<DesktopShell {...props} />);
    });

    const appRoot = container.querySelector('[role="application"]');
    expect(appRoot?.getAttribute('aria-label')).toBe('SaintVision Web Desktop Virtual Computer');
    expect(container.querySelector('header')).not.toBeNull();
    expect(container.querySelector('main')).not.toBeNull();
    expect(container.querySelector('footer')).not.toBeNull();
    expect(container.querySelector('[role="toolbar"][aria-label="Desktop Application Dock"]')).not.toBeNull();

    // Theme toggle has explicit accessible name & pressed state
    const themeBtn = container.querySelector('button[aria-label="테마 전환"]') as HTMLButtonElement;
    expect(themeBtn).not.toBeNull();
    expect(themeBtn.getAttribute('aria-pressed')).toBe('true');
    await act(async () => {
      themeBtn.click();
    });
    expect(props.onToggleTheme).toHaveBeenCalledTimes(1);

    // Classic portal mode switcher works
    const modeSwitcher = container.querySelector('[data-testid="desktop-mode-switcher"]') as HTMLButtonElement;
    expect(modeSwitcher).not.toBeNull();
    await act(async () => {
      modeSwitcher.click();
    });
    expect(props.onSwitchToPortalView).toHaveBeenCalledTimes(1);

    // All 8 desktop shortcuts exist with role="button" and tabIndex=0
    const shortcuts = container.querySelectorAll('main [role="button"][tabindex="0"]');
    expect(shortcuts.length).toBe(DESKTOP_SHORTCUTS.length);
    expect(shortcuts.length).toBe(8);
  });

  it('activates desktop shortcuts via both Enter and Space keys and transfers focus to the opened window title', async () => {
    const props = baseProps();
    await act(async () => {
      root.render(<DesktopShell {...props} />);
    });

    const shortcuts = Array.from(container.querySelectorAll<HTMLElement>('main [role="button"][tabindex="0"]'));
    const fileShortcut = shortcuts.find((el) => el.textContent?.includes('inv:// 파일'));
    const approvalsShortcut = shortcuts.find((el) => el.textContent?.includes('승인 센터'));
    expect(fileShortcut).toBeDefined();
    expect(approvalsShortcut).toBeDefined();

    // Activate via Enter
    await act(async () => {
      fileShortcut!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      vi.advanceTimersByTime(50);
    });
    const fileTitle = container.querySelector('#window-title-win_file_explorer');
    expect(fileTitle).not.toBeNull();
    expect(document.activeElement).toBe(fileTitle);

    // Activate via Space (must preventDefault and open window)
    let spaceEvent!: KeyboardEvent;
    await act(async () => {
      spaceEvent = new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true });
      approvalsShortcut!.dispatchEvent(spaceEvent);
      vi.advanceTimersByTime(50);
    });
    expect(spaceEvent.defaultPrevented).toBe(true);
    const approvalsTitle = container.querySelector('#window-title-win_approvals');
    expect(approvalsTitle).not.toBeNull();
    expect(document.activeElement).toBe(approvalsTitle);
  });

  it('supports Alt+Tab multi-window cycling, traffic-light minimize/maximize/close, and dock restoration', async () => {
    const props = baseProps();
    await act(async () => {
      root.render(<DesktopShell {...props} />);
    });

    // Open second window via dock button
    const approvalsDockBtn = container.querySelector('button[aria-label="실행 또는 활성화: 승인 센터"]') as HTMLButtonElement;
    expect(approvalsDockBtn).not.toBeNull();
    await act(async () => {
      approvalsDockBtn.click();
      vi.advanceTimersByTime(50);
    });

    expect(container.querySelector('[data-testid="desktop-dock-running-approvals"]')).not.toBeNull();
    expect(container.querySelector('[aria-labelledby="window-title-win_approvals"]')).not.toBeNull();

    // Maximize approvals window
    const maxBtn = container.querySelector('button[aria-label="최대화: 거버넌스 승인 센터 (S04)"]') as HTMLButtonElement;
    expect(maxBtn).not.toBeNull();
    await act(async () => {
      maxBtn.click();
    });
    const restoreBtn = container.querySelector('button[aria-label="원래 크기로 복원: 거버넌스 승인 센터 (S04)"]') as HTMLButtonElement;
    expect(restoreBtn).not.toBeNull();
    const maximizedDialog = container.querySelector('[aria-labelledby="window-title-win_approvals"]') as HTMLElement;
    expect(maximizedDialog.style.width).toBe('100%');

    // Alt+Tab cycles active window between my-computer and approvals
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', altKey: true, bubbles: true, cancelable: true }));
    });
    const headerTextAfterAltTab = container.querySelector('header')?.textContent ?? '';
    expect(headerTextAfterAltTab).toContain('내 컴퓨터 (Resource Explorer)');

    // Minimize active my-computer window
    const minBtn = container.querySelector('button[aria-label="창 최소화: 내 컴퓨터 (Resource Explorer)"]') as HTMLButtonElement;
    expect(minBtn).not.toBeNull();
    await act(async () => {
      minBtn.click();
    });
    expect(container.querySelector('[aria-labelledby="window-title-win_my_computer"]')).toBeNull();
    expect(container.querySelector('[data-testid="desktop-dock-running-my-computer"]')).not.toBeNull();

    // Restore via dock click
    const myCompDockBtn = container.querySelector('button[aria-label="실행 또는 활성화: 내 컴퓨터"]') as HTMLButtonElement;
    await act(async () => {
      myCompDockBtn.click();
    });
    expect(container.querySelector('[aria-labelledby="window-title-win_my_computer"]')).not.toBeNull();

    // Close approvals window
    const closeApprovalsBtn = container.querySelector('button[aria-label="창 닫기: 거버넌스 승인 센터 (S04)"]') as HTMLButtonElement;
    await act(async () => {
      closeApprovalsBtn.click();
    });
    expect(container.querySelector('[aria-labelledby="window-title-win_approvals"]')).toBeNull();
    expect(container.querySelector('[data-testid="desktop-dock-running-approvals"]')).toBeNull();
  });

  it('renders cleanly in light theme, handles empty mock node state, and displays unread notification indicator', async () => {
    const props = { ...baseProps(), currentTheme: 'light' as const, nodes: [] };
    await act(async () => {
      root.render(<DesktopShell {...props} />);
    });

    const themeBtn = container.querySelector('button[aria-label="테마 전환"]') as HTMLButtonElement;
    expect(themeBtn.getAttribute('aria-pressed')).toBe('false');
    expect(container.querySelector('[data-testid="desktop-unread-notif-dot"]')).not.toBeNull();

    const notifBtn = container.querySelector('button[aria-label="알림 센터"]') as HTMLButtonElement;
    await act(async () => {
      notifBtn.click();
      vi.advanceTimersByTime(50);
    });
    const notifDrawer = container.querySelector('#desktop-notification-drawer') as HTMLElement;
    expect(notifDrawer.style.maxWidth).toBe('calc(100vw - 32px)');
    expect(container.querySelectorAll('[data-testid="desktop-notification-item"]').length).toBe(2);
  });

  it('Product entry point (App): moves focus predictably on Classic Portal <-> Web Desktop switches in both directions (never drops to BODY)', async () => {
    vi.useRealTimers();
    (window as any).__SAINTVISION_CONFIG__ = {
      issuer: 'https://idp.sv.lan/realms/saintvision',
      clientId: 'sv-portal',
    };
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({}) }));
    vi.spyOn(sessionModule, 'hasLoginCallback').mockReturnValue(true);
    vi.spyOn(sessionModule, 'completeLogin').mockResolvedValue({
      token: 'jwt-vf-gm-01-test-token',
      user: { id: 'usr_vf_gm_01', name: 'Portal Operator', role: 'operator', tenantId: 'ten_vf_gm_01' },
      expiresAt: Math.floor(Date.now() / 1000) + 1800,
    });
    vi.spyOn(clientModule, 'apiClient').mockImplementation(async (path: string) => {
      if (path === '/v1/projects') {
        return [{ id: 'prj_vf_gm_01', name: 'VF-GM-01 Project', tenantId: 'ten_vf_gm_01', createdAt: '2026-12-01T00:00:00Z' }];
      }
      if (path.includes('/nodes')) {
        return { items: [], total: 0 };
      }
      return {};
    });
    vi.spyOn(projectObsModule, 'fetchProjects').mockResolvedValue([
      { id: 'prj_vf_gm_01', name: 'VF-GM-01 Project', tenantId: 'ten_vf_gm_01', createdAt: '2026-12-01T00:00:00Z' },
    ]);
    vi.spyOn(projectObsModule, 'fetchProjectWorkspaces').mockResolvedValue([]);
    vi.spyOn(runApprovalObsModule, 'fetchObservedRuns').mockResolvedValue([]);
    vi.spyOn(runApprovalObsModule, 'fetchObservedApprovals').mockResolvedValue([]);
    vi.spyOn(nodeCertObsModule, 'fetchProjectNodeCertificates').mockResolvedValue({
      projectId: 'prj_vf_gm_01',
      observedAt: '2026-12-01T05:00:00Z',
      items: [],
      trust: {
        earliestCertificateNotAfter: null,
        renewalWindowStartsAt: null,
        secondsUntilEarliestExpiry: null,
        state: 'unknown',
      },
    });
    vi.spyOn(fabricApi, 'getDiscoveryCandidates').mockResolvedValue([]);
    vi.spyOn(fabricApi, 'getStorageContributions').mockResolvedValue([]);
    vi.spyOn(fabricApi, 'getNodeResourceUsage').mockResolvedValue(null);
    vi.spyOn(storageObsApi, 'fetchStorageObservation').mockResolvedValue({
      source: 'storage-kernel',
      observedAt: '2026-12-01T05:00:00Z',
      clusterId: 'cluster-vf-gm-01',
      observation: {
        currentHealth: 'unknown',
        operationalAcceptanceAssessed: false,
        replicaCount: 0,
        underReplicatedCount: 0,
        unrecoverableCount: 0,
        integrityVerified: true,
      },
    });

    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 80));
    });

    // Select project if not auto-selected
    const selector = container.querySelector('[data-testid="project-selector"]') as HTMLSelectElement | null;
    if (selector && !selector.value) {
      await act(async () => {
        selector.value = 'prj_vf_gm_01';
        selector.dispatchEvent(new Event('change', { bubbles: true }));
        await new Promise((r) => setTimeout(r, 50));
      });
    }

    // 1. Classic Portal -> Web Desktop: focus moves to #desktop-start-menu-trigger (not BODY)
    const toDesktopBtn = container.querySelector('button[aria-label="Web Desktop으로 전환"]') as HTMLButtonElement;
    expect(toDesktopBtn).not.toBeNull();
    toDesktopBtn.focus();
    await act(async () => {
      toDesktopBtn.click();
    });
    const startTrigger = container.querySelector('#desktop-start-menu-trigger') as HTMLButtonElement;
    expect(startTrigger).not.toBeNull();
    expect(document.activeElement).toBe(startTrigger);
    expect(document.activeElement?.tagName).not.toBe('BODY');

    // 2. Web Desktop -> Classic Portal via top-bar switcher: focus moves to Web Desktop button (not BODY)
    const toPortalBtn = container.querySelector('[data-testid="desktop-mode-switcher"]') as HTMLButtonElement;
    expect(toPortalBtn).not.toBeNull();
    toPortalBtn.focus();
    await act(async () => {
      toPortalBtn.click();
    });
    const returnedDesktopBtn = container.querySelector('button[aria-label="Web Desktop으로 전환"]') as HTMLButtonElement;
    expect(returnedDesktopBtn).not.toBeNull();
    expect(document.activeElement).toBe(returnedDesktopBtn);
    expect(document.activeElement?.tagName).not.toBe('BODY');

    // 3. Re-enter Web Desktop and exit via Start Menu portal button: focus again returns to Web Desktop button
    await act(async () => {
      returnedDesktopBtn.click();
    });
    const startTriggerAgain = container.querySelector('#desktop-start-menu-trigger') as HTMLButtonElement;
    expect(document.activeElement).toBe(startTriggerAgain);
    await act(async () => {
      startTriggerAgain.click();
    });
    const startExitBtn = Array.from(container.querySelectorAll<HTMLButtonElement>('#desktop-start-menu-dropdown button')).find(
      (b) => b.textContent?.includes('클래식 브라우저 포털 뷰로 나가기')
    );
    expect(startExitBtn).toBeDefined();
    await act(async () => {
      startExitBtn!.click();
    });
    const returnedDesktopBtn2 = container.querySelector('button[aria-label="Web Desktop으로 전환"]') as HTMLButtonElement;
    expect(document.activeElement).toBe(returnedDesktopBtn2);
    expect(document.activeElement?.tagName).not.toBe('BODY');

    vi.unstubAllGlobals();
  });
});
