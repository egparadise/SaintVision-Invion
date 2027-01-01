import { _resetKernelMutationCache } from '@/shared/api/kernelMutations';
import { DesktopShell } from '@/features/desktop/DesktopShell';
import { ResourceExplorer } from '@/features/desktop/ResourceExplorer';
import { InvFileExplorer } from '@/features/desktop/InvFileExplorer';
import { ApprovalTimeError } from '@/shared/api/serverClock';
import { approveReviewed, type ReviewedAction } from '@/shared/api/approvalReview';
import React, { useState, useEffect, useRef } from 'react';
import { readFailure, readFailureDetail, type ReadFailure } from '@/shared/api/readFailure';
import { Header } from '@/shared/ui/Header';
import { ProjectSelectorControl } from '@/shared/ui/ProjectSelectorControl';
import { ClusterOverview } from '@/features/dashboard/ClusterOverview';
import { NodeList } from '@/features/nodes/NodeList';
import { NodeDetail } from '@/features/nodes/NodeDetail';
import { WorkspaceList } from '@/features/workspaces/WorkspaceList';
import { WorkspaceCreateModal } from '@/features/workspaces/WorkspaceCreateModal';
import { ProjectCreateModal } from '@/features/projects/ProjectCreateModal';
import { ExecutionResultView } from '@/features/workspaces/ExecutionResultView';
import { PlacementSimulator } from '@/features/placement/PlacementSimulator';
import { ConnectedWorkspaceEditor } from '@/features/editor/ConnectedWorkspaceEditor';
import { DistributedRecoveryView } from '@/features/recovery/DistributedRecoveryView';
import { AdminSecurityConsole } from '@/features/admin/AdminSecurityConsole';
import { fetchApprovalMode } from '@/shared/api/approvalMode';
import { NaturalLanguageRunView } from '@/features/agent/NaturalLanguageRunView';
import { ModelLineageView } from '@/features/mlops/ModelLineageView';
import { ReleaseCandidateView } from '@/features/release/ReleaseCandidateView';
import { IntranetDeploymentView } from '@/features/deployment/IntranetDeploymentView';
import { RunList } from '@/features/runs/RunList';
import { RunDetail } from '@/features/runs/RunDetail';
import { EvidenceViewer } from '@/features/evidence/EvidenceViewer';
import { ApprovalCenter } from '@/features/approvals/ApprovalCenter';
import { RunTerminal } from '@/features/terminal/RunTerminal';
import { loginIdentity } from '@/features/auth/Login';
import { ExpiryWarning } from '@/app/ExpiryWarning';
import { forgetEdits, suspendEdits, takeDeniedNotice } from '@/features/editor/expiryDrafts';
import { clearDrafts } from '@/features/editor/editorDrafts';
import { Login } from '@/features/auth/Login';
import { expireIfDue, clearSessionExpiration, onTokenExpired, performLogout } from '@/features/auth/session';
import { DeveloperStudio } from '@/features/studio/DeveloperStudio';
import { NodeItem, RunItem, ApprovalItem, WorkspaceItem, ExecutionResultItem, ProjectItem, ProjectNodeCertificateObservationResponse } from '@/contracts/types';
import { pauseExpiredRequests, apiClient, clearAuthToken, getAuthToken, isRouteNotFoundError, onUnauthorized } from '@/shared/api/client';
import type { NodePageResponse } from '@/contracts/node-page-response';
import type { WorkspaceSummaryResponse } from '@/contracts/project-workspaces-response';
import {
  fetchProjects,
  fetchProjectWorkspaces,
  createProjectWorkspace,
  setWorkspaceReady,
  formatProjectWorkspaceProblem,
} from '@/shared/api/projectObservation';
import {
  extractRequestedTabFromLocation,
  isDevSimulationEnabled,
  resolveSafePortalTab,
  type DevOnlySimulationTab,
} from '@/shared/config/simulationMode';
import { fetchObservedRuns, fetchObservedApprovals } from '@/shared/api/runApprovalObservation';
import { countConnectedNodes, observedNode } from '@/shared/api/nodeObservation';
import { setSessionOwner } from '@/shared/api/sessionOwner';
import { assertDashboardIdentities, joinDashboardResources } from '@/shared/api/dashboardResources';
import type { DashboardNodeResourceObservation } from '@/contracts/dashboard-resources';
import { deriveEffectiveClusterTrust, fetchProjectNodeCertificates, isCurrentNodeCertificateObservation, nextNodeCertificateTransition } from '@/shared/api/nodeCertificateObservation';
import { isValidContainmentView } from '@/shared/api/containment';
import { decideApproval, cancelKernelRun, cancelProblem } from '@/shared/api/kernelMutations';
import { getNodeJudgements, getNodeResourceUsage } from '@/features/desktop/fabricControlApi';
import type { ObservedNodeResourceUsage } from '@/contracts/kernel-observation';

function toWorkspaceItem(w: WorkspaceSummaryResponse): WorkspaceItem {
  return {
    id: w.workspaceId,
    projectId: w.projectId,
    name: w.name,
    targetNodeId: w.nodeId ?? null,
    toolName: w.toolName ?? undefined,
    allowedNext: Array.isArray(w.allowedNext) ? w.allowedNext : [],
    status: w.status,
    createdAt: w.createdAt,
  };
}

export interface AppProps {
  allowDevSimulation?: boolean;
}

export const App: React.FC<AppProps> = ({ allowDevSimulation }) => {
  const allowSimulation = isDevSimulationEnabled(allowDevSimulation);
  const [desktop, setDesktop] = useState(false);
  const [theme, setTheme] = useState<'light' | 'dark'>('dark');
  const [activeTab, setActiveTab] = useState('login');
  const [blockedSimulationTab, setBlockedSimulationTab] = useState<DevOnlySimulationTab | null>(null);
  const [observedNodes, setNodes] = useState<NodeItem[]>([]);
  // What the server decided about new work. Each part stays unknown when its own read fails.
  const judgementAppliedRef = useRef(0);
  const [serverJudgement, setServerJudgement] = useState<{ reasons?: Map<string, string>; killSwitch?: boolean }>({});
  const [workspaces, setWorkspaces] = useState<WorkspaceItem[]>([]);
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);
  const [isProjectCreateOpen, setIsProjectCreateOpen] = useState(false);
  const [retryingWorkspaceId, setRetryingWorkspaceId] = useState<string | null>(null);
  const [workspaceRetryErrors, setWorkspaceRetryErrors] = useState<Record<string, string>>({});
  const [selectedWorkspaceId, setSelectedWorkspaceId] = useState<string | null>(null);
  const [executionResult] = useState<ExecutionResultItem | null>(null);
  const [runs, setRuns] = useState<RunItem[]>([]);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [evidenceRunId, setEvidenceRunId] = useState<string | null>(null);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [approvalsState, setApprovalsState] = useState<'idle' | 'loading' | 'success' | 'error'>('idle');
  const [runsState, setRunsState] = useState<'idle' | 'loading' | 'success' | 'error'>('idle');
  const [lastNodesFetchedAt, setLastNodesFetchedAt] = useState<Date | null>(null);
  const [lastApprovalsFetchedAt, setLastApprovalsFetchedAt] = useState<Date | null>(null);
  const [lastRunsFetchedAt, setLastRunsFetchedAt] = useState<Date | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [nodeError, setNodeError] = useState<string | null>(null);
  // Read together with the errors above: whether the server refused, answered with an error, or was not reached.
  const [runFailure, setRunFailure] = useState<ReadFailure>('unreachable');
  const [approvalFailure, setApprovalFailure] = useState<ReadFailure>('unreachable');
  const [nodeFailure, setNodeFailure] = useState<ReadFailure>('unreachable');
  const [nodesState, setNodesState] = useState<'idle' | 'loading' | 'success' | 'error'>('idle');
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);
  const [workspacesState, setWorkspacesState] = useState<'idle' | 'loading' | 'success' | 'error'>('idle');
  const [projects, setProjects] = useState<ProjectItem[]>([]);
  const [projectId, setProjectId] = useState('');
  const [projectError, setProjectError] = useState<string | null>(null);
  const [nodeResourceUsage, setNodeResourceUsage] = useState<ObservedNodeResourceUsage | null>(null);
  const [nodeResourceUsageState, setNodeResourceUsageState] = useState<'idle' | 'unselected' | 'loading' | 'success' | 'error'>('idle');
  const [nodeResourceUsageError, setNodeResourceUsageError] = useState<string | null>(null);
  const [studioStep, setStudioStep] = useState<1 | 2 | 3 | 4>(1);
  const [studioNodeId, setStudioNodeId] = useState<string | null>(null);
  const [studioWorkspaceId, setStudioWorkspaceId] = useState<string | null>(null);
  const [studioRunId, setStudioRunId] = useState<string | null>(null);
  // The terminal stays on the Workspace it opened with even when the refreshed list starts with another one.
  const [terminalWorkspaceId, setTerminalWorkspaceId] = useState<string | null>(null);
  useEffect(() => {
    if (activeTab !== 'terminal' || workspaces.some((w) => w.id === terminalWorkspaceId)) return;
    setTerminalWorkspaceId(workspaces[0]?.id ?? null);
  }, [activeTab, workspaces, terminalWorkspaceId]);
  const [actionError, setActionError] = useState<string | null>(null);
  const [nodeSimState, setNodeSimState] = useState<'normal' | 'loading' | 'empty' | 'error' | 'forbidden'>('normal');
  const [currentUser, setCurrentUser] = useState<{ id: string; name: string; role: string; tenantId?: string } | null>(null);
  // A Run prepared for a project or an account that is no longer shown must not be opened later.
  const studioScope = `${currentUser?.tenantId}:${currentUser?.id}:${projectId}`;
  const studioScopeRef = useRef(studioScope);
  useEffect(() => { studioScopeRef.current = studioScope; }, [studioScope]);
  // Before any effect of a child reads what this browser kept for the account.
  React.useLayoutEffect(() => setSessionOwner(currentUser), [currentUser]);
  const [expiring, setExpiring] = useState(false);
  const signedInAs = React.useRef<string | null>(null);
  React.useLayoutEffect(() => {
    signedInAs.current = currentUser ? loginIdentity(currentUser) : null;
    setExpiring(false);
  }, [currentUser]);
  useEffect(() => {
    const warn = () => setExpiring(true);
    window.addEventListener('session-expiring', warn);
    window.addEventListener('pagehide', forgetEdits);
    return () => {
      window.removeEventListener('session-expiring', warn);
      window.removeEventListener('pagehide', forgetEdits);
    };
  }, []);
  const warning = expiring && <ExpiryWarning />;
  const editorOwner = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (!currentUser) return;
    // Unsaved edits wait for the same person to log in again; another person never sees them.
    const owner = JSON.stringify([currentUser.tenantId, currentUser.id]);
    if (editorOwner.current && editorOwner.current !== owner) clearDrafts();
    editorOwner.current = owner;
  }, [currentUser]);
  const [authError, setAuthError] = useState<string | null>(null);
  const [certificateObservation, setCertificateObservation] = useState<ProjectNodeCertificateObservationResponse | null>(null);
  const [certificateClock, setCertificateClock] = useState(Date.now);
  const now = Date.now();
  const clusterTrust = deriveEffectiveClusterTrust(certificateObservation, projectId, now);
  const certificateIsCurrent = isCurrentNodeCertificateObservation(certificateObservation, projectId, now);
  const nodes = React.useMemo(() => {
    const certificateItems = certificateIsCurrent && certificateObservation ? certificateObservation.items : [];
    const certificateMap = new Map(certificateItems.map(item => [item.nodeId, item.certificateNotAfter]));
    // NodePage certificate fields have not passed the canonical observation verifier.
    return observedNodes.map(node => ({ ...node, certificateNotAfter: certificateMap.get(node.id),
      availabilityReason: serverJudgement.reasons?.get(node.id),
      killSwitchEngaged: serverJudgement.killSwitch ?? node.killSwitchEngaged }));
  }, [observedNodes, certificateObservation, certificateIsCurrent, serverJudgement]);

  useEffect(() => {
    if (!certificateObservation) return;
    const currentTime = Date.now();
    const next = nextNodeCertificateTransition(certificateObservation, currentTime);
    if (next === null) return;
    // Independent of the 5s network polls, including when every request hangs.
    const timer = setTimeout(() => setCertificateClock(Date.now()), Math.min(next - currentTime, 2147483647));
    return () => clearTimeout(timer);
  }, [certificateObservation, certificateClock]);

  const sessionRef = useRef(0);
  const scopeRef = useRef(0);
  const activeProject = useRef('');
  const pendingModeFocusRef = useRef<'desktop' | 'portal' | null>(null);

  useEffect(() => {
    const targetMode = pendingModeFocusRef.current;
    if (!targetMode) return;
    if (targetMode === 'desktop' && desktop && currentUser && projectId) {
      pendingModeFocusRef.current = null;
      const startBtn = document.getElementById('desktop-start-menu-trigger');
      if (startBtn) {
        startBtn.focus();
      } else {
        document.querySelector<HTMLElement>('[data-testid="desktop-mode-switcher"]')?.focus();
      }
    } else if (targetMode === 'portal' && !desktop && currentUser) {
      pendingModeFocusRef.current = null;
      const desktopBtn = document.querySelector<HTMLElement>('button[aria-label="Web Desktop으로 전환"]');
      if (desktopBtn) {
        desktopBtn.focus();
      } else {
        document.querySelector<HTMLElement>('header button, main h1, main [tabindex]')?.focus();
      }
    }
  }, [desktop, currentUser, projectId]);
  const runRequest = useRef(0);
  const approvalRequest = useRef(0);
  const workspaceRequest = useRef(0);
  const projectRequest = useRef(0);
  const nodeRequest = useRef(0);
  const dashboardResources = useRef(new Map<string, DashboardNodeResourceObservation>());

  const nodeAppliedRef = useRef(0);
  const runAppliedRef = useRef(0);
  const approvalAppliedRef = useRef(0);
  const workspaceAppliedRef = useRef(0);

  const nodeAbortRef = useRef<AbortController | null>(null);
  const runAbortRef = useRef<AbortController | null>(null);
  const approvalAbortRef = useRef<AbortController | null>(null);
  const workspaceAbortRef = useRef<AbortController | null>(null);

  const resetAuthenticatedState = React.useCallback((errorMessage?: string | null) => {
    clearSessionExpiration();
    clearAuthToken();
    _resetKernelMutationCache();

    nodeAbortRef.current?.abort();
    runAbortRef.current?.abort();
    approvalAbortRef.current?.abort();
    workspaceAbortRef.current?.abort();

    sessionRef.current += 1;
    scopeRef.current += 1;
    nodeAppliedRef.current = ++nodeRequest.current;
    runAppliedRef.current = ++runRequest.current;
    approvalAppliedRef.current = ++approvalRequest.current;
    workspaceAppliedRef.current = ++workspaceRequest.current;

    activeProject.current = '';
    dashboardResources.current.clear();

    setCurrentUser(null);
    setProjectId('');
    setProjects([]);
    setProjectError(null);

    setNodes([]);
    setNodesState('idle');
    setNodeError(null);
    setLastNodesFetchedAt(null);
    setSelectedNodeId(null);
    setCertificateObservation(null); setServerJudgement({});

    setNodeResourceUsage(null);
    setNodeResourceUsageState('idle');
    setNodeResourceUsageError(null);

    setWorkspaces([]);
    setWorkspacesState('idle');
    setWorkspaceError(null);
    setSelectedWorkspaceId(null);
    setIsCreateModalOpen(false);
    setIsProjectCreateOpen(false);
    setRetryingWorkspaceId(null);
    setWorkspaceRetryErrors({});
    setBlockedSimulationTab(null);

    setRuns([]);
    setRunsState('idle');
    setRunError(null);
    setLastRunsFetchedAt(null);
    setSelectedRunId(null);

    setApprovals([]);
    setApprovalsState('idle');
    setApprovalError(null);
    setLastApprovalsFetchedAt(null);

    setEvidenceRunId(null);

    setStudioStep(1);
    setStudioNodeId(null);
    setStudioWorkspaceId(null);
    setStudioRunId(null);

    setActionError(null);
    setDesktop(false);

    if (errorMessage !== undefined) {
      setAuthError(errorMessage);
    }
    setActiveTab('login');
  }, []);

  useEffect(() => {
    onUnauthorized((problem) => {
      if (expireIfDue()) return;
      forgetEdits();
      resetAuthenticatedState(`[${problem.code}] ${problem.detail}`);
    });
    return () => onUnauthorized(null);
  }, [resetAuthenticatedState]);

  useEffect(() => {
    const unsubscribe = onTokenExpired((reason) => {
      pauseExpiredRequests();
      suspendEdits(signedInAs.current);
      resetAuthenticatedState(reason);
    });
    return () => unsubscribe();
  }, [resetAuthenticatedState]);

  // Only for sentences shown before a request exists; every request says itself how it is approved.
  useEffect(() => {
    if (!currentUser) return;
    const controller = new AbortController();
    const read = () => void fetchApprovalMode({ signal: controller.signal }).catch(() => { /* The words for two people stay. */ });
    read();
    const timer = setInterval(read, 60_000);
    return () => { clearInterval(timer); controller.abort(); };
  }, [currentUser]);

  const selectedProject = projects.find(p => p.id === projectId);
  const chooseProject = (id: string) => {
    nodeAbortRef.current?.abort();
    runAbortRef.current?.abort();
    approvalAbortRef.current?.abort();
    workspaceAbortRef.current?.abort();

    scopeRef.current += 1;
    nodeAppliedRef.current = ++nodeRequest.current;
    runAppliedRef.current = ++runRequest.current;
    approvalAppliedRef.current = ++approvalRequest.current;
    workspaceAppliedRef.current = ++workspaceRequest.current;
    activeProject.current = id;
    dashboardResources.current.clear();
    setRunError(null); setApprovalError(null); setWorkspaceError(null); setNodeError(null);
    setProjectId(id); setRuns([]); setApprovals([]); setWorkspaces([]);
    setNodes([]); setCertificateObservation(null); setServerJudgement({});
    setNodesState('idle'); setRunsState('idle'); setApprovalsState('idle'); setWorkspacesState('idle');
    setLastNodesFetchedAt(null); setLastRunsFetchedAt(null); setLastApprovalsFetchedAt(null);
    setSelectedNodeId(null); setNodeResourceUsage(null); setNodeResourceUsageState('idle'); setNodeResourceUsageError(null);
    setSelectedRunId(null); setSelectedWorkspaceId(null); setEvidenceRunId(null);
    setStudioWorkspaceId(null); setStudioRunId(null); setStudioNodeId(null); setStudioStep(1);
    setRetryingWorkspaceId(null); setWorkspaceRetryErrors({});
  };

  const selectSafeTab = React.useCallback(
    (requestedTab: string) => {
      const resolved = resolveSafePortalTab(requestedTab, allowSimulation, 'dashboard');
      setActiveTab(resolved.tab);
      setBlockedSimulationTab(resolved.blockedSimulationTab);
    },
    [allowSimulation]
  );

  useEffect(() => {
    if (!currentUser || typeof window === 'undefined') return;
    const syncFromLocation = () => {
      const fromUrl = extractRequestedTabFromLocation(window.location);
      if (fromUrl) {
        selectSafeTab(fromUrl);
      }
    };
    window.addEventListener('popstate', syncFromLocation);
    window.addEventListener('hashchange', syncFromLocation);
    return () => {
      window.removeEventListener('popstate', syncFromLocation);
      window.removeEventListener('hashchange', syncFromLocation);
    };
  }, [currentUser, selectSafeTab]);

  const reloadProjects = React.useCallback(async (preferredProjectId?: string) => {
    const currentSession = sessionRef.current;
    const request = ++projectRequest.current;
    try {
      const items = await fetchProjects();
      if (sessionRef.current !== currentSession || projectRequest.current !== request) return;
      setProjects(items);
      setProjectError(null);
      if (preferredProjectId && items.some((p) => p.id === preferredProjectId)) {
        chooseProject(preferredProjectId);
      } else if (preferredProjectId) {
        chooseProject(preferredProjectId);
      } else {
        chooseProject(items[0]?.id ?? '');
      }
    } catch {
      if (sessionRef.current === currentSession && projectRequest.current === request) {
        setProjectError('프로젝트 목록을 확인하지 못했습니다.');
      }
    }
  }, []);

  useEffect(() => {
    let active = true;
    const currentSession = sessionRef.current;
    // A slow first answer must not replace the list read after creating a project.
    const request = ++projectRequest.current;
    const isCurrent = () => active && sessionRef.current === currentSession && projectRequest.current === request;
    let again: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | undefined;
    // Every other list waits for a project, so one failed or unanswered read must not end the reading.
    const read = async () => {
      const current = new AbortController();
      controller = current;
      const limit = setTimeout(() => current.abort(new Error('REQUEST_TIMEOUT')), 10000);
      try {
        const items = await fetchProjects({ signal: current.signal });
        if (!isCurrent()) return;
        setProjects(items);
        setProjectError(null);
        // A project typed in while the list was missing stays chosen.
        if (!activeProject.current) chooseProject(items[0]?.id ?? '');
      } catch {
        if (!isCurrent()) return;
        setProjectError('프로젝트 목록을 확인하지 못했습니다. 잠시 뒤 다시 확인합니다.');
        again = setTimeout(() => void read(), 5000);
      } finally {
        clearTimeout(limit);
      }
    };
    setProjects([]); chooseProject(''); setProjectError(null);
    if (currentUser) void read();
    return () => { active = false; clearTimeout(again); controller?.abort(); };
  }, [currentUser]);

  useEffect(() => {
    let active = true;
    const currentSession = sessionRef.current;
    const currentScope = scopeRef.current;
    if (!selectedNodeId) {
      setNodeResourceUsage(null);
      setNodeResourceUsageState('idle');
      setNodeResourceUsageError(null);
      return;
    }
    if (!projectId) {
      setNodeResourceUsage(null);
      setNodeResourceUsageState('unselected');
      setNodeResourceUsageError(null);
      return;
    }
    setNodeResourceUsageState('loading');
    setNodeResourceUsageError(null);
    getNodeResourceUsage(selectedNodeId, projectId)
      .then((usage) => {
        if (active && sessionRef.current === currentSession && scopeRef.current === currentScope) {
          setNodeResourceUsage(usage);
          setNodeResourceUsageState('success');
          setNodeResourceUsageError(null);
        }
      })
      .catch((err) => {
        if (active && sessionRef.current === currentSession && scopeRef.current === currentScope) {
          setNodeResourceUsage(null);
          setNodeResourceUsageState('error');
          setNodeResourceUsageError(
            err instanceof Error ? err.message : '노드 자원 사용량을 조회하지 못했습니다.'
          );
        }
      });
    return () => {
      active = false;
    };
  }, [selectedNodeId, projectId]);

  const handleOpenStudio = (opts: { step?: 1 | 2 | 3 | 4; nodeId?: string; workspaceId?: string; runId?: string }) => {
    if (opts.step) setStudioStep(opts.step);
    // What an earlier visit opened must not decide the step or the Run of this one.
    setStudioNodeId(opts.nodeId ?? null);
    if (opts.workspaceId) setStudioWorkspaceId(opts.workspaceId);
    setStudioRunId(opts.runId ?? null);
    setActiveTab('studio');
  };

  const fetchNodes = React.useCallback(async (isBackground: boolean | any = false) => {
    const isBg = isBackground === true;
    if (!currentUser) {
      setNodesState('idle');
      return;
    }
    const targetPrj = projectId || activeProject.current;
    if (!targetPrj) {
      setNodesState('idle');
      return;
    }

    if (!isBg && nodeAbortRef.current) {
      nodeAbortRef.current.abort();
    }

    const currentSession = sessionRef.current;
    const currentScope = scopeRef.current;
    const request = ++nodeRequest.current;
    const nodeCredential = getAuthToken();

    const controller = new AbortController();
    nodeAbortRef.current = controller;

    // Documented finite timeout: 10,000ms (10s)
    // Ensures hanging/504 requests become explicit error/stale, never indefinite 0 success
    const timeoutId = setTimeout(() => {
      controller.abort(new Error('REQUEST_TIMEOUT'));
    }, 10000);

    if (!isBg) {
      setNodesState('loading');
      setNodeError(null);
    }
    let identityPublished = false;
    void Promise.allSettled([
      getNodeJudgements(controller.signal),
      apiClient<unknown>('/v1/operations/kill-switch', { signal: controller.signal }),
    ]).then(([reasons, control]) => {
      const superseded = controller.signal.aborted && controller.signal.reason?.message !== 'REQUEST_TIMEOUT';
      if (superseded || getAuthToken() !== nodeCredential || sessionRef.current !== currentSession ||
          scopeRef.current !== currentScope || request <= judgementAppliedRef.current) return;
      judgementAppliedRef.current = request;
      setServerJudgement({
        reasons: reasons.status === 'fulfilled' ? reasons.value : undefined,
        killSwitch: control.status === 'fulfilled' && isValidContainmentView(control.value) && control.value.nodeId === null
          ? control.value.killSwitchActive : undefined,
      });
    });
    try {
      let basePath = `/v1/projects/${encodeURIComponent(targetPrj)}/nodes`;
      let firstPage: NodePageResponse;
      try {
        firstPage = await apiClient<NodePageResponse>(basePath, { signal: controller.signal });
      } catch (err: any) {
        if (isRouteNotFoundError(err)) {
          basePath = '/v1/nodes';
          firstPage = await apiClient<NodePageResponse>(basePath, { signal: controller.signal });
        } else {
          throw err;
        }
      }

      if (!Array.isArray(firstPage.items)) {
        throw new Error('노드 목록 응답 형식이 올바르지 않습니다.');
      }

      const allItems: NodePageResponse['items'] = [...firstPage.items];
      const seenCursors = new Set<string>();
      let nextCursor =
        typeof firstPage.nextCursor === 'string' && firstPage.nextCursor.trim()
          ? firstPage.nextCursor
          : null;
      const MAX_NODE_PAGES = 100;
      let pagesFetched = 1;

      while (nextCursor) {
        if (seenCursors.has(nextCursor)) {
          throw new Error(`노드 목록 페이지네이션 커서 순환 감지 (${nextCursor})`);
        }
        if (pagesFetched >= MAX_NODE_PAGES) {
          throw new Error('노드 목록 페이지네이션 최대 한도를 초과했습니다.');
        }
        seenCursors.add(nextCursor);
        const page = await apiClient<NodePageResponse>(
          `${basePath}?cursor=${encodeURIComponent(nextCursor)}`, { signal: controller.signal }
        );
        if (!Array.isArray(page.items)) {
          throw new Error('노드 목록 응답 형식이 올바르지 않습니다.');
        }
        allItems.push(...page.items);
        pagesFetched += 1;
        nextCursor =
          typeof page.nextCursor === 'string' && page.nextCursor.trim()
            ? page.nextCursor
            : null;
      }

      let certObs: ProjectNodeCertificateObservationResponse | null = null;
      try {
        certObs = await fetchProjectNodeCertificates(targetPrj, controller.signal);
      } catch (err: any) {
        if (controller.signal.aborted) {
          throw err;
        }
        certObs = null;
      }

      if (controller.signal.aborted) throw new Error('Node poll aborted');
      if (getAuthToken() === nodeCredential && sessionRef.current === currentSession && scopeRef.current === currentScope && request > nodeAppliedRef.current) {
        const observedAt = (firstPage as { observedAt?: unknown }).observedAt;
        const identities = allItems.map((item) => observedNode(item, observedAt));
        assertDashboardIdentities(identities);
        nodeAppliedRef.current = request;
        dashboardResources.current = new Map(identities.flatMap(node => {
          const value = dashboardResources.current.get(node.id);
          return value?.projectId === targetPrj ? [[node.id, value] as const] : [];
        }));
        setNodes(identities.map(node => ({ ...node, resourceObservation: {
          projectId: targetPrj, usage: null, issues: [], error: null,
          ...(dashboardResources.current.get(node.id)?.projectId === targetPrj ? dashboardResources.current.get(node.id) : {}), loading: true,
        } })));
        setCertificateObservation(certObs);
        setNodesState('success');
        setLastNodesFetchedAt(new Date());
        setNodeError(null);
        identityPublished = true;
        await joinDashboardResources(identities, targetPrj, controller.signal, dashboardResources.current, node => {
          const timedOut = controller.signal.reason?.message === 'REQUEST_TIMEOUT';
          if ((!controller.signal.aborted || timedOut) && getAuthToken() === nodeCredential &&
              sessionRef.current === currentSession && scopeRef.current === currentScope && request === nodeAppliedRef.current) {
            dashboardResources.current.set(node.id, node.resourceObservation!);
            setNodes(current => current.map(existing => existing.id === node.id ? node : existing));
          }
        });
      }
    } catch (err: any) {
      clearTimeout(timeoutId);
      const isTimeout = controller.signal.aborted && (
        controller.signal.reason?.message === 'REQUEST_TIMEOUT' ||
        controller.signal.reason === 'REQUEST_TIMEOUT'
      );
      if (controller.signal.aborted && !isTimeout) {
        return;
      }
      if (identityPublished) return; // Per-node failures never erase a genuine identity/heartbeat page.
      if (getAuthToken() === nodeCredential && sessionRef.current === currentSession && scopeRef.current === currentScope && request > nodeAppliedRef.current) {
        nodeAppliedRef.current = request;
        setNodesState('error');
        const msg = isTimeout
          ? '클러스터 노드 응답 시간 초과 (10s Timeout)'
          : readFailureDetail(err, err?.message || '노드 목록을 확인하지 못했습니다.');
        setNodeFailure(readFailure(err, isTimeout));
        setNodeError(msg);
      }
    } finally {
      clearTimeout(timeoutId);
    }
  }, [currentUser, projectId]);

  const fetchRuns = React.useCallback(async (isBackground: boolean | any = false) => {
    const isBg = isBackground === true;
    if (!currentUser || !projectId || activeProject.current !== projectId) return;

    if (!isBg && runAbortRef.current) {
      runAbortRef.current.abort();
    }

    const currentSession = sessionRef.current;
    const scope = scopeRef.current;
    const request = ++runRequest.current;

    const controller = new AbortController();
    runAbortRef.current = controller;

    const timeoutId = setTimeout(() => {
      controller.abort(new Error('REQUEST_TIMEOUT'));
    }, 10000);

    if (!isBg) {
      setRunsState('loading');
      setRunError(null);
    }
    try {
      const items = await fetchObservedRuns(projectId, { signal: controller.signal });
      clearTimeout(timeoutId);
      if (sessionRef.current === currentSession && scopeRef.current === scope && request > runAppliedRef.current) {
        runAppliedRef.current = request;
        setRuns(items);
        setRunsState('success');
        setLastRunsFetchedAt(new Date());
        setRunError(null);
      }
    } catch (err: any) {
      clearTimeout(timeoutId);
      const isTimeout = controller.signal.aborted && (
        controller.signal.reason?.message === 'REQUEST_TIMEOUT' ||
        controller.signal.reason === 'REQUEST_TIMEOUT'
      );
      if (controller.signal.aborted && !isTimeout) {
        return;
      }
      if (sessionRef.current === currentSession && scopeRef.current === scope && request > runAppliedRef.current) {
        runAppliedRef.current = request;
        setRunsState('error');
        const prob = err?.problem;
        const msg = isTimeout
          ? 'Run 목록 응답 시간 초과 (10s Timeout)'
          : prob?.code
          ? `[${prob.code}] ${prob.detail} (traceId: ${prob.traceId})`
          : (err?.message || 'Run 목록을 확인하지 못했습니다.');
        setRunFailure(readFailure(err, isTimeout));
        setRunError(msg);
      }
    } finally {
      clearTimeout(timeoutId);
    }
  }, [currentUser, projectId]);

  const fetchApprovals = React.useCallback(async (isBackground: boolean | any = false) => {
    const isBg = isBackground === true;
    if (!currentUser || !projectId || activeProject.current !== projectId) return;

    if (!isBg && approvalAbortRef.current) {
      approvalAbortRef.current.abort();
    }

    const currentSession = sessionRef.current;
    const scope = scopeRef.current;
    const request = ++approvalRequest.current;

    const controller = new AbortController();
    approvalAbortRef.current = controller;

    const timeoutId = setTimeout(() => {
      controller.abort(new Error('REQUEST_TIMEOUT'));
    }, 10000);

    if (!isBg) {
      setApprovalsState('loading');
      setApprovalError(null);
    }
    try {
      const items = await fetchObservedApprovals(projectId, { signal: controller.signal });
      clearTimeout(timeoutId);
      if (sessionRef.current === currentSession && scopeRef.current === scope && request > approvalAppliedRef.current) {
        approvalAppliedRef.current = request;
        setApprovals(items);
        setApprovalsState('success');
        setLastApprovalsFetchedAt(new Date());
        setApprovalError(null);
      }
    } catch (err) {
      clearTimeout(timeoutId);
      const isTimeout = controller.signal.aborted && (
        controller.signal.reason?.message === 'REQUEST_TIMEOUT' ||
        controller.signal.reason === 'REQUEST_TIMEOUT'
      );
      if (controller.signal.aborted && !isTimeout) {
        return;
      }
      if (sessionRef.current === currentSession && scopeRef.current === scope && request > approvalAppliedRef.current) {
        approvalAppliedRef.current = request;
        setApprovalsState('error');
        const msg = isTimeout
          ? '승인 목록 응답 시간 초과 (10s Timeout)'
          : readFailureDetail(err, '승인 목록을 확인하지 못했습니다.');
        setApprovalFailure(readFailure(err, isTimeout));
        setApprovalError(msg);
      }
    } finally {
      clearTimeout(timeoutId);
    }
  }, [currentUser, projectId]);

  const fetchWorkspaces = React.useCallback(async (isBackground: boolean | any = false) => {
    const isBg = isBackground === true;
    if (!currentUser || !projectId || activeProject.current !== projectId) {
      setWorkspacesState('idle');
      return;
    }

    if (!isBg && workspaceAbortRef.current) {
      workspaceAbortRef.current.abort();
    }

    const currentSession = sessionRef.current;
    const scope = scopeRef.current;
    const request = ++workspaceRequest.current;

    const controller = new AbortController();
    workspaceAbortRef.current = controller;

    const timeoutId = setTimeout(() => {
      controller.abort(new Error('REQUEST_TIMEOUT'));
    }, 10000);

    if (!isBg) {
      setWorkspacesState('loading');
      setWorkspaceError(null);
    }
    try {
      const items = await fetchProjectWorkspaces(projectId, { signal: controller.signal });
      clearTimeout(timeoutId);
      if (sessionRef.current === currentSession && scopeRef.current === scope && request > workspaceAppliedRef.current) {
        workspaceAppliedRef.current = request;
        setWorkspaces(items.map(toWorkspaceItem));
        setWorkspacesState('success');
        setWorkspaceError(null);
      }
    } catch (err: any) {
      clearTimeout(timeoutId);
      const isTimeout = controller.signal.aborted && (
        controller.signal.reason?.message === 'REQUEST_TIMEOUT' ||
        controller.signal.reason === 'REQUEST_TIMEOUT'
      );
      if (controller.signal.aborted && !isTimeout) {
        return;
      }
      if (sessionRef.current === currentSession && scopeRef.current === scope && request > workspaceAppliedRef.current) {
        workspaceAppliedRef.current = request;
        setWorkspacesState('error');
        const msg = isTimeout
          ? 'Workspace 목록 응답 시간 초과 (10s Timeout)'
          : (err?.message || 'Workspace 목록을 확인하지 못했습니다.');
        setWorkspaceError(msg);
      }
    } finally {
      clearTimeout(timeoutId);
    }
  }, [currentUser, projectId]);

  const handleManualRetryNodes = React.useCallback(async () => {
    await fetchNodes(false);
  }, [fetchNodes]);

  const handleManualRetryRuns = React.useCallback(async () => {
    await fetchRuns(false);
  }, [fetchRuns]);

  const handleManualRetryApprovals = React.useCallback(async () => {
    await fetchApprovals(false);
  }, [fetchApprovals]);

  useEffect(() => {
    return () => {
      nodeAbortRef.current?.abort();
      runAbortRef.current?.abort();
      approvalAbortRef.current?.abort();
      workspaceAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  // Initial load from live backend endpoints
  useEffect(() => {
    fetchNodes(false);
    fetchRuns(false);
    fetchApprovals(false);
    fetchWorkspaces(false);
  }, [fetchNodes, fetchRuns, fetchApprovals, fetchWorkspaces]);

  // Periodic Telemetry Sync (Genuine Server Polling, Zero Synthetic Fluctuations)
  useEffect(() => {
    const interval = setInterval(() => {
      fetchNodes(true);
      fetchRuns(true);
      fetchApprovals(true);
      fetchWorkspaces(true);
    }, 5000);
    return () => clearInterval(interval);
  }, [fetchNodes, fetchRuns, fetchApprovals, fetchWorkspaces]);

  const toggleTheme = () => {
    setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'));
  };

  const handleApprove = async (approvalId: string, _nonce: string, shown?: ReviewedAction) => {
    const currentSession = sessionRef.current;
    const currentScope = scopeRef.current;
    try {
      setActionError(null);
      if (approvalsState === 'error') {
        throw new Error('안건 목록이 갱신 실패(stale) 상태이므로 새로고침 후 다시 시도하십시오.');
      }
      const approval = approvals.find((a) => a.id === approvalId);
      if (!approval || activeProject.current !== approval.projectId) throw new Error('승인 안건을 다시 선택하세요.');
      await approveReviewed(approval, shown);
      if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
        return;
      }
      // Fetch fresh runs and approvals after server confirmed approval
      await Promise.all([fetchApprovals(), fetchRuns()]);
    } catch (err: any) {
      if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
        return;
      }
      console.error('Backend approval API failed:', err);
      const errMsg = err?.problem?.detail || err?.detail || err?.message || '승인 처리 중 오류가 발생했습니다.';
      setActionError(`승인 처리 실패: ${errMsg}`);
      if (err instanceof ApprovalTimeError) void fetchApprovals(); // Reviewed again from what the server has now.
      throw err;
    }
  };

  const handleReject = async (approvalId: string, _reason: string) => {
    const currentSession = sessionRef.current;
    const currentScope = scopeRef.current;
    try {
      setActionError(null);
      if (approvalsState === 'error') {
        throw new Error('안건 목록이 갱신 실패(stale) 상태이므로 새로고침 후 다시 시도하십시오.');
      }
      const approval = approvals.find((a) => a.id === approvalId);
      if (!approval) throw new Error('승인 요청을 새로고침하세요.');
      await decideApproval(approval, 'reject');
      if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
        return;
      }
      // Fetch fresh runs and approvals after server confirmed rejection
      await Promise.all([fetchApprovals(), fetchRuns()]);
    } catch (err: any) {
      if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
        return;
      }
      console.error('Backend approval reject API failed:', err);
      const errMsg = err?.problem?.detail || err?.detail || err?.message || '승인 반려 처리 중 오류가 발생했습니다.';
      setActionError(`승인 반려 실패: ${errMsg}`);
      throw err;
    }
  };

  const handleCancelRun = async (runId: string) => {
    const currentSession = sessionRef.current;
    const currentScope = scopeRef.current;
    try {
      setActionError(null);
      const targetRun = runs.find((r) => r.id === runId);
      await cancelKernelRun(targetRun?.projectId, runId);
      if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
        return;
      }
      await fetchRuns();
    } catch (err) {
      if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
        return;
      }
      console.warn('Backend run cancellation API error:', err);
      setActionError(cancelProblem(err));
      throw err;
    }
  };

  const selectedNode = nodes.find((n) => n.id === selectedNodeId);
  const selectedRun = runs.find((r) => r.id === selectedRunId);

  const connection = countConnectedNodes(nodes, { failed: nodesState === 'error', at: lastNodesFetchedAt });

  const globalErrorBanner = actionError ? (
    <div
      role="alert"
      data-testid="app-global-action-error"
      style={{
        padding: '10px 16px',
        backgroundColor: 'var(--color-risk-l3-bg)',
        color: 'var(--color-risk-l3-text)',
        borderBottom: '1px solid var(--color-risk-l3-border)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        fontWeight: 500,
        fontSize: '0.875rem',
        zIndex: 1000,
      }}
    >
      <span>{actionError}</span>
      <button
        type="button"
        data-testid="app-global-action-error-dismiss"
        onClick={() => setActionError(null)}
        style={{
          marginLeft: '12px',
          padding: '2px 8px',
          border: '1px solid var(--color-risk-l3-border)',
          borderRadius: '4px',
          backgroundColor: 'var(--color-bg-surface)',
          color: 'var(--color-risk-l3-text)',
          cursor: 'pointer',
          fontSize: '0.75rem',
        }}
      >
        닫기
      </button>
    </div>
  ) : null;

  if (!currentUser) return <Login onLoginSuccess={user => {
    setAuthError(null);
    setActionError(takeDeniedNotice() ? '편집 권한이 없는 프로젝트의 저장 전 편집을 버렸습니다.' : null);
    setWorkspaceError(null);
    setSelectedWorkspaceId(null);
    sessionRef.current += 1;
    setCurrentUser(user);
    const requestedFromUrl = typeof window !== 'undefined' ? extractRequestedTabFromLocation(window.location) : null;
    if (requestedFromUrl) {
      const resolved = resolveSafePortalTab(requestedFromUrl, allowSimulation, 'dashboard');
      setActiveTab(resolved.tab);
      setBlockedSimulationTab(resolved.blockedSimulationTab);
    } else {
      setActiveTab('dashboard');
      setBlockedSimulationTab(null);
    }
  }} initialError={authError} />;

  if (desktop && currentUser && projectId) return (
    <>
      {warning}
      {globalErrorBanner}
      <DesktopShell
        key={`${currentUser.tenantId}:${currentUser.id}:${projectId}`} projectId={projectId}
        tenantId={currentUser.tenantId}
        nodes={nodes} nodesState={nodesState} nodesError={nodeError} nodesFailure={nodeFailure} lastNodesFetchedAt={lastNodesFetchedAt}
        runs={runs} approvals={approvals} workspaces={workspaces}
        currentReviewerId={currentUser.id} onRefreshNodes={handleManualRetryNodes}
        onApprove={handleApprove} onReject={handleReject} onChangeUser={() => {}}
        onSwitchToPortalView={() => {
          pendingModeFocusRef.current = 'portal';
          setDesktop(false);
        }} currentTheme={theme}
        onToggleTheme={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
        trust={clusterTrust} />
    </>
  );

  return (
    <>
    {warning}
    <div style={{ minHeight: '100vh', display: 'flex', flexDirection: 'column' }}>
      {globalErrorBanner}
      <Header
        onSwitchToDesktop={currentUser && projectId ? () => {
          pendingModeFocusRef.current = 'desktop';
          setDesktop(true);
        } : undefined}
        currentTheme={theme}
        onToggleTheme={toggleTheme}
        onlineNodesCount={connection?.connected ?? null}
        totalNodesCount={connection?.total ?? null}
        nodesUnavailable={!connection && (nodesState === 'error' || lastNodesFetchedAt !== null)}
        activeTab={activeTab}
        allowDevSimulation={allowSimulation}
        onSelectTab={(tab) => {
          selectSafeTab(tab);
          setSelectedNodeId(null);
          setNodeResourceUsage(null);
          setNodeResourceUsageState('idle');
          setNodeResourceUsageError(null);
          setSelectedWorkspaceId(null);
          setSelectedRunId(null);
          setEvidenceRunId(null);
        }}
        currentUser={currentUser}
        onLogout={() => {
          forgetEdits();
          performLogout({ redirectIdp: true, postLogoutRedirectUri: window.location.origin });
          resetAuthenticatedState(null);
        }}
      />

      <main style={{ flex: 1, padding: '32px 24px', maxWidth: '1200px', margin: '0 auto', width: '100%', boxSizing: 'border-box' }}>
        {blockedSimulationTab && !allowSimulation && (
          <div
            role="status"
            data-testid="simulation-route-blocked-notice"
            style={{
              padding: '10px 14px',
              marginBottom: '16px',
              borderRadius: 'var(--radius-md)',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-strong)',
              color: 'var(--color-text-secondary)',
              fontSize: '0.8125rem',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: '12px',
            }}
          >
            <span>
              운영 빌드에서는 개발용 모의 화면(<code>{blockedSimulationTab}</code>)에 접근할 수 없습니다. 클러스터 개요로 이동했습니다.
            </span>
            <button
              type="button"
              onClick={() => setBlockedSimulationTab(null)}
              style={{
                padding: '2px 8px',
                borderRadius: '4px',
                border: '1px solid var(--color-border-subtle)',
                backgroundColor: 'var(--color-bg-surface)',
                color: 'var(--color-text-secondary)',
                cursor: 'pointer',
                fontSize: '0.75rem',
              }}
            >
              닫기
            </button>
          </div>
        )}
        {currentUser && (
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px', marginBottom: '16px', width: '100%', maxWidth: '100%', minWidth: 0 }}>
            <ProjectSelectorControl
              projects={projects}
              projectId={projectId}
              onSelectProject={chooseProject}
            />
            <button
              type="button"
              data-testid="open-create-project-btn"
              onClick={() => setIsProjectCreateOpen(true)}
              style={{
                fontSize: '0.8rem',
                padding: '4px 10px',
                borderRadius: '4px',
                border: '1px solid var(--color-brand-primary)',
                backgroundColor: 'var(--color-bg-surface)',
                color: 'var(--color-brand-primary)',
                fontWeight: 600,
                cursor: 'pointer',
              }}
            >
              + 새 프로젝트
            </button>
            <input
              type="text"
              placeholder="직접 입력 (Project ID)"
              data-testid="direct-project-input"
              style={{ fontSize: '0.8rem', padding: '2px 6px', borderRadius: '4px', border: '1px solid var(--color-border-subtle)', maxWidth: '100%', minWidth: 0 }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  const val = (e.target as HTMLInputElement).value.trim();
                  if (val) chooseProject(val);
                }
              }}
            />
            {projectError && <span role="alert">{projectError}</span>}
          </div>
        )}
        <ProjectCreateModal
          isOpen={isProjectCreateOpen}
          onClose={() => setIsProjectCreateOpen(false)}
          onCreated={async (created) => {
            await reloadProjects(created.projectId);
          }}
        />
        {nodeError && <p role="alert" data-testid="app-node-error">{nodeError}</p>}
        {workspaceError && <p role="alert" data-testid="app-workspace-error">{workspaceError}</p>}
        {runError && <p role="alert" data-testid="app-run-error">{runError}</p>}
        {approvalError && <p role="alert">{approvalError}</p>}
        {/* Tab 1: Dashboard */}
        {activeTab === 'dashboard' && (
          <ClusterOverview
            nodes={nodes}
            runs={runs}
            pendingApprovalsCount={approvals.filter((a) => a.status === 'pending').length}
            nodesState={nodesState}
            nodeError={nodeError}
            nodeFailure={nodeFailure}
            lastFetchedAt={lastNodesFetchedAt}
            onRefresh={handleManualRetryNodes}
            onNavigate={(tab) => {
              setActiveTab(tab);
              setSelectedNodeId(null);
              setSelectedRunId(null);
            }}
          />
        )}

        {activeTab === 'studio' && !selectedProject && <p role="status">프로젝트를 선택하면 Studio를 열 수 있습니다.</p>}
        {/* Tab 1.5: Integrated Developer Studio */}
        {activeTab === 'studio' && selectedProject && (
          <DeveloperStudio
            key={projectId}
            project={selectedProject}
            nodes={nodes}
            nodesRead={nodesState === 'success'}
            runs={runs}
            approvals={approvals}
            currentUser={currentUser}
            initialStep={studioStep}
            initialNodeId={studioNodeId}
            initialWorkspaceId={studioWorkspaceId}
            initialRunId={studioRunId}
            onNavigateTab={(tab, entityId) => {
              setActiveTab(tab as any);
              if (tab === 'runs' && entityId) setSelectedRunId(entityId);
              if (tab === 'nodes' && entityId) setSelectedNodeId(entityId);
            }}
            onRefreshRuns={handleManualRetryRuns}
            onRunPrepared={(runId) => {
              if (studioScopeRef.current !== studioScope) return;
              setStudioRunId(runId);
              setStudioNodeId(null);
            }}
            onApprove={handleApprove}
            onReject={handleReject}
          />
        )}

        {/* Tab 2: Nodes */}
        {activeTab === 'nodes' && (
          <div>
            {selectedNode ? (
              <NodeDetail
                node={selectedNode}
                nodesCurrent={connection !== null}
                projectId={projectId}
                resourceUsage={nodeResourceUsage ?? undefined}
                resourceUsageState={nodeResourceUsageState}
                resourceUsageError={nodeResourceUsageError}
                onBack={() => {
                  setSelectedNodeId(null);
                  setNodeResourceUsage(null);
                  setNodeResourceUsageState('idle');
                  setNodeResourceUsageError(null);
                }}
                onOpenStudio={(nodeId) => handleOpenStudio({ step: 2, nodeId })}
              />
            ) : (
              <div>
                {/* 5-State Simulation Controls (Dev-only; hidden in production builds) */}
                {allowSimulation && (
                  <div
                    data-testid="node-state-simulation-controls"
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '8px',
                      marginBottom: '16px',
                      padding: '8px 12px',
                      backgroundColor: 'var(--color-bg-surface)',
                      borderRadius: 'var(--radius-md)',
                      border: '1px solid var(--color-border-subtle)',
                      fontSize: '0.8125rem',
                    }}
                  >
                    <span style={{ fontWeight: 600, color: 'var(--color-text-muted)' }}>화면 상태 시뮬레이션 (개발용 모의):</span>
                    {(
                      [
                        { key: 'normal', label: '정상 관측' },
                        { key: 'loading', label: '로딩 중 (Skeleton)' },
                        { key: 'empty', label: '빈 상태 (Empty)' },
                        { key: 'error', label: '오류 (RFC 9457)' },
                        { key: 'forbidden', label: '권한 부족 (403)' },
                      ] as const
                    ).map(({ key, label }) => (
                      <button
                        key={key}
                        onClick={() => setNodeSimState(key)}
                        style={{
                          padding: '3px 8px',
                          borderRadius: 'var(--radius-sm)',
                          fontSize: '0.75rem',
                          cursor: 'pointer',
                          border: nodeSimState === key ? '1px solid var(--color-brand-primary-fg)' : '1px solid var(--color-border-strong)',
                          backgroundColor: nodeSimState === key ? 'var(--color-brand-primary-bg)' : 'var(--color-bg-subtle)',
                          color: nodeSimState === key ? 'var(--color-brand-primary-fg)' : 'var(--color-text-secondary)',
                        }}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                )}

                <NodeList
                  nodesCurrent={connection !== null}
                  projectId={projectId}
                  nodes={(!allowSimulation || nodeSimState === 'normal') ? nodes : []}
                  isLoading={(allowSimulation && nodeSimState === 'loading') || nodesState === 'loading'}
                  isForbidden={(allowSimulation && nodeSimState === 'forbidden') || (!!nodeError && nodeFailure === 'forbidden')}
                  error={
                    allowSimulation && nodeSimState === 'error'
                      ? {
                          type: 'about:blank',
                          title: 'Node Registry 통신 실패',
                          status: 503,
                          detail: '백엔드 노드 레지스트리 서비스 응답이 지연되고 있습니다. 잠시 후 재시도하십시오.',
                          code: 'RES-0001',
                          category: 'RES',
                          retryable: true,
                          traceId: '0123456789abcdef0123456789abcdef',
                          causeRef: null,
                          evidenceId: null,
                        }
                      : nodeError
                      ? {
                          type: 'about:blank',
                          title: '노드 레지스트리 조회 실패',
                          status: 500,
                          detail: nodeError,
                          code: 'RES-0001',
                          category: 'RES',
                          retryable: true,
                          traceId: 'err-fetch-nodes',
                          causeRef: null,
                          evidenceId: null,
                        }
                      : null
                  }
                  onRefresh={() => {
                    setNodeSimState('normal');
                    fetchNodes();
                  }}
                  onSelectNode={(id) => setSelectedNodeId(id)}
                  onOpenStudio={(nodeId) => handleOpenStudio({ step: 2, nodeId })}
                />
              </div>
            )}
          </div>
        )}

        {/* Tab 2.1: Virtual Fabric & Control Plane Explorer (CX-01) */}
        {activeTab === 'fabric' && (
          <ResourceExplorer
            nodes={nodes}
            nodesState={nodesState}
            nodesError={nodeError}
            nodesFailure={nodeFailure}
            onRetryNodes={handleManualRetryNodes}
            tenantId={currentUser?.tenantId}
            projectId={projectId}
            runId={runs[0]?.id}
            lastFetchedAt={lastNodesFetchedAt}
            onSelectNode={(id) => {
              setSelectedNodeId(id);
              setActiveTab('nodes');
            }}
            onOpenTerminal={() => {
              setActiveTab('terminal');
            }}
            trust={clusterTrust}
          />
        )}

        {/* Tab 2.5: Workspaces (S03-FE) */}
        {activeTab === 'workspaces' && (
          <div>
            {workspaceError && (
              <div
                role="alert"
                data-testid="workspace-error-banner"
                style={{
                  padding: '12px 16px',
                  backgroundColor: 'var(--color-risk-l3-bg)',
                  border: '1px solid var(--color-risk-l3-border)',
                  borderRadius: 'var(--radius-md)',
                  color: 'var(--color-risk-l3-text)',
                  fontSize: '0.875rem',
                  marginBottom: '16px',
                }}
              >
                ⚠️ {workspaceError}
              </div>
            )}
            {selectedWorkspaceId && executionResult ? (
              <ExecutionResultView
                result={executionResult}
                onBack={() => setSelectedWorkspaceId(null)}
                onViewEvidence={(evidenceId) => {
                  setActiveTab('runs');
                  setEvidenceRunId(evidenceId);
                }}
              />
            ) : (
              <WorkspaceList
                workspaces={workspaces}
                nodes={nodes}
                isLoading={workspacesState === 'loading'}
                onCreateWorkspace={() => setIsCreateModalOpen(true)}
                onOpenStudio={(wspId) => handleOpenStudio({ step: 1, workspaceId: wspId })}
                retryingWorkspaceId={retryingWorkspaceId}
                retryErrorByWorkspace={workspaceRetryErrors}
                onRetryReady={async (wspId, idempotencyKey) => {
                  const currentSession = sessionRef.current;
                  const currentScope = scopeRef.current;
                  setRetryingWorkspaceId(wspId);
                  setWorkspaceRetryErrors((prev) => {
                    const next = { ...prev };
                    delete next[wspId];
                    return next;
                  });
                  try {
                    await setWorkspaceReady(wspId, { idempotencyKey });
                    if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
                      return;
                    }
                    await fetchWorkspaces(false);
                  } catch (err) {
                    if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
                      return;
                    }
                    const msg = formatProjectWorkspaceProblem(err, 'Workspace 준비 완료 전환 실패');
                    setWorkspaceRetryErrors((prev) => ({ ...prev, [wspId]: msg }));
                    throw err;
                  } finally {
                    if (sessionRef.current === currentSession && scopeRef.current === currentScope) {
                      setRetryingWorkspaceId((prev) => (prev === wspId ? null : prev));
                    }
                  }
                }}
              />
            )}

            <WorkspaceCreateModal
              projectId={projectId}
              isOpen={isCreateModalOpen}
              onClose={() => setIsCreateModalOpen(false)}
              onCreate={async (newWsp) => {
                const currentSession = sessionRef.current;
                const currentScope = scopeRef.current;
                try {
                  const created = await createProjectWorkspace(projectId, newWsp.name, {
                    idempotencyKey: newWsp.idempotencyKey,
                  });
                  if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
                    return;
                  }
                  await fetchWorkspaces();
                  if (sessionRef.current === currentSession && scopeRef.current === currentScope) {
                    setSelectedWorkspaceId(created.workspaceId);
                  }
                } catch (err: any) {
                  if (sessionRef.current !== currentSession || scopeRef.current !== currentScope) {
                    return;
                  }
                  const msg = formatProjectWorkspaceProblem(err, 'Workspace 생성 실패');
                  setWorkspaceError(msg);
                  throw new Error(msg, { cause: err });
                }
              }}
            />
          </div>
        )}

        {activeTab === 'files' && (projectId
          ? <InvFileExplorer key={projectId} projectId={projectId} runId={runs[0]?.id} />
          : <p role="status">프로젝트를 선택하면 파일을 볼 수 있습니다.</p>)}

        {/* Tab 2.5: Development Workspace Editor (S06-FE) */}
        {activeTab === 'editor' && (projectId
          ? <ConnectedWorkspaceEditor runId={selectedRunId || undefined}
              workspaceId={selectedWorkspaceId || ''}
              projectId={projectId}
            />
          : <p role="status">프로젝트를 선택하면 실행의 체크아웃을 열어 편집할 수 있습니다.</p>)}

        {/* Tab 2.7: Resource Placement Simulator (S05-FE) */}
        {activeTab === 'placement' && (
          <PlacementSimulator nodes={nodes} />
        )}

        {/* Tab 2.8: Distributed Recovery & Resilience (S07-FE · Dev-only simulation) */}
        {allowSimulation && activeTab === 'recovery' && (
          <DistributedRecoveryView nodes={nodes} />
        )}

        {/* Tab 2.9: Admin Security & Audit Console (S08-FE) */}
        {activeTab === 'admin' && (
          <AdminSecurityConsole nodes={nodes} nodesCurrent={connection !== null} onRefreshNodes={handleManualRetryNodes} currentUser={currentUser} />
        )}

        {/* Tab 2.10: Natural Language Requester & Bounded Agent (S09-FE · Dev-only simulation) */}
        {allowSimulation && activeTab === 'agent' && (
          <NaturalLanguageRunView />
        )}

        {/* Tab 2.11: Model Lineage & Multi-LLM Conformance (S10-FE) */}
        {activeTab === 'mlops' && (
          <ModelLineageView
            projectId={projectId}
            runs={runs}
            currentUser={currentUser}
            canRequest={projects.find((p) => p.id === projectId)?.canRequest === true}
            canApprove={projects.find((p) => p.id === projectId)?.canApprove === true}
            allowDevSimulation={allowSimulation}
          />
        )}

        {/* Tab 2.12: Release Candidate & Web Rollback (S11-FE · Dev-only simulation) */}
        {allowSimulation && activeTab === 'release' && (
          <ReleaseCandidateView />
        )}

        {/* Tab 2.13: Intranet HTTPS Deployment & Operator Training (S12-FE) */}
        {activeTab === 'deployment' && (
          <IntranetDeploymentView clusterNodes={nodes} currentUser={currentUser} allowDevSimulation={allowSimulation} />
        )}

        {/* Tab 3: Runs & Evidence */}
        {activeTab === 'runs' && (
          <div>
            {evidenceRunId ? (
              <EvidenceViewer runId={evidenceRunId} projectId={projectId} onBack={() => setEvidenceRunId(null)} />
            ) : selectedRun ? (
              <RunDetail
                run={selectedRun}
                nodes={nodes}
                onBack={() => setSelectedRunId(null)}
                onNavigateEvidence={(id) => setEvidenceRunId(id)}
                onNavigateApproval={() => setActiveTab('approvals')}
                onNavigateRun={(id) => setSelectedRunId(id)}
                onCancelRun={handleCancelRun}
                onRefreshRun={handleManualRetryRuns}
                onOpenStudio={(runId) => handleOpenStudio({ step: 4, runId })}
                onOpenEditor={() => { setSelectedWorkspaceId(null); setActiveTab('editor'); }}
              />
            ) : (
              <RunList
                runs={runs}
                isLoading={runsState === 'loading'}
                onSelectRun={(id) => setSelectedRunId(id)}
                onCreateRun={() => handleOpenStudio({ step: 3 })}
                runsState={runsState}
                runError={runError}
                runFailure={runFailure}
                lastFetchedAt={lastRunsFetchedAt}
                onRefresh={handleManualRetryRuns}
              />
            )}
          </div>
        )}

        {/* Tab 4: Approvals (S04-FE) */}
        {activeTab === 'approvals' && (
          <ApprovalCenter
            key={`${currentUser?.tenantId}:${currentUser?.id}:${projectId}`}
            approvals={approvals}
            currentUserId={currentUser?.id ?? ''}
            onApprove={handleApprove}
            onReject={handleReject}
            approvalsState={approvalsState}
            approvalError={approvalError}
            approvalFailure={approvalFailure}
            lastFetchedAt={lastApprovalsFetchedAt}
            onRefresh={handleManualRetryApprovals}
          />
        )}

        {/* Tab 5: Terminal */}
        {activeTab === 'terminal' && (() => {
          const currentWorkspace = workspaces.find((w) => w.id === selectedWorkspaceId)
            || workspaces.find((w) => w.id === terminalWorkspaceId) || workspaces[0];
          return (
            <div>
              <div style={{ marginBottom: '20px' }}>
                <h2 style={{ fontSize: '1.25rem', fontWeight: 600 }}>격리 웹 터미널</h2>
                <p style={{ fontSize: '0.875rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
                  30초 1회용 티켓으로 인증된 PTY 양방향 터미널 세션입니다. (접근성 대체 텍스트 뷰 지원)
                </p>
              </div>

              {!currentWorkspace ? (
                <div
                  id="terminal-no-workspace-notice"
                  role="alert"
                  data-testid="terminal-no-workspace-notice"
                  style={{
                    padding: '16px',
                    backgroundColor: 'var(--color-bg-surface)',
                    border: '1px solid var(--color-border-subtle)',
                    borderRadius: '6px',
                    color: 'var(--color-text-muted)',
                    lineHeight: '1.4',
                  }}
                >
                  <div>⚠️ 등록되거나 선택된 워크스페이스가 없습니다. 터미널 세션을 시작할 수 없습니다. (유효 워크스페이스 필요)</div>
                  <div style={{ marginTop: '4px', fontSize: '0.75rem', color: 'var(--color-status-degraded)' }}>
                    👉 <strong>[사용자 조치 필요]</strong>: 상단 작업 공간 메뉴에서 워크스페이스를 선택하거나 새로 생성하십시오.
                  </div>
                </div>
              ) : (
                <>
                  <div style={{ marginBottom: '16px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <label htmlFor="app-terminal-run-select" style={{ fontSize: '0.875rem', color: 'var(--color-text-muted)' }}>
                      승인 실행(Run):
                    </label>
                    <select
                      id="app-terminal-run-select"
                      data-testid="app-terminal-run-select"
                      value={selectedRunId || ''}
                      onChange={(e) => setSelectedRunId(e.target.value || null)}
                      style={{
                        padding: '4px 8px',
                        borderRadius: '4px',
                        backgroundColor: 'var(--color-bg-surface)',
                        color: 'var(--color-text-primary)',
                        border: '1px solid var(--color-border-subtle)',
                        fontSize: '0.875rem',
                      }}
                    >
                      <option value="">-- 승인 실행 선택 안 함 (대기 상태) --</option>
                      {runs.map((r) => (
                        <option key={r.id} value={r.id}>
                          {r.id} ({r.state})
                        </option>
                      ))}
                    </select>
                  </div>
                  <RunTerminal
                    projectId={projectId}
                    workspaceId={currentWorkspace.id}
                    runId={selectedRunId}
                  />
                </>
              )}
            </div>
          );
        })()}

        {/* Tab 6: Login */}
        {activeTab === 'login' && (
          <Login
            standalone={false}
            initialError={authError}
            onLoginSuccess={(user) => {
              setAuthError(null);
              setCurrentUser(user);
              setActiveTab('dashboard');
            }}
          />
        )}
      </main>

      <footer
        style={{
          padding: '16px 24px',
          borderTop: '1px solid var(--color-border-subtle)',
          textAlign: 'center',
          fontSize: '0.75rem',
          color: 'var(--color-text-muted)',
          backgroundColor: 'var(--color-bg-surface)',
        }}
      >
        SaintVision-Invion Intranet Web Portal · Owned by Gemini (Antigravity) · Strict Governance L0~L3
      </footer>
    </div>
    </>
  );
};
