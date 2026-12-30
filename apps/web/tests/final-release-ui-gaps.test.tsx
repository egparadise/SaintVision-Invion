// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { Header } from '../src/shared/ui/Header';
import { App } from '../src/app/App';
import { ProjectCreateModal } from '../src/features/projects/ProjectCreateModal';
import { WorkspaceCreateModal } from '../src/features/workspaces/WorkspaceCreateModal';
import { WorkspaceList } from '../src/features/workspaces/WorkspaceList';
import { ModelLineageView } from '../src/features/mlops/ModelLineageView';
import { IntranetDeploymentView } from '../src/features/deployment/IntranetDeploymentView';
import {
  extractRequestedTabFromLocation,
  resolveSafePortalTab,
} from '../src/shared/config/simulationMode';
import {
  createProject,
  formatProjectWorkspaceProblem,
  setWorkspaceReady,
} from '../src/shared/api/projectObservation';
import * as sessionModule from '../src/features/auth/session';
import * as projectObsModule from '../src/shared/api/projectObservation';
import * as runApprovalObsModule from '../src/shared/api/runApprovalObservation';
import { ApiError, clearAuthToken } from '../src/shared/api/client';
import type { ProblemDetails, WorkspaceItem } from '../src/contracts/types';

function setInputValue(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string): void {
  const proto =
    el instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : el instanceof HTMLSelectElement
      ? HTMLSelectElement.prototype
      : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
  if (setter) {
    setter.call(el, value);
  } else {
    el.value = value;
  }
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
}

function makeProblem(code: string, status: number, detail: string): ProblemDetails {
  return {
    type: 'about:blank',
    title: 'Request rejected',
    status,
    code,
    category: code.split('-')[0],
    detail,
    retryable: status >= 500,
    traceId: '0123456789abcdef0123456789abcdef',
    causeRef: null,
    evidenceId: null,
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': status >= 400 ? 'application/problem+json' : 'application/json',
    },
  });
}

describe('Final Release UI Gaps (Deliverables 1, 2, 3)', () => {
  let container: HTMLDivElement;
  let root: Root;
  let originalFetch: typeof globalThis.fetch;

  beforeEach(() => {
    (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    originalFetch = globalThis.fetch;
    window.history.replaceState({}, '', '/');
    clearAuthToken();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    clearAuthToken();
    act(() => {
      root?.unmount();
    });
    container?.remove();
    vi.restoreAllMocks();
  });

  // =========================================================================
  // Deliverable 1: Hide simulation screens & remove mock stats in PROD
  // =========================================================================
  describe('Deliverable 1: Production simulation hiding & mock stats removal', () => {
    it('Header hides recovery/agent/release in PROD and labels them with 모의 in DEV', () => {
      act(() => {
        root.render(
          <Header
            activeTab="dashboard"
            onTabChange={() => {}}
            allowDevSimulation={false}
          />
        );
      });

      expect(container.querySelector('[data-testid="header-tab-dashboard"]')).not.toBeNull();
      expect(container.querySelector('[data-testid="header-tab-recovery"]')).toBeNull();
      expect(container.querySelector('[data-testid="header-tab-agent"]')).toBeNull();
      expect(container.querySelector('[data-testid="header-tab-release"]')).toBeNull();

      act(() => {
        root.render(
          <Header
            activeTab="dashboard"
            onTabChange={() => {}}
            allowDevSimulation={true}
          />
        );
      });

      const recoveryBtn = container.querySelector('[data-testid="header-tab-recovery"]');
      const agentBtn = container.querySelector('[data-testid="header-tab-agent"]');
      const releaseBtn = container.querySelector('[data-testid="header-tab-release"]');
      expect(recoveryBtn?.textContent).toContain('모의');
      expect(agentBtn?.textContent).toContain('모의');
      expect(releaseBtn?.textContent).toContain('모의');
    });

    it('simulationMode helpers block /agent, /recovery, /release, query, and hash in PROD while keeping /studio untouched', () => {
      expect(extractRequestedTabFromLocation({ pathname: '/studio', search: '', hash: '' })).toBeNull();
      expect(extractRequestedTabFromLocation({ pathname: '/agent', search: '', hash: '' })).toBe('agent');
      expect(extractRequestedTabFromLocation({ pathname: '/studio/recovery', search: '', hash: '' })).toBe('recovery');
      expect(extractRequestedTabFromLocation({ pathname: '/', search: '?tab=release', hash: '' })).toBe('release');
      expect(extractRequestedTabFromLocation({ pathname: '/', search: '', hash: '#agent' })).toBe('agent');

      expect(resolveSafePortalTab('agent', false)).toEqual({ tab: 'dashboard', blockedSimulationTab: 'agent' });
      expect(resolveSafePortalTab('recovery', false)).toEqual({ tab: 'dashboard', blockedSimulationTab: 'recovery' });
      expect(resolveSafePortalTab('release', false)).toEqual({ tab: 'dashboard', blockedSimulationTab: 'release' });
      expect(resolveSafePortalTab('agent', true)).toEqual({ tab: 'agent', blockedSimulationTab: null });
      expect(resolveSafePortalTab('mlops', false)).toEqual({ tab: 'mlops', blockedSimulationTab: null });
    });

    it('App in PROD mode blocks direct /agent URL without mounting NaturalLanguageRunView and hides node state simulation controls', async () => {
      window.history.replaceState({}, '', '/agent');
      const hasCb = vi.spyOn(sessionModule, 'hasLoginCallback').mockReturnValue(true);
      vi.spyOn(sessionModule, 'completeLogin').mockResolvedValue({
        token: 'test-token-prod',
        user: { id: 'usr_alice', name: 'Alice', role: 'operator', tenantId: 'ten_01' },
      });
      vi.spyOn(projectObsModule, 'fetchProjects').mockResolvedValue([
        {
          id: 'prj_01',
          name: 'Alpha Project',
          createdAt: '2026-12-30T00:00:00Z',
          kernelLinked: true,
          kernelEnabled: true,
        },
      ]);
      vi.spyOn(projectObsModule, 'fetchProjectWorkspaces').mockResolvedValue([]);
      vi.spyOn(runApprovalObsModule, 'fetchObservedRuns').mockResolvedValue([]);
      vi.spyOn(runApprovalObsModule, 'fetchObservedApprovals').mockResolvedValue([]);
      globalThis.fetch = vi.fn(async () => jsonResponse({ items: [] })) as unknown as typeof globalThis.fetch;

      await act(async () => {
        root.render(<App allowDevSimulation={false} />);
      });
      await act(async () => {
        await new Promise((r) => setTimeout(r, 40));
      });
      hasCb.mockReturnValue(false);

      expect(container.querySelector('[data-testid="simulation-route-blocked-notice"]')).not.toBeNull();
      expect(container.querySelector('[data-testid="header-tab-agent"]')).toBeNull();
      expect(container.querySelector('[data-testid="header-tab-recovery"]')).toBeNull();
      expect(container.querySelector('[data-testid="header-tab-release"]')).toBeNull();
      expect(container.querySelector('[data-testid="header-tab-editor"]')).toBeNull();
      expect(container.textContent).not.toContain('자연어 에이전트 실행 및 골든 평가 제어기');
      expect(container.textContent).not.toContain('Simulate 412 Conflict');

      const nodesTab = container.querySelector<HTMLButtonElement>('[data-testid="header-tab-nodes"]');
      expect(nodesTab).not.toBeNull();
      await act(async () => {
        nodesTab!.click();
        await Promise.resolve();
      });
      expect(container.querySelector('[data-testid="node-state-simulation-controls"]')).toBeNull();
    });

    it('ModelLineageView hides legacy mock gate/deploy block in PROD', () => {
      act(() => {
        root.render(
          <ModelLineageView
            projectId="prj_01"
            allowDevSimulation={false}
          />
        );
      });

      expect(container.textContent).not.toContain('Accuracy ≥ 85.0%');
      expect(container.textContent).not.toContain('배포 게이트');
      expect(container.querySelector('[data-testid="tab-deploy"]')).not.toBeNull();
    });

    it('IntranetDeploymentView hides simulation checklist/fixture table in PROD while keeping server manifests section', () => {
      act(() => {
        root.render(
          <IntranetDeploymentView
            projectId="prj_01"
            allowDevSimulation={false}
          />
        );
      });

      expect(container.querySelector('[data-testid="deployment-server-manifest-section"]')).not.toBeNull();
      expect(container.querySelector('[data-testid="deployment-simulation-manifest-section"]')).toBeNull();
      expect(container.textContent).not.toContain('202개 검증 항목');
    });

    it('WorkspaceList renders real server fields without fabricated 4 Cores / 8 GB limits', () => {
      const workspaces: WorkspaceItem[] = [
        {
          id: 'wsp_real_01',
          projectId: 'prj_01',
          name: 'dicom-prep',
          targetNodeId: null,
          toolName: null,
          status: 'provisioning',
          allowedNext: ['ready', 'deleting'],
          createdAt: '2026-12-30T10:00:00Z',
        },
      ];

      act(() => {
        root.render(
          <WorkspaceList
            workspaces={workspaces}
            nodes={[]}
            onCreateWorkspace={() => {}}
            onSelectWorkspace={() => {}}
          />
        );
      });

      expect(container.textContent).toContain('dicom-prep');
      expect(container.textContent).not.toContain('4 Cores');
      expect(container.textContent).not.toContain('8 GB');
      expect(container.textContent).toContain('ready');
      expect(container.querySelector('[data-testid="wsp-retry-owner-note-wsp_real_01"]')?.textContent).toContain(
        '소유자(owner)'
      );
    });

    it('PROD blocks direct /editor route and hides MonacoWorkspaceEditor simulation buttons', () => {
      expect(resolveSafePortalTab('editor', false)).toEqual({
        tab: 'dashboard',
        blockedSimulationTab: 'editor',
      });
      expect(extractRequestedTabFromLocation({ pathname: '/editor' })).toBe('editor');
      expect(extractRequestedTabFromLocation({ hash: '#editor' })).toBe('editor');
    });
  });

  // =========================================================================
  // Deliverable 2: Project Creation + Workspace Readiness / Admin Ready Retry
  // =========================================================================
  describe('Deliverable 2: Project Create & Workspace Readiness Retry', () => {
    it('ProjectCreateModal validates code, sends POST /v1/projects with stable Idempotency-Key across retry, and invokes onCreated', async () => {
      const observedKeys: string[] = [];
      let attempts = 0;
      const onCreated = vi.fn();

      globalThis.fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        attempts += 1;
        const headers = new Headers(init?.headers);
        observedKeys.push(headers.get('Idempotency-Key') ?? '');
        if (attempts === 1) {
          return jsonResponse(makeProblem('SYS-0003', 503, 'temporary failure'), 503);
        }
        const createdProjectCode = 'lung-ct-2026';
        return jsonResponse(
          {
            projectId: 'prj_01NEW0000000000000000000',
            code: createdProjectCode,
            displayName: 'Lung CT 2026',
            status: 'active',
            memberCount: 1,
            createdAt: '2026-12-30T12:00:00Z',
            kernelLinked: true,
            kernelEnabled: true,
          },
          201
        );
      }) as unknown as typeof globalThis.fetch;

      act(() => {
        root.render(
          <ProjectCreateModal
            isOpen={true}
            onCreated={onCreated}
            onClose={() => {}}
          />
        );
      });

      const codeInput = container.querySelector<HTMLInputElement>('[data-testid="project-code-input"]')!;
      const nameInput = container.querySelector<HTMLInputElement>('[data-testid="project-display-name-input"]')!;
      const form = container.querySelector<HTMLFormElement>('form')!;

      // Invalid code rejected client-side without network call
      await act(async () => {
        setInputValue(codeInput, 'INVALID CODE!');
        setInputValue(nameInput, 'Lung CT 2026');
        form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      });
      expect(attempts).toBe(0);
      expect(container.querySelector('[data-testid="project-create-error"]')).not.toBeNull();

      // Valid payload: first call fails 503, second call succeeds 201 with SAME Idempotency-Key
      await act(async () => {
        setInputValue(codeInput, 'lung-ct-2026');
        setInputValue(nameInput, 'Lung CT 2026');
        form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
      });
      expect(attempts).toBe(1);
      expect(container.querySelector('[data-testid="project-create-error"]')?.textContent).toContain('SYS-0003');

      await act(async () => {
        form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
      });
      expect(attempts).toBe(2);
      expect(observedKeys[0]).toBeTruthy();
      expect(observedKeys[0]).toBe(observedKeys[1]);
      expect(onCreated).toHaveBeenCalledTimes(1);
      expect(onCreated.mock.calls[0][0].projectId).toBe('prj_01NEW0000000000000000000');
    });

    it('WorkspaceCreateModal passes stable Idempotency-Key per (projectId, name) on retries', async () => {
      const received: Array<{ name: string; idempotencyKey: string }> = [];
      let shouldFail = true;
      const onCreate = vi.fn(async (data: { name: string; idempotencyKey: string }) => {
        received.push(data);
        if (shouldFail) {
          shouldFail = false;
          throw new Error('transient');
        }
      });

      act(() => {
        root.render(
          <WorkspaceCreateModal
            isOpen={true}
            projectId="prj_01"
            onCreate={onCreate}
            onClose={() => {}}
          />
        );
      });

      const nameInput = container.querySelector<HTMLInputElement>('[data-testid="workspace-name-input"]')!;
      const form = container.querySelector<HTMLFormElement>('form')!;

      await act(async () => {
        setInputValue(nameInput, 'ct-worker-ws');
        form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
      });
      await act(async () => {
        form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
      });

      expect(received).toHaveLength(2);
      expect(received[0].name).toBe('ct-worker-ws');
      expect(received[0].idempotencyKey).toBe(received[1].idempotencyKey);
    });

    it('WorkspaceList triggers admin ready retry with stable Idempotency-Key and surfaces SYS-0003 error cleanly', async () => {
      const retryCalls: Array<{ workspaceId: string; idempotencyKey: string }> = [];
      let failOnce = true;

      const workspaces: WorkspaceItem[] = [
        {
          id: 'wsp_prov_01',
          projectId: 'prj_01',
          name: 'pending-ws',
          targetNodeId: null,
          status: 'provisioning',
          allowedNext: ['ready', 'deleting'],
          createdAt: '2026-12-30T10:00:00Z',
        },
      ];

      const renderList = (errMap: Record<string, string>) => {
        act(() => {
          root.render(
            <WorkspaceList
              workspaces={workspaces}
              nodes={[]}
              onCreateWorkspace={() => {}}
              onSelectWorkspace={() => {}}
              retryErrorByWorkspace={errMap}
              onRetryReady={async (workspaceId, idempotencyKey) => {
                retryCalls.push({ workspaceId, idempotencyKey });
                if (failOnce) {
                  failOnce = false;
                  throw new ApiError(makeProblem('SYS-0003', 503, 'storage root not configured'));
                }
              }}
            />
          );
        });
      };

      renderList({});
      const retryBtn = container.querySelector<HTMLButtonElement>('[data-testid="wsp-retry-ready-wsp_prov_01"]')!;
      expect(retryBtn).not.toBeNull();

      await act(async () => {
        retryBtn.click();
        await Promise.resolve();
      });
      renderList({
        wsp_prov_01: formatProjectWorkspaceProblem(
          new ApiError(makeProblem('SYS-0003', 503, 'storage root not configured')),
          '실패'
        ),
      });
      const errBanner = container.querySelector('[data-testid="wsp-retry-error-wsp_prov_01"]');
      expect(errBanner?.textContent).toContain('SYS-0003');

      await act(async () => {
        container.querySelector<HTMLButtonElement>('[data-testid="wsp-retry-ready-wsp_prov_01"]')!.click();
        await Promise.resolve();
      });
      renderList({});
      expect(retryCalls).toHaveLength(2);
      expect(retryCalls[0].idempotencyKey).toBe(retryCalls[1].idempotencyKey);
      expect(container.querySelector('[data-testid="wsp-retry-error-wsp_prov_01"]')).toBeNull();
    });

    it('setWorkspaceReady calls PUT /v1/workspaces/{id}/status with { status: "ready" } and Idempotency-Key', async () => {
      let capturedUrl = '';
      let capturedMethod = '';
      let capturedBody = '';
      let capturedKey = '';

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        capturedUrl = String(input);
        capturedMethod = init?.method ?? 'GET';
        capturedBody = String(init?.body ?? '');
        capturedKey = new Headers(init?.headers).get('Idempotency-Key') ?? '';
        return jsonResponse({
          workspaceId: 'wsp_prov_01',
          status: 'ready',
          allowedNext: ['suspended', 'deleting'],
        });
      }) as unknown as typeof globalThis.fetch;

      const res = await setWorkspaceReady('wsp_prov_01', { idempotencyKey: 'idem-ready-1' });
      expect(capturedUrl).toBe('/v1/workspaces/wsp_prov_01/status');
      expect(capturedMethod).toBe('PUT');
      expect(JSON.parse(capturedBody)).toEqual({ status: 'ready' });
      expect(capturedKey).toBe('idem-ready-1');
      expect(res.status).toBe('ready');
      expect(res.allowedNext).toEqual(['suspended', 'deleting']);

      expect(
        formatProjectWorkspaceProblem(
          new ApiError(makeProblem('AUTH-PROJECT-SCOPE', 403, 'no admin')),
          '실패'
        )
      ).toContain('AUTH-PROJECT-SCOPE');
    });

    it('apiClient preserves real business InvError.to_problem codes (AUTH-PROJECT-SCOPE, VAL-SCHEMA with fields) instead of rewriting to NET-0403/NET-0422', async () => {
      const traceId = '0123456789abcdef0123456789abcdef';
      let call = 0;
      globalThis.fetch = vi.fn(async () => {
        call += 1;
        if (call === 1) {
          const authCode = 'AUTH-PROJECT-SCOPE';
          return new Response(
            JSON.stringify({
              type: 'https://saintvision.invenio/problems/auth-project-scope',
              title: authCode,
              status: 403,
              code: authCode,
              category: 'AUTH',
              retryable: false,
              traceId,
              detail: 'only a project owner may change project settings',
              instance: '/v1/workspaces/wsp_prov_01/status',
              causeRef: null,
              evidenceId: null,
              roleCode: 'operator',
            }),
            { status: 403, headers: { 'Content-Type': 'application/problem+json' } }
          );
        }
        const valCode = 'VAL-SCHEMA';
        return new Response(
          JSON.stringify({
            type: 'https://saintvision.invenio/problems/val-schema',
            title: valCode,
            status: 422,
            code: valCode,
            category: 'VAL',
            retryable: false,
            traceId,
            detail: 'request does not match the schema',
            instance: '/v1/projects',
            causeRef: null,
            evidenceId: null,
            fields: ['body.code'],
          }),
          { status: 422, headers: { 'Content-Type': 'application/problem+json' } }
        );
      }) as unknown as typeof globalThis.fetch;

      let authErr: unknown = null;
      try {
        await setWorkspaceReady('wsp_prov_01', { idempotencyKey: 'idem-unauth' });
      } catch (err) {
        authErr = err;
      }
      expect(authErr).toBeInstanceOf(ApiError);
      expect((authErr as ApiError).problem.code).toBe('AUTH-PROJECT-SCOPE');
      const authMessage = formatProjectWorkspaceProblem(authErr, '실패');
      expect(authMessage).toContain('[AUTH-PROJECT-SCOPE] 권한이 없습니다.');
      expect(authMessage).not.toContain('NET-0403');

      let valErr: unknown = null;
      const validProjectCode = 'valid-code';
      try {
        await createProject({ code: validProjectCode, displayName: 'Valid' }, { idempotencyKey: 'idem-val' });
      } catch (err) {
        valErr = err;
      }
      expect(valErr).toBeInstanceOf(ApiError);
      expect((valErr as ApiError).problem.code).toBe('VAL-SCHEMA');
      const valMessage = formatProjectWorkspaceProblem(valErr, '실패');
      expect(valMessage).toContain('[VAL-SCHEMA] 입력 형식이 올바르지 않습니다.');
      expect(valMessage).not.toContain('NET-0422');
    });
  });

  // =========================================================================
  // Fix #3: App -> /v1/projects canApprove wiring into ModelLineageView
  // =========================================================================
  describe('App-level canApprove wiring from /v1/projects into ModelLineageView', () => {
    it('enables model deploy and version registration buttons only when the selected project has canApprove=true', async () => {
      window.history.replaceState({}, '', '/studio');
      const hasCb = vi.spyOn(sessionModule, 'hasLoginCallback').mockReturnValue(true);
      vi.spyOn(sessionModule, 'completeLogin').mockResolvedValue({
        token: 'tok-can-approve',
        user: { id: 'usr_alice', name: 'Alice', role: 'operator', tenantId: 'ten_01' },
      });

      const approverCode = 'proj-approver';
      const viewerCode = 'proj-viewer';
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/v1/projects')) {
          return jsonResponse({
            count: 2,
            projects: [
              {
                projectId: 'prj_approver',
                code: approverCode,
                displayName: 'Approver Project',
                status: 'active',
                memberCount: 2,
                roleCode: 'approver',
                canRequest: true,
                canApprove: true,
                kernelLinked: true,
                kernelEnabled: true,
                createdAt: '2026-12-30T00:00:00Z',
              },
              {
                projectId: 'prj_viewer',
                code: viewerCode,
                displayName: 'Viewer Project',
                status: 'active',
                memberCount: 2,
                roleCode: 'operator',
                canRequest: true,
                canApprove: false,
                kernelLinked: true,
                kernelEnabled: true,
                createdAt: '2026-12-30T00:00:00Z',
              },
            ],
          });
        }
        if (url.includes('/v1/projects/') && url.includes('/workspaces')) {
          return jsonResponse({ projectId: 'prj_approver', workspaces: [], count: 0 });
        }
        if (url.includes('/v1/nodes') || url.includes('/v1/runs') || url.includes('/v1/approvals')) {
          return jsonResponse({ items: [], nextCursor: null });
        }
        return jsonResponse({ status: 'ok' });
      }) as unknown as typeof globalThis.fetch;

      await act(async () => {
        root.render(<App allowDevSimulation={false} />);
      });
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      hasCb.mockReturnValue(false);

      // Navigate to MLOps tab on prj_approver (canApprove: true)
      const mlopsTab = container.querySelector<HTMLButtonElement>('[data-testid="header-tab-mlops"]')!;
      await act(async () => {
        mlopsTab.click();
        await Promise.resolve();
      });

      // Open Deploy tab & fill required fields -> load button MUST be enabled via App's /v1/projects canApprove!
      // And record button MUST stay disabled until a 2-vote approval is loaded from server!
      const deployTab = container.querySelector<HTMLButtonElement>('[data-testid="tab-deploy"]')!;
      await act(async () => {
        deployTab.click();
      });
      const modelIdInput = container.querySelector<HTMLInputElement>('[data-testid="input-model-id"]')!;
      const versionInput = container.querySelector<HTMLInputElement>('[data-testid="input-version"]')!;
      const approvalInput = container.querySelector<HTMLInputElement>('[data-testid="input-deploy-approval-id"]')!;
      await act(async () => {
        setInputValue(modelIdInput, 'mdl_01TEST000000000000000000');
        setInputValue(versionInput, '1.0.0');
        setInputValue(approvalInput, 'apv_01TEST000000000000000000');
      });
      const loadBtnApprover = container.querySelector<HTMLButtonElement>('[data-testid="btn-load-deployment-approval"]')!;
      expect(loadBtnApprover.disabled).toBe(false);
      const deployBtnApprover = container.querySelector<HTMLButtonElement>('[data-testid="btn-record-deployment"]')!;
      expect(deployBtnApprover.disabled).toBe(true);

      // Open W1 Register tab & fill required fields -> register button MUST also be enabled!
      const registerTab = container.querySelector<HTMLButtonElement>('[data-testid="tab-register"]')!;
      await act(async () => {
        registerTab.click();
      });
      const regVer = container.querySelector<HTMLInputElement>('[data-testid="input-register-version"]')!;
      const regSha = container.querySelector<HTMLInputElement>('[data-testid="input-register-sha256"]')!;
      await act(async () => {
        setInputValue(regVer, '1.0.1');
        setInputValue(regSha, 'a'.repeat(64));
      });
      const registerBtnApprover = container.querySelector<HTMLButtonElement>('[data-testid="btn-register-version"]')!;
      expect(registerBtnApprover.disabled).toBe(false);

      // Switch selected project to prj_viewer (canApprove: false) -> both buttons MUST become disabled!
      const projectSelect = container.querySelector<HTMLSelectElement>('select[aria-label="프로젝트"]')!;
      await act(async () => {
        setInputValue(projectSelect, 'prj_viewer');
        await Promise.resolve();
        await Promise.resolve();
      });
      const registerBtnViewer = container.querySelector<HTMLButtonElement>('[data-testid="btn-register-version"]')!;
      expect(registerBtnViewer.disabled).toBe(true);
      await act(async () => {
        container.querySelector<HTMLButtonElement>('[data-testid="tab-deploy"]')!.click();
      });
      const loadBtnViewer = container.querySelector<HTMLButtonElement>('[data-testid="btn-load-deployment-approval"]')!;
      expect(loadBtnViewer.disabled).toBe(true);
      const deployBtnViewer = container.querySelector<HTMLButtonElement>('[data-testid="btn-record-deployment"]')!;
      expect(deployBtnViewer.disabled).toBe(true);
    });
  });

  // =========================================================================
  // 0083 2-Person Model Deployment Approval & Record Workflow
  // =========================================================================
  describe('0083 Model Deployment 2-Person Approval & Record (POST /deployment-approvals -> /votes -> /deployments)', () => {
    it('completes request -> hide self-vote -> load -> 2 votes -> lost-response idempotent record -> Korean expiry/denial', async () => {
      const requests: Array<{ url: string; method: string; body: unknown; key: string | null }> = [];
      const digest = 'a'.repeat(64);
      const approvalDigest = 'b'.repeat(64);
      const approvalId = 'apv_01JDEPLOY000000000000000';
      const serverTime = '2026-12-30T14:00:00+00:00';
      const futureExpiry = '2026-12-30T14:05:00+00:00';
      let voteCount = 0;
      let failRecordOnce = true;
      let activeActor: 'requester' | 'approver1' | 'approver2' = 'requester';
      const votedActors = new Set<string>();

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        const key = new Headers(init?.headers).get('Idempotency-Key');
        requests.push({ url, method, body, key });

        const makeApproval = () => ({
          purpose: 'model-deployment-v1',
          tenantId: '00000000-0000-0000-0000-000000000001',
          projectId: 'prj_01',
          modelId: 'mdl_01JMODEL0000000000000000',
          modelVersionId: 'mdv_01JNEW000000000000000000',
          version: '1.0.0',
          contentSha256: digest,
          environment: 'pilot',
          approvalId,
          recoveryEpoch: '00000000-0000-0000-0000-000000000099',
          expiresAt: futureExpiry,
          approvalDigest,
          voteCount,
          isRequester: activeActor === 'requester',
          hasVoted: votedActors.has(activeActor),
          serverTime,
          remainingSeconds: 295,
        });

        if (url.endsWith('/deployment-approvals') && method === 'POST') {
          return jsonResponse(makeApproval(), 201);
        }
        if (url.endsWith(`/deployment-approvals/${approvalId}`) && method === 'GET') {
          return jsonResponse(makeApproval(), 200);
        }
        if (url.endsWith(`/deployment-approvals/apv_expired`) && method === 'GET') {
          return jsonResponse(makeProblem('GRAPH-0002', 409, 'Decision unavailable or stale.'), 409);
        }
        if (url.endsWith(`/deployment-approvals/${approvalId}/votes`) && method === 'POST') {
          voteCount += 1;
          votedActors.add(activeActor);
          return jsonResponse(makeApproval(), 201);
        }
        if (url.endsWith('/deployments') && method === 'POST') {
          if (failRecordOnce) {
            failRecordOnce = false;
            return new Response('Simulated 502 response loss', { status: 502, headers: { 'Content-Type': 'text/plain' } });
          }
          return jsonResponse(
            {
              deploymentId: 'dpl_01JDEPLOY000000000000000',
              modelVersionId: 'mdv_01JNEW000000000000000000',
              environment: body.environment,
              status: 'active',
              deployedDigest: digest,
              approvalId: body.approvalId,
              imageId: null,
              deployedAt: '2026-12-30T14:05:00Z',
              supersededAt: null,
            },
            201
          );
        }
        return jsonResponse({ items: [], nextCursor: null });
      }) as unknown as typeof globalThis.fetch;

      // 1. Requester submits deployment approval request -> NO approve button shown to requester!
      await act(async () => {
        root.render(
          <ModelLineageView
            projectId="prj_01"
            initialModelId="mdl_01JMODEL0000000000000000"
            initialVersion="1.0.0"
            currentUser={{ id: 'oidc:' + '1'.repeat(64) }}
            canRequest={true}
            canApprove={true}
            allowDevSimulation={false}
          />
        );
        await Promise.resolve();
      });

      await act(async () => {
        container.querySelector<HTMLButtonElement>('[data-testid="tab-deploy"]')!.click();
      });
      // Record-only notice MUST sit next to record button
      expect(container.querySelector('[data-testid="deploy-record-only-notice"]')?.textContent).toContain(
        '기록만 남기며 실제 장비에 모델을 설치하거나 실행 허가를 발행하지 않습니다.'
      );

      const envSelect = container.querySelector<HTMLSelectElement>('[data-testid="select-deploy-environment"]')!;
      const shaInput = container.querySelector<HTMLInputElement>('[data-testid="input-deploy-content-sha256"]')!;
      const reqForm = container.querySelector<HTMLFormElement>('[data-testid="deploy-step1-request-form"]')!;
      await act(async () => {
        setInputValue(envSelect, 'pilot');
        setInputValue(shaInput, digest);
      });
      await act(async () => {
        reqForm.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
        await Promise.resolve();
      });

      expect(container.querySelector('[data-testid="deploy-approval-vote-count"]')?.textContent).toContain('0 / 2');
      expect(container.querySelector('[data-testid="deploy-approval-remaining-time"]')?.textContent).toContain('유효 5분');
      expect(container.querySelector('[data-testid="deploy-approval-requester-self-notice"]')).not.toBeNull();
      expect(container.querySelector('[data-testid="btn-vote-deployment-approval"]')).toBeNull();

      // 2. Approver 1 opens by ID and votes (0/2 -> 1/2), record button stays disabled at 1/2
      activeActor = 'approver1';
      await act(async () => {
        root.render(
          <ModelLineageView
            projectId="prj_01"
            initialModelId="mdl_01JMODEL0000000000000000"
            initialVersion="1.0.0"
            currentUser={{ id: 'oidc:' + '2'.repeat(64) }}
            canRequest={true}
            canApprove={true}
            allowDevSimulation={false}
          />
        );
        await Promise.resolve();
      });
      const aidInput1 = container.querySelector<HTMLInputElement>('[data-testid="input-deploy-approval-id"]')!;
      const loadForm1 = container.querySelector<HTMLFormElement>('[data-testid="deploy-step2-load-form"]')!;
      await act(async () => {
        setInputValue(aidInput1, approvalId);
      });
      await act(async () => {
        loadForm1.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
        await Promise.resolve();
      });
      const voteBtn1 = container.querySelector<HTMLButtonElement>('[data-testid="btn-vote-deployment-approval"]')!;
      expect(voteBtn1).not.toBeNull();
      await act(async () => {
        voteBtn1.click();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(container.querySelector('[data-testid="deploy-approval-vote-count"]')?.textContent).toContain('1 / 2');
      expect(container.querySelector<HTMLButtonElement>('[data-testid="btn-record-deployment"]')!.disabled).toBe(true);

      // 3. Approver 2 opens by ID, votes (1/2 -> 2/2), then records with 502 response loss + identical-key retry
      activeActor = 'approver2';
      await act(async () => {
        root.render(
          <ModelLineageView
            projectId="prj_01"
            initialModelId="mdl_01JMODEL0000000000000000"
            initialVersion="1.0.0"
            currentUser={{ id: 'oidc:' + '3'.repeat(64) }}
            canRequest={true}
            canApprove={true}
            allowDevSimulation={false}
          />
        );
        await Promise.resolve();
      });
      const aidInput2 = container.querySelector<HTMLInputElement>('[data-testid="input-deploy-approval-id"]')!;
      const loadForm2 = container.querySelector<HTMLFormElement>('[data-testid="deploy-step2-load-form"]')!;
      await act(async () => {
        setInputValue(aidInput2, approvalId);
      });
      await act(async () => {
        loadForm2.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
        await Promise.resolve();
      });
      const voteBtn2 = container.querySelector<HTMLButtonElement>('[data-testid="btn-vote-deployment-approval"]')!;
      await act(async () => {
        voteBtn2.click();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(container.querySelector('[data-testid="deploy-approval-vote-count"]')?.textContent).toContain('2 / 2');

      const recordForm = container.querySelector<HTMLFormElement>('[data-testid="deploy-step4-record-form"]')!;
      await act(async () => {
        recordForm.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
        await Promise.resolve();
      });
      // First attempt hits 502 -> Korean retry explanation shown, same Idempotency-Key preserved!
      expect(container.querySelector('[data-testid="deploy-approval-error"]')?.textContent).toContain('Idempotency-Key');

      await act(async () => {
        recordForm.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
        await Promise.resolve();
      });
      const postDeploys = requests.filter((r) => r.method === 'POST' && r.url.endsWith('/deployments'));
      expect(postDeploys).toHaveLength(2);
      expect(postDeploys[0].key).toBeTruthy();
      expect(postDeploys[0].key).toBe(postDeploys[1].key);
      expect(postDeploys[1].body).toEqual({
        environment: 'pilot',
        approvalId,
      });
      expect(container.querySelector('[data-testid="registry-deploy-success"]')?.textContent).toContain('dpl_01JDEPLOY000000000000000');

      // 4. Expired approval returns 409 GRAPH-0002 -> Korean expiry reason shown!
      await act(async () => {
        setInputValue(aidInput2, 'apv_expired');
      });
      await act(async () => {
        loadForm2.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(container.querySelector('[data-testid="deploy-approval-error"]')?.textContent).toContain('만료');
    });

    it('uses server isRequester/hasVoted on fresh reload and monotonic server remainingSeconds under +2h/-2h PC clock skew', async () => {
      const digest = 'c'.repeat(64);
      const approvalDigest = 'd'.repeat(64);
      const approvalId = 'apv_01JCLOCKSKEW00000000000';
      const serverTime = '2026-12-30T14:00:00+00:00';
      const expiresAt = '2026-12-30T14:05:00+00:00';
      let mode: 'requester-reload' | 'voted-reload' | 'skew-ahead' | 'skew-behind' = 'requester-reload';
      let voteCalls = 0;

      globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        if (url.endsWith(`/deployment-approvals/${approvalId}`) && method === 'GET') {
          return jsonResponse(
            {
              purpose: 'model-deployment-v1',
              tenantId: '00000000-0000-0000-0000-000000000001',
              projectId: 'prj_01',
              modelId: 'mdl_01JMODEL0000000000000000',
              modelVersionId: 'mdv_01JNEW000000000000000000',
              version: '1.0.0',
              contentSha256: digest,
              environment: 'staging',
              approvalId,
              recoveryEpoch: '00000000-0000-0000-0000-000000000099',
              expiresAt,
              approvalDigest,
              voteCount: mode === 'voted-reload' ? 1 : 0,
              isRequester: mode === 'requester-reload',
              hasVoted: mode === 'voted-reload',
              serverTime,
              remainingSeconds: 290,
            },
            200
          );
        }
        if (url.endsWith(`/deployment-approvals/${approvalId}/votes`) && method === 'POST') {
          voteCalls += 1;
          return jsonResponse(
            {
              purpose: 'model-deployment-v1',
              tenantId: '00000000-0000-0000-0000-000000000001',
              projectId: 'prj_01',
              modelId: 'mdl_01JMODEL0000000000000000',
              modelVersionId: 'mdv_01JNEW000000000000000000',
              version: '1.0.0',
              contentSha256: digest,
              environment: 'staging',
              approvalId,
              recoveryEpoch: '00000000-0000-0000-0000-000000000099',
              expiresAt,
              approvalDigest,
              voteCount: 1,
              isRequester: false,
              hasVoted: true,
              serverTime,
              remainingSeconds: 289,
            },
            201
          );
        }
        return jsonResponse({ items: [], nextCursor: null });
      }) as unknown as typeof globalThis.fetch;

      const mountAndLoad = async (userId: string) => {
        await act(async () => {
          root.render(
            <ModelLineageView
              projectId="prj_01"
              initialModelId="mdl_01JMODEL0000000000000000"
              initialVersion="1.0.0"
              currentUser={{ id: userId }}
              canRequest={true}
              canApprove={true}
              allowDevSimulation={false}
            />
          );
          await Promise.resolve();
        });
        await act(async () => {
          container.querySelector<HTMLButtonElement>('[data-testid="tab-deploy"]')!.click();
        });
        const input = container.querySelector<HTMLInputElement>('[data-testid="input-deploy-approval-id"]')!;
        const form = container.querySelector<HTMLFormElement>('[data-testid="deploy-step2-load-form"]')!;
        await act(async () => {
          setInputValue(input, approvalId);
        });
        await act(async () => {
          form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
          await Promise.resolve();
          await Promise.resolve();
        });
      };

      // Case A: Requester with canApprove reloads fresh -> server isRequester=true hides vote button!
      mode = 'requester-reload';
      await mountAndLoad('oidc:requester-reload');
      expect(container.querySelector('[data-testid="btn-vote-deployment-approval"]')).toBeNull();
      expect(container.querySelector('[data-testid="deploy-approval-requester-self-notice"]')).not.toBeNull();

      // Case B: Prior voter reloads fresh -> server hasVoted=true hides vote button!
      mode = 'voted-reload';
      await mountAndLoad('oidc:voter-reload');
      expect(container.querySelector('[data-testid="btn-vote-deployment-approval"]')).toBeNull();
      expect(container.querySelector('[data-testid="deploy-approval-voted-notice"]')).not.toBeNull();

      // Case C: PC wall clock is +2 hours ahead of server -> display still shows ~4m50s and vote button works!
      const dateSpy = vi.spyOn(Date, 'now').mockReturnValue(Date.parse(serverTime) + 2 * 60 * 60 * 1000);
      try {
        mode = 'skew-ahead';
        await mountAndLoad('oidc:skew-ahead');
        expect(container.querySelector('[data-testid="deploy-approval-remaining-time"]')?.textContent).toContain('4분 50초');
        expect(container.querySelector('[data-testid="deploy-approval-server-time"]')?.textContent).toBe(serverTime);
        const btnAhead = container.querySelector<HTMLButtonElement>('[data-testid="btn-vote-deployment-approval"]')!;
        expect(btnAhead).not.toBeNull();
        expect(btnAhead.disabled).toBe(false);
        await act(async () => {
          btnAhead.click();
          await Promise.resolve();
          await Promise.resolve();
        });
        expect(voteCalls).toBe(1);

        // Case D: PC wall clock is -2 hours behind server -> display still shows ~4m50s (NOT 124m) and vote works!
        dateSpy.mockReturnValue(Date.parse(serverTime) - 2 * 60 * 60 * 1000);
        mode = 'skew-behind';
        await mountAndLoad('oidc:skew-behind');
        expect(container.querySelector('[data-testid="deploy-approval-remaining-time"]')?.textContent).toContain('4분 50초');
        const btnBehind = container.querySelector<HTMLButtonElement>('[data-testid="btn-vote-deployment-approval"]')!;
        expect(btnBehind).not.toBeNull();
        expect(btnBehind.disabled).toBe(false);
      } finally {
        dateSpy.mockRestore();
      }
    });
  });
});
