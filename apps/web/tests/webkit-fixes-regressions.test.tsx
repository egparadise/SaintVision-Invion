// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { flushSync } from 'react-dom';
import { createRoot, Root } from 'react-dom/client';
import fs from 'node:fs';
import path from 'node:path';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { Login } from '../src/features/auth/Login';
import { ProjectSelectorControl } from '../src/shared/ui/ProjectSelectorControl';
import { ModelStudioFabricWorkbench } from '../src/features/desktop/ModelStudioFabricWorkbench';
import { ResourceExplorer } from '../src/features/desktop/ResourceExplorer';
import { InvCatalogueUploadPanel } from '../src/features/desktop/InvCatalogueUploadPanel';
import { InvFileExplorer } from '../src/features/desktop/InvFileExplorer';
import type { NodeItem, ProjectItem } from '../src/contracts/types';

vi.mock('../src/shared/api/fabricObservation', () => ({
  fabricObservation: {
    contributions: vi.fn().mockResolvedValue({
      items: [
        {
          contributionId: 'sc_01JVFGM0300000000000000001',
          nodeId: 'nod_01JVFGM0300000000000000001',
          normalizedPath: '/mnt/shared-hospital-archive/radiology/datasets/chest-xray-qa',
          accessMode: 'read_write',
          status: 'active',
        },
      ],
      nextCursor: null,
    }),
    catalogueProjectLocation: vi.fn(),
    projectLocations: vi.fn().mockResolvedValue({ items: [], nextCursor: null }),
    dataLocations: vi.fn().mockResolvedValue({ items: [], nextCursor: null }),
  },
  buildProjectDataLocationPayload: vi.fn(),
  formatStorageProblemMessage: vi.fn((_e, fallback) => fallback),
  extractInvUriVersion: vi.fn(() => null),
}));

describe('WebKit & 390px accessibility / layout / state-sync regressions', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    vi.clearAllMocks();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
  });

  it('scopes clipped select styling to .sv-select-clipped with forced-colors fallback and high-contrast border-strong', () => {
    const css = fs.readFileSync(path.resolve(__dirname, '../src/index.css'), 'utf-8');
    expect(css).not.toMatch(/^\s*select\s*\{/m);
    expect(css).toMatch(/\.sv-select-clipped\s*\{[\s\S]*appearance:\s*none;[\s\S]*border:\s*1px solid var\(--color-border-strong\);[\s\S]*padding-inline-end:\s*26px;/);
    expect(css).toMatch(/@media\s*\(forced-colors:\s*active\)\s*\{[\s\S]*\.sv-select-clipped\s*\{[\s\S]*appearance:\s*auto;[\s\S]*background-image:\s*none;/);
  });

  it('renders exactly one <main> landmark and single <h1> on standalone Login, and zero nested <main> when embedded', () => {
    act(() => {
      root.render(<Login onLoginSuccess={vi.fn()} />);
    });
    const mains = container.querySelectorAll('main, [role="main"]');
    expect(mains).toHaveLength(1);
    expect(mains[0].getAttribute('aria-label')).toBe('SaintVision 로그인');
    expect(container.querySelectorAll('main main')).toHaveLength(0);
    const headings = container.querySelectorAll('h1');
    expect(headings).toHaveLength(1);
    expect(headings[0].textContent).toBe('SaintVision 로그인');
    const loginBtn = container.querySelector('button') as HTMLButtonElement;
    expect(loginBtn).not.toBeNull();
    expect(loginBtn.textContent).toContain('조직 계정으로 로그인');
    loginBtn.focus();
    expect(document.activeElement).toBe(loginBtn);

    act(() => {
      root.render(
        <main aria-label="외부 메인">
          <Login standalone={false} onLoginSuccess={vi.fn()} />
        </main>
      );
    });
    expect(container.querySelectorAll('main, [role="main"]')).toHaveLength(1);
    expect(container.querySelectorAll('main main')).toHaveLength(0);
  });

  it('exposes the full long project name visibly and via title in ProjectSelectorControl', () => {
    const longName = 'North America Manufacturing Quality Assurance and Validation Project';
    const projects: ProjectItem[] = [
      { id: 'prj_01', name: 'Short Fleet', createdAt: '2026-09-22T00:00:00Z' },
      { id: 'prj_02', name: longName, createdAt: '2026-09-22T00:00:00Z' },
    ];
    act(() => {
      root.render(<ProjectSelectorControl projects={projects} projectId="prj_02" onSelectProject={vi.fn()} />);
    });

    const select = container.querySelector('[data-testid="project-selector"]') as HTMLSelectElement;
    expect(select).not.toBeNull();
    expect(select.classList.contains('sv-select-clipped')).toBe(true);
    expect(select.title).toBe(longName);
    const fullNameReadout = container.querySelector('[data-testid="project-selector-selected-name"]') as HTMLElement;
    expect(fullNameReadout).not.toBeNull();
    expect(fullNameReadout.textContent).toBe(longName);
    expect(fullNameReadout.style.overflowWrap).toBe('anywhere');
  });

  it('exposes full selected node labels visibly for touch and keyboard users in ResourceExplorer pools and storage tabs', () => {
    const nodes: NodeItem[] = [
      {
        id: 'nod_01JVF02N000000000000000001',
        hostname: 'Node-01-UltraLongMedicalImagingClusterWorker',
        osType: 'linux',
        status: 'online',
        cpuCores: 16,
        memoryBytes: 64 * 1024 ** 3,
        observationOnly: true,
        schedulable: false,
      } as NodeItem,
    ];
    act(() => {
      root.render(
        <ResourceExplorer
          nodes={nodes}
          initialTab="pools"
          onRefreshNodes={vi.fn()}
        />
      );
    });
    const poolSelect = container.querySelector('[data-testid="pool-member-select"]') as HTMLSelectElement;
    const expectedPool = 'Node-01-UltraLongMedicalImagingClusterWorker (nod_01JVF02N000000000000000001) [관측 전용 - 편입 불가]';
    expect(poolSelect.classList.contains('sv-select-clipped')).toBe(true);
    expect(poolSelect.title).toBe(expectedPool);
    const poolReadout = container.querySelector('[data-testid="pool-member-selected-label"]') as HTMLElement;
    expect(poolReadout).not.toBeNull();
    expect(poolReadout.textContent).toContain(expectedPool);
    expect(poolReadout.style.overflowWrap).toBe('anywhere');

    act(() => {
      root.render(
        <ResourceExplorer
          key="storage-tab-mount"
          nodes={nodes}
          initialTab="storage"
          onRefreshNodes={vi.fn()}
        />
      );
    });
    const storageSelect = container.querySelector('[data-testid="storage-node-select"]') as HTMLSelectElement;
    const expectedStorage = 'Node-01-UltraLongMedicalImagingClusterWorker (nod_01JVF02N000000000000000001)';
    expect(storageSelect.classList.contains('sv-select-clipped')).toBe(true);
    expect(storageSelect.title).toBe(expectedStorage);
    const storageReadout = container.querySelector('[data-testid="storage-node-selected-label"]') as HTMLElement;
    expect(storageReadout).not.toBeNull();
    expect(storageReadout.textContent).toBe(expectedStorage);
    expect(storageReadout.style.overflowWrap).toBe('anywhere');
  });

  it('exposes full selected contribution path in InvCatalogueUploadPanel and repair target node label in InvFileExplorer', async () => {
    await act(async () => {
      root.render(
        <InvCatalogueUploadPanel
          projectId="prj_01JVFGM0300000000000000001"
          onCatalogued={vi.fn().mockResolvedValue({})}
          onRetryCatalogueRefresh={vi.fn().mockResolvedValue({})}
        />
      );
      await Promise.resolve();
      await Promise.resolve();
    });
    const readout = container.querySelector('[data-testid="inv-upload-contribution-selected-label"]') as HTMLElement;
    const expected = 'sc_01JVFGM0300000000000000001 (nod_01JVFGM0300000000000000001 · /mnt/shared-hospital-archive/radiology/datasets/chest-xray-qa)';
    expect(readout).not.toBeNull();
    expect(readout.textContent).toBe(expected);
    const select = container.querySelector('[data-testid="inv-upload-contribution-select"]') as HTMLSelectElement;
    expect(select.classList.contains('sv-select-clipped')).toBe(true);
    expect(select.title).toBe(expected);

    const existingReplicaNode: NodeItem = {
      id: 'nod_01JVFGM03EXIST00000000001',
      hostname: 'Node-01-ExistingReplicaHost',
      osType: 'linux',
      status: 'online',
      cpuCores: 8,
      memoryBytes: 32 * 1024 ** 3,
      observationOnly: false,
      schedulable: true,
    } as NodeItem;
    const longNode: NodeItem = {
      id: 'nod_01JVFGM03REPAIR0000000001',
      hostname: 'Node-03-LongRepairTargetRadiologyStorageHost',
      osType: 'linux',
      status: 'online',
      cpuCores: 8,
      memoryBytes: 32 * 1024 ** 3,
      observationOnly: false,
      schedulable: true,
    } as NodeItem;
    await act(async () => {
      root.render(
        <InvFileExplorer
          projectId="prj_01JVFGM0300000000000000001"
          initialNamespace="datasets"
          clusterNodes={[existingReplicaNode, longNode]}
          initialFiles={[
            {
              uri: 'inv://datasets/degraded-sample.bin',
              name: 'degraded-sample.bin',
              namespace: 'datasets',
              sizeBytes: 16,
              version: 1,
              sha256: 'a'.repeat(64),
              requiredReplicas: 2,
              replicas: [
                {
                  nodeId: existingReplicaNode.id,
                  status: 'healthy',
                  verifiedAt: '2026-09-22T00:00:00Z',
                },
              ],
            } as any,
          ]}
        />
      );
      await Promise.resolve();
    });
    const fileRow = container.querySelector('[data-testid="file-row-inv://datasets/degraded-sample.bin"]') as HTMLElement | null;
    if (fileRow) {
      await act(async () => {
        fileRow.click();
        await Promise.resolve();
      });
    }
    const repairSelect = container.querySelector('[data-testid="repair-target-node-select"]') as HTMLSelectElement;
    const expectedRepair = 'Node-03-LongRepairTargetRadiologyStorageHost (nod_01JVFGM03REPAIR0000000001)';
    expect(repairSelect).not.toBeNull();
    expect(repairSelect.classList.contains('sv-select-clipped')).toBe(true);
    expect(repairSelect.title).toBe(expectedRepair);
    const repairReadout = container.querySelector('[data-testid="repair-target-node-selected-label"]') as HTMLElement;
    expect(repairReadout).not.toBeNull();
    expect(repairReadout.textContent).toContain(expectedRepair);
    expect(repairReadout.style.overflowWrap).toBe('anywhere');
  });

  it('synchronously propagates activeModelId and activeVersion via useLayoutEffect immediately on flushSync commit (fails under passive useEffect)', () => {
    const modelId = 'mdl_01JVFGM0400000000000000001';
    const prevActEnv = (globalThis as any).IS_REACT_ACT_ENVIRONMENT;
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = false;
    try {
      flushSync(() => {
        root.render(
          <ModelStudioFabricWorkbench
            projectId="prj_01JVFGM0400000000000000001"
            activeModelId=""
            activeVersion=""
          />
        );
      });
      const idInput = container.querySelector('[data-testid="manifest-model-id-input"]') as HTMLInputElement;
      const verInput = container.querySelector('[data-testid="manifest-version-input"]') as HTMLInputElement;
      expect(idInput.value).toBe('');
      expect(verInput.value).toBe('');

      // Read synchronously right after flushSync — BEFORE passive useEffect fires.
      // On 855e98e4 (passive useEffect), both inputs remain "" here and this fails.
      flushSync(() => {
        root.render(
          <ModelStudioFabricWorkbench
            projectId="prj_01JVFGM0400000000000000001"
            activeModelId={modelId}
            activeVersion="2.1.0"
          />
        );
      });
      expect(idInput.value).toBe(modelId);
      expect(verInput.value).toBe('2.1.0');

      // Intentional user override must still be preserved across subsequent prop updates
      flushSync(() => {
        const nativeSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
        nativeSetter?.call(idInput, 'mdl_01OVERRIDE00000000000000');
        idInput.dispatchEvent(new Event('input', { bubbles: true }));
      });
      flushSync(() => {
        root.render(
          <ModelStudioFabricWorkbench
            projectId="prj_01JVFGM0400000000000000001"
            activeModelId="mdl_01ANOTHER000000000000000"
            activeVersion="2.1.0"
          />
        );
      });
      expect(idInput.value).toBe('mdl_01OVERRIDE00000000000000');
    } finally {
      (globalThis as any).IS_REACT_ACT_ENVIRONMENT = prevActEnv;
    }
  });
});
