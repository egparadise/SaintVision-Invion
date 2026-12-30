// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { Login } from '../src/features/auth/Login';
import { ProjectSelectorControl } from '../src/shared/ui/ProjectSelectorControl';
import { ModelStudioFabricWorkbench } from '../src/features/desktop/ModelStudioFabricWorkbench';
import { ResourceExplorer } from '../src/features/desktop/ResourceExplorer';
import { InvCatalogueUploadPanel } from '../src/features/desktop/InvCatalogueUploadPanel';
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
      { id: 'prj_01', name: 'Short Fleet', code: 'sf', status: 'active' } as ProjectItem,
      { id: 'prj_02', name: longName, code: 'na', status: 'active' } as ProjectItem,
    ];
    act(() => {
      root.render(<ProjectSelectorControl projects={projects} projectId="prj_02" onSelectProject={vi.fn()} />);
    });

    const select = container.querySelector('[data-testid="project-selector"]') as HTMLSelectElement;
    expect(select).not.toBeNull();
    expect(select.title).toBe(longName);
    const fullNameReadout = container.querySelector('[data-testid="project-selector-selected-name"]') as HTMLElement;
    expect(fullNameReadout).not.toBeNull();
    expect(fullNameReadout.textContent).toBe(longName);
    expect(fullNameReadout.style.overflowWrap).toBe('anywhere');
  });

  it('exposes the full selected pool member node label visibly in ResourceExplorer pools tab', () => {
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
    const select = container.querySelector('[data-testid="pool-member-select"]') as HTMLSelectElement;
    const expected = 'Node-01-UltraLongMedicalImagingClusterWorker (nod_01JVF02N000000000000000001) [관측 전용 - 편입 불가]';
    expect(select.title).toBe(expected);
    const readout = container.querySelector('[data-testid="pool-member-selected-label"]') as HTMLElement;
    expect(readout).not.toBeNull();
    expect(readout.textContent).toContain(expected);
    expect(readout.style.overflowWrap).toBe('anywhere');
  });

  it('exposes the full selected contribution path visibly in InvCatalogueUploadPanel', async () => {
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
    expect(select.title).toBe(expected);
  });

  it('synchronously propagates activeModelId and activeVersion into ModelStudioFabricWorkbench before paint while respecting manual overrides', () => {
    const modelId = 'mdl_01JVFGM0400000000000000001';
    act(() => {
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

    act(() => {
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
    act(() => {
      const nativeSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
      nativeSetter?.call(idInput, 'mdl_01OVERRIDE00000000000000');
      idInput.dispatchEvent(new Event('input', { bubbles: true }));
    });
    act(() => {
      root.render(
        <ModelStudioFabricWorkbench
          projectId="prj_01JVFGM0400000000000000001"
          activeModelId="mdl_01ANOTHER000000000000000"
          activeVersion="2.1.0"
        />
      );
    });
    expect(idInput.value).toBe('mdl_01OVERRIDE00000000000000');
  });
});
