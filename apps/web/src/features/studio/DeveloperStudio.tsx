import { mayEdit, takeStudio, trackStudio, waitingFor } from '@/features/editor/expiryDrafts';
import { useApprovalModeUnread, useSingleOperatorMode } from '@/shared/api/approvalMode';
import { SINGLE_OPERATOR_LABEL, singleOperatorFacts } from '@/shared/api/singleOperator';
import { ResumeProgress } from '@/features/runs/ResumeProgress';
import { ResumeSource } from '@/features/runs/ResumeSource';
import { workspaceProblem } from '@/shared/api/workspaceProblem';
import type { ReviewedAction } from '@/shared/api/approvalReview';
import { fetchProjectWorkspaces, type ProjectWorkspace } from '@/shared/api/projectObservation';
import React, { useState, useEffect, useRef } from 'react';
import {
  NodeItem,
  RunItem,
  ProjectItem,
  NodeStopReceiptView,
  PlacementRequirement,
  ApprovalItem,
  WorkspaceReadiness,
  RunResultView,
  RunArtifactList,
} from '@/contracts/types';
import {
  ControlRunDetail,
  observedRun,
} from '@/contracts/kernel-observation';
import { Button } from '@/shared/ui/Button';
import { useModalA11y } from '@/shared/ui/useModalA11y';
import { RiskBadge } from '@/shared/ui/RiskBadge';
import { apiClient, getAuthToken, isRouteNotFoundError } from '@/shared/api/client';
import { cancelKernelRun, cancelProblem } from '@/shared/api/kernelMutations';
import { measured, nodePlacement, nodePlacementText, placementStopReason } from '@/shared/api/nodeObservation';
import { evaluatePlacement } from '@/features/placement/placementEngine';
import { computeDiff } from '@/features/editor/diffEngine';
import { downloadAndVerifyArtifact, fetchRunArtifacts } from '@/shared/api/runArtifactObservation';
import { LongRunTimeoutField } from './LongRunTimeoutField';
import { RunTerminal } from '../terminal/RunTerminal';
import { StartBlockReasons } from './StartBlockReasons';
import { TimeLimitNotice } from '../runs/TimeLimitNotice';
import { START_ALREADY_ACCEPTED, startAccepted, startRefusal, type StartRefusal } from './startRefusal';
import { awaitsReceipt, readStopReceipt, stopConfirmation, stopReceiptText } from '../runs/stopReceipt';
import { StopConfirmationBadge, StopConfirmationNote } from '../runs/StopConfirmationBadge';
import { beforeExecutionReason } from '../runs/beforeExecution';
import { LongRunStatusPanel } from '../runs/LongRunStatusPanel';
import { RunWaitNotice } from '../runs/RunWaitNotice';
import { endedByTimeLimit, LongRunTimeoutLimits, parseLongRunTimeout } from '../runs/longRunObservation';
import {
  createWorkspaceStartOperation,
  enqueueWorkspaceStart,
  fetchWorkspaceStart,
  programFor,
  startSizes,
  terminalSupport,
  validateFilePath,
  submitWorkspaceStart,
} from '@/shared/api/workspaceStart';
import { forgetStartIds, recallStartIds, rememberStartIds } from '@/shared/api/startRequestIds';
import type {
  WorkspaceStartReadiness,
  WorkspaceStartView,
} from '../../../../../packages/contracts-ts/src';
import {
  createWorkspaceResumeOperation,
  submitWorkspaceResume,
  isSameResume,
  type WorkspaceResumeOperation,
} from '@/shared/api/workspaceResume';

export interface DeveloperStudioProps {
  project: ProjectItem;
  nodes: NodeItem[];
  /** False while the Node list has not been read, or its last read failed. */
  nodesRead?: boolean;
  runs: RunItem[];
  approvals?: ApprovalItem[];
  currentUser?: { id: string; name: string; role: string; tenantId?: string } | null;
  initialStep?: 1 | 2 | 3 | 4;
  initialNodeId?: string | null;
  initialWorkspaceId?: string | null;
  initialRunId?: string | null;
  onNavigateTab?: (tab: string, entityId?: string) => void;
  onRefreshRuns?: () => void;
  /** The Run prepared here is the one to show when the person comes back to this screen. */
  onRunPrepared?: (runId: string) => void;
  onApprove?: (approvalId: string, nonce: string, shown?: ReviewedAction) => Promise<void>;
  onReject?: (approvalId: string, reason: string) => Promise<void>;
}

interface StudioFile { path: string; name: string; content: string }

export const DeveloperStudio: React.FC<DeveloperStudioProps> = ({
  project,
  nodes,
  nodesRead = false,
  runs,
  approvals = [],
  currentUser,
  initialStep = 1,
  initialNodeId = null,
  initialWorkspaceId = null,
  initialRunId = null,
  onNavigateTab,
  onRefreshRuns,
  onRunPrepared,
  onReject,
}) => {
  // Stepper state (1: Project & Workspace -> 2: Resources & Placement -> 3: Code & Execution -> 4: Results & Receipts)
  const [currentStep, setCurrentStep] = useState<1 | 2 | 3 | 4>(initialStep);

  // Step 1: Projects & Workspaces
  const projects = React.useMemo(() => [project], [project]);
  const selectedProjectId = project.id;
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);
  const [workspaces, setWorkspaces] = useState<ProjectWorkspace[]>([]);
  const [selectedWorkspaceId, setSelectedWorkspaceId] = useState<string>(initialWorkspaceId || '');
  const [readiness, setReadiness] = useState<WorkspaceReadiness | null>(null);
  const [isLoadingReadiness, setIsLoadingReadiness] = useState<boolean>(false);
  const [readinessError, setReadinessError] = useState<string | null>(null);

  // Step 2: Placement & Resources
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(initialNodeId);
  const [reqCores, setReqCores] = useState<number>(4);
  const [reqMemoryGb, setReqMemoryGb] = useState<number>(8);
  const [requiresGpu, setRequiresGpu] = useState<boolean>(false);
  const [preferredOs, setPreferredOs] = useState<'windows' | 'linux' | undefined>(undefined);
  const [fencedNodes] = useState<Set<string>>(new Set());

  // Step 3: Code Editor & Execution
  const [files, setFiles] = useState<StudioFile[]>([]);
  const [activeFilePath, setActiveFilePath] = useState<string | null>(null);
  const [baseContents, setBaseContents] = useState<Record<string, string>>({});
  const [outputFiles, setOutputFiles] = useState<{ runId: string; paths: string[] } | null>(null);
  const [newFilePath, setNewFilePath] = useState('');
  const [fileError, setFileError] = useState<string | null>(null);
  const [editorMode, setEditorMode] = useState<'edit' | 'diff'>('edit');
  const [runObjective, setRunObjective] = useState('');
  const [longRunTimeout, setLongRunTimeout] = useState('');
  const [timeLimitRunId, setTimeLimitRunId] = useState<string | null>(null);
  const [startReadiness, setStartReadiness] = useState<WorkspaceStartReadiness | null>(null);
  const singleMode = useSingleOperatorMode();
  const modeUnread = useApprovalModeUnread();
  const startsWithOne = startReadiness?.approvalMode ? startReadiness.approvalMode === 'single-operator' : singleMode;
  const [startReadinessError, setStartReadinessError] = useState<string | null>(null);
  const [isCheckingStart, setIsCheckingStart] = useState(false);
  const [preparedStart, setPreparedStart] = useState<WorkspaceStartView | null>(null);
  // Why the start of the shown Run is not known. Null while it is being read.
  const [startUnread, setStartUnread] = useState<{ reason: string; retry: boolean } | null>(null);
  const [startReads, setStartReads] = useState(0);
  const startRead = useRef(0);
  const [isEnqueueingStart, setIsEnqueueingStart] = useState(false);
  const [withTerminal, setWithTerminal] = useState(false);
  const terminal = terminalSupport(startReadiness?.profile);
  const [lostDraft, setLostDraft] = useState(false);
  const [restored, setRestored] = useState(false);
  const [submitted, setSubmitted] = useState<{files: StudioFile[]; objective: string} | null>(null);
  React.useLayoutEffect(() => {
    if (!selectedWorkspaceId || (!files.length && !newFilePath && !runObjective)) return;
    if (submitted?.files === files && submitted.objective === runObjective && !newFilePath) return;
    return trackStudio({ project: selectedProjectId, workspace: selectedWorkspaceId, files,
      active: activeFilePath, path: newFilePath, objective: runObjective, base: baseContents });
  }, [files, activeFilePath, newFilePath, runObjective, baseContents, selectedProjectId, selectedWorkspaceId, submitted]);

  const discardStudio = () => {
    setFiles([]); setActiveFilePath(null); setNewFilePath(''); setBaseContents({});
    setRunObjective(''); setRestored(false); setSubmitted(null);
  };
  // Only a Workspace the person opened or picked; one taken over from the Run is not a choice.
  const workspaceChosen = useRef(Boolean(initialWorkspaceId));
  const selectWorkspace = (id: string) => {
    if (id !== selectedWorkspaceId) {
      if ((files.length || newFilePath || runObjective) &&
          !window.confirm('다른 작업공간을 선택하면 이 편집 내용은 사라집니다. 버리고 전환할까요?')) return;
      discardStudio();
    }
    workspaceChosen.current = true;
    setSelectedWorkspaceId(id);
    // Nothing changes when the Workspace of the Run was already taken over, so ask the server again here.
    if (id === selectedWorkspaceId) void loadStartReadiness();
  };
  const startReadinessRequest = useRef(0);
  const resumeOperationRef = useRef<WorkspaceResumeOperation | null>(null);
  const [isExecuting, setIsExecuting] = useState(false);
  const [dispatchError, setDispatchError] = useState<string | null>(null);
  // Shown beside the start button of step 4; dispatchError belongs to the prepare button of step 3.
  const [startError, setStartError] = useState<StartRefusal | null>(null);
  const [isDownloadingArtifact, setIsDownloadingArtifact] = useState(false);

  // Step 4: Active Run, Live Logs, Cancellation, Receipts & Artifacts
  const [activeRunId, setActiveRunId] = useState<string | null>(initialRunId || (runs[0]?.id ?? null));
  const shownRunId = useRef(activeRunId);
  useEffect(() => {
    shownRunId.current = activeRunId;
    setReclaimNotice(null); // It spoke of the Run shown before.
  }, [activeRunId]);
  const [liveRun, setLiveRun] = useState<RunItem | null>(() => {
    const targetId = initialRunId || runs[0]?.id;
    return targetId ? runs.find((r) => r.id === targetId) || null : null;
  });
  const [artifactData, setArtifactData] = useState<{
    runId: string;
    projectId?: string;
    workspaceId?: string;
    entrypoint?: string;
    state?: string;
    stateUpdatedAt?: string;
    completedAt?: string | null;
    outputHash?: string;
    outputSizeBytes?: number;
    verifiedEvidenceId?: string;
    exitCode?: number | null;
    exportedAt?: string | null;
    fallbackUsed?: boolean;
  } | null>(null);
  // The last result read for the active Run. Its stop receipt stands even when there is no output file.
  const [runResult, setRunResult] = useState<RunResultView | null>(null);
  const [isLoadingArtifact, setIsLoadingArtifact] = useState<boolean>(false);
  const [artifactError, setArtifactError] = useState<string | null>(null);
  const [showArtifactInspector, setShowArtifactInspector] = useState<boolean>(false);
  const [logs, setLogs] = useState<Array<{ timestamp: string; level: 'INFO' | 'WARN' | 'ERROR' | 'SUCCESS'; message: string }>>([
  ]);
  const [autoScroll, setAutoScroll] = useState(true);
  const [showCancelModal, setShowCancelModal] = useState(false);
  const [isCancelling, setIsCancelling] = useState(false);
  const [receiptModalOpen, setReceiptModalOpen] = useState(false);
  const [selectedReceipt, setSelectedReceipt] = useState<NodeStopReceiptView | null>(null);

  const { containerRef: cancelModalRef, handleKeyDown: handleCancelKeyDown } = useModalA11y({
    isOpen: showCancelModal,
    onClose: () => setShowCancelModal(false),
  });

  const { containerRef: receiptModalRef, handleKeyDown: handleReceiptKeyDown } = useModalA11y({
    isOpen: receiptModalOpen && Boolean(selectedReceipt),
    onClose: () => setReceiptModalOpen(false),
  });

  const [isLoadingReceipt, setIsLoadingReceipt] = useState(false);
  const [reclaimNotice, setReclaimNotice] = useState<{ type: 'success' | 'info' | 'error'; message: string } | null>(null);
  const [studioActionNotice, setStudioActionNotice] = useState<{
    type: 'error' | 'status' | 'info';
    message: string;
  } | null>(null);
  const logContainerRef = useRef<HTMLDivElement>(null);

  // Load Projects and Workspaces from API
  useEffect(() => {
    let mounted = true;
    const prjId = selectedProjectId;
    fetchProjectWorkspaces(prjId)
      .then((res) => {
        if (mounted) {
          setWorkspaces(res);
        }
      })
      .catch(() => { if (mounted) setWorkspaceError('Workspace 목록을 확인하지 못했습니다.'); });

    return () => {
      mounted = false;
    };
  }, []);

  // Fetch Execution Readiness (7-preconditions check: ADR-063 & execution_readiness.py)
  useEffect(() => {
    if (!selectedWorkspaceId) return;
    let mounted = true;
    setReadiness(null);
    setIsLoadingReadiness(true);
    setReadinessError(null);
    apiClient<WorkspaceReadiness>(`/v1/workspaces/${selectedWorkspaceId}/execution-readiness`)
      .then((res) => {
        if (mounted) {
          setReadiness(res);
          setReadinessError(null);
          setIsLoadingReadiness(false);
        }
      })
      .catch((err) => {
        if (mounted) {
          console.warn('Execution readiness fetch failed:', err);
          setReadiness(null);
          setReadinessError(err?.message || '사전 준비 상태 검증 API 조회 실패');
          setIsLoadingReadiness(false);
        }
      });

    return () => {
      mounted = false;
    };
  }, [selectedWorkspaceId, selectedProjectId, projects]);

  // Follow a Run opened from elsewhere once. The list is read again every few seconds,
  // and by then the person may be at another step or on a Run prepared here.
  useEffect(() => {
    if (!initialRunId) return;
    setActiveRunId(initialRunId);
    setCurrentStep(4);
  }, [initialRunId]);

  // Runs may arrive after the screen opened
  useEffect(() => {
    if (!initialRunId && !activeRunId && runs.length > 0 && runs[0].id) {
      setActiveRunId(runs[0].id);
    }
  }, [initialRunId, runs, activeRunId]);

  // Update selected node if initialNodeId changes
  useEffect(() => {
    if (initialNodeId) {
      setSelectedNodeId(initialNodeId);
      setCurrentStep(2);
    }
  }, [initialNodeId]);


  // Scroll logs to bottom
  useEffect(() => {
    if (autoScroll && logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight;
    }
  }, [logs, autoScroll]);

  // Manual & Polling Active Run Refresh
  const refreshActiveRun = async () => {
    if (!activeRunId) return;
    const prjId = selectedProjectId;
    try {
      const data = await apiClient<ControlRunDetail>(`/v1/projects/${prjId}/runs/${activeRunId}`);
      if (data && data.runId && shownRunId.current === activeRunId) {
        setLiveRun(observedRun(data));
      }
    } catch (err) {
      console.warn('Failed to refresh active run:', err);
    }
  };

  // Active Run live polling effect (ADR-040/041/044)
  useEffect(() => {
    if (!activeRunId) return;
    let mounted = true;
    const prjId = selectedProjectId;

    const poll = async () => {
      try {
        const data = await apiClient<ControlRunDetail>(`/v1/projects/${prjId}/runs/${activeRunId}`);
        if (mounted && data && data.runId) {
          setLiveRun(observedRun(data));
        }
      } catch (err) {
        console.warn('Active run poll failed:', err);
      }
    };

    poll();

    // Poll periodically while on Step 4
    const interval = setInterval(() => {
      if (currentStep === 4) {
        poll();
      }
    }, 2500);

    return () => {
      mounted = false;
      clearInterval(interval);
    };
  }, [activeRunId, currentStep]);

  // Fetch Output Artifact & Verified Evidence when run finishes or activeRunId updates
  useEffect(() => {
    if (!activeRunId) {
      setArtifactData(null);
      return;
    }
    let mounted = true;
    setIsLoadingArtifact(true);

    if (!selectedProjectId) {
      setIsLoadingArtifact(false);
      setArtifactData(null);
      setArtifactError('선택된 프로젝트 식별자가 없어 실행 결과 아티팩트를 조회할 수 없습니다.');
      return;
    }
    const prjId = selectedProjectId;
    setArtifactError(null);
    apiClient<RunResultView>(`/v1/projects/${prjId}/runs/${activeRunId}/result`)
      .then((res) => {
        if (!mounted) return;
        setTimeLimitRunId(res && endedByTimeLimit(res) ? activeRunId : null);
        setRunResult(res ?? null);
        if (res && res.output) {
          setArtifactData({
            runId: res.runId,
            stateUpdatedAt: res.stateUpdatedAt,
            completedAt: res.completedAt,
            outputHash: res.output.sha256,
            outputSizeBytes: res.output.sizeBytes,
            verifiedEvidenceId: res.evidence?.evidenceId || undefined,
            exitCode: res.stopReceipt?.exitCode ?? null,
            exportedAt: res.completedAt || undefined,
            fallbackUsed: false,
          });
        } else {
          // 2xx response but no output field -> output not generated; strictly NO fallback to /artifacts
          setArtifactData(null);
        }
      })
      .catch((err) => {
        if (!mounted) return;
        if (isRouteNotFoundError(err)) {
          // Route Not Found (404) -> Fall back to legacy /artifacts endpoint
          apiClient<RunArtifactList>(`/v1/projects/${prjId}/runs/${activeRunId}/artifacts`)
            .then((data) => {
              if (mounted && data) {
                setArtifactData({
                  runId: data.runId,
                  completedAt: data.completedAt,
                  outputHash: data.artifacts?.[0]?.checksumSha256,
                  outputSizeBytes: data.artifacts?.[0]?.byteSize,
                  verifiedEvidenceId: data.artifacts?.[0]?.evidenceId,
                  exportedAt: data.completedAt || undefined,
                  fallbackUsed: true,
                });
              }
            })
            .catch((fallbackErr) => {
              if (mounted) {
                setArtifactData(null);
                setArtifactError(fallbackErr?.message || '산출물 목록 조회 실패');
              }
            });
        } else {
          // Non-404 error (401, 403, 500, network error, parse error) -> DO NOT mask with fallback, report honestly!
          setArtifactData(null);
          const errorMsg = err?.problem?.detail || err?.message || `ResultView 조회 실패 (${err?.problem?.status || err?.status || '오류'})`;
          setArtifactError(errorMsg);
          setLogs((prev) => [
            ...prev,
            {
              timestamp: new Date().toLocaleTimeString(),
              level: 'ERROR',
              message: `[ResultView] 조회 실패: ${errorMsg}`,
            },
          ]);
        }
      })
      .finally(() => {
        if (mounted) {
          setIsLoadingArtifact(false);
        }
      });

    return () => {
      mounted = false;
    };
  }, [activeRunId, liveRun?.state]);

  const shownResult = runResult?.runId === activeRunId ? runResult : null;
  const stopReceipt = shownResult?.stopReceipt ?? null;
  const resultFinished = !!shownResult && ['succeeded', 'failed', 'cancelled'].includes(shownResult.state);

  // The Node's stop receipt follows the end of the Run, and contact with the Node changes without a new
  // state, so the result is read again until nothing more can arrive.
  const resultOpen = !!shownResult && awaitsReceipt(shownResult);
  useEffect(() => {
    if (!resultOpen || currentStep !== 4 || !activeRunId || !selectedProjectId) return;
    let mounted = true;
    let reading = false;
    const interval = setInterval(async () => {
      if (reading) return;
      reading = true;
      try {
        const res = await apiClient<RunResultView>(`/v1/projects/${selectedProjectId}/runs/${activeRunId}/result`);
        if (mounted && res?.runId === activeRunId) setRunResult(res);
      } catch (err) {
        console.warn('Run result poll failed:', err);
        // Why a start waits is only true for the moment it was read.
        if (mounted) setRunResult((last) => (last?.waiting ? { ...last, waiting: undefined } : last));
      } finally {
        reading = false;
      }
    }, 5000);
    return () => { mounted = false; clearInterval(interval); };
  }, [resultOpen, currentStep, activeRunId, selectedProjectId]);

  // A receipt opened or read for one Run never describes the next one.
  useEffect(() => {
    setStartError(null);
    setRunResult(null);
    setSelectedReceipt(null);
    setReceiptModalOpen(false);
  }, [activeRunId]);

  // Sizes: only what the server's start profile accepts, once it is known.
  const sizes = startSizes(startReadiness?.profile);
  const cores = Math.min(reqCores, sizes.cores[sizes.cores.length - 1]);
  const memoryGib = Math.min(reqMemoryGb, sizes.memoryGib[sizes.memoryGib.length - 1]);

  // Placement calculation for Step 2
  const placementReq: PlacementRequirement = {
    requiredCores: cores,
    requiredMemoryBytes: Math.round(memoryGib * 1024 ** 3),
    requiresGpu,
    preferredOs,
    dataLocalityNodeId: selectedNodeId || undefined,
  };
  const placementResult = evaluatePlacement(nodes, placementReq, fencedNodes);

  // Active file for Step 3
  const allowedPrograms = startReadiness?.profile.commands;
  const activeFile: StudioFile | undefined = files.find((f) => f.path === activeFilePath)
    || (allowedPrograms && files.find((f) => programFor(allowedPrograms, f.path)))
    || files[0];
  const programMissing = Boolean(activeFile && allowedPrograms && !programFor(allowedPrograms, activeFile.path));
  const activeDiff = computeDiff(activeFile?.path ?? '', activeFile ? baseContents[activeFile.path] : '', activeFile?.content ?? '');

  const addFile = (path: string, content: string) => {
    try {
      validateFilePath(path);
    } catch (error: any) {
      setFileError(error.message);
      return false;
    }
    if (files.some((file) => file.path === path)) {
      setFileError(`${path} 파일이 이미 있습니다. 먼저 빼거나 다른 경로를 쓰세요.`);
      return false;
    }
    setFiles((previous) => [...previous, { path, name: path.split('/').pop()!, content }]);
    setBaseContents((previous) => ({ ...previous, [path]: content }));
    setActiveFilePath(path);
    setFileError(null);
    return true;
  };

  const openLocalFile = async (file: File) => {
    try {
      addFile(file.name, new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()));
    } catch {
      setFileError(`${file.name} 파일을 UTF-8 글자로 읽지 못했습니다. 이 화면에서는 텍스트 파일만 보낼 수 있습니다.`);
    }
  };

  // Live run takes precedence over the asynchronously refreshed runs prop.
  const currentRun = (liveRun && liveRun.id === activeRunId ? liveRun : runs.find((r) => r.id === activeRunId)) || (activeRunId ? undefined : runs[0]);
  const canPrepareResume = !!activeRunId && currentRun?.id === activeRunId && currentRun.state === 'recovering';
  const boundNode = nodes.find((n) => n.id === (currentRun?.nodeId || selectedNodeId));
  const matchedApproval = approvals.find((a) => a.runId === (currentRun?.id || activeRunId));
  const currentPreparedStart = activeRunId && preparedStart?.run?.runId === activeRunId ? preparedStart : null;
  // The server's answer, never the selection: what belongs to a Run must not be labelled with another Workspace.
  const runWorkspaceId = currentPreparedStart?.workload?.workspaceId || null;
  const unsentEdits = Boolean(files.length || newFilePath || runObjective);
  // True in the one render between the server's answer and the selection: nothing is wrong then.
  const takingWorkspace = Boolean(runWorkspaceId && runWorkspaceId !== selectedWorkspaceId && !workspaceChosen.current && !unsentEdits);
  useEffect(() => {
    if (takingWorkspace) setSelectedWorkspaceId(runWorkspaceId!);
  }, [takingWorkspace, runWorkspaceId]);

  const loadStartReadiness = React.useCallback(async () => {
    const request = ++startReadinessRequest.current;
    if (!selectedWorkspaceId) return;
    setIsCheckingStart(true);
    try {
      const value = await apiClient<WorkspaceStartReadiness>(`/v1/projects/${encodeURIComponent(selectedProjectId)}/start-readiness?workspaceId=${encodeURIComponent(selectedWorkspaceId)}`);
      if (request !== startReadinessRequest.current) return;
      if (waitingFor(selectedProjectId, selectedWorkspaceId)) {
        const allowed = value.projectId === selectedProjectId && value.workspaceId === selectedWorkspaceId
          && await mayEdit(selectedProjectId);
        if (request !== startReadinessRequest.current) return;
        const draft = takeStudio(selectedProjectId, selectedWorkspaceId);
        if (draft && !allowed) setLostDraft(true);
        if (allowed && draft) {
          setFiles(draft.files); setActiveFilePath(draft.active); setNewFilePath(draft.path);
          setBaseContents(draft.base); setRunObjective(draft.objective); setRestored(true);
        }
      }
      setStartReadiness(value);
      if (!terminalSupport(value.profile).available) setWithTerminal(false);
      setStartReadinessError(null);
      setSelectedNodeId(value.profile.nodeId);
    } catch (error: any) {
      if (request !== startReadinessRequest.current) return;
      if ([403, 404].includes(error?.problem?.status) && takeStudio(selectedProjectId, selectedWorkspaceId)) setLostDraft(true);
      setStartReadiness(null);
      setStartReadinessError(error?.problem?.detail || error?.message || '실행 준비 상태를 확인하지 못했습니다.');
    } finally {
      if (request === startReadinessRequest.current) setIsCheckingStart(false);
    }
  }, [selectedProjectId, selectedWorkspaceId]);

  useEffect(() => {
    setStartReadiness(null);
    setWithTerminal(false);
    setStartReadinessError(null);
    setIsCheckingStart(false);
    void loadStartReadiness();
    return () => { startReadinessRequest.current += 1; };
  }, [loadStartReadiness]);

  // What was read beside a Run is older than its end: read it again on the way to the next one.
  const stepBefore = useRef(currentStep);
  useEffect(() => {
    const leftRun = stepBefore.current === 4 && currentStep !== 4;
    stepBefore.current = currentStep;
    if (leftRun) void loadStartReadiness();
  }, [currentStep, loadStartReadiness]);

  // Every read of the start goes through here. Only the last one, and only for the Run still shown, changes the screen.
  const readStart = async (): Promise<{ value?: WorkspaceStartView; error?: unknown; latest: boolean }> => {
    const runId = activeRunId!;
    // A request about a Run that is no longer shown must not take the turn of the read for the Run that is.
    const request = shownRunId.current === runId ? ++startRead.current : null;
    const latest = () => request === startRead.current && shownRunId.current === runId;
    try {
      const value = await fetchWorkspaceStart(selectedProjectId, runId);
      if (value?.run?.runId !== runId) throw new Error('run');
      if (latest()) { setPreparedStart(value); setStartUnread(null); }
      return { value, latest: latest() };
    } catch (error: any) {
      const status = error?.problem?.status;
      if (latest()) {
        setStartUnread(status === 404 ? { reason: '서버에 이 실행을 준비한 기록이 없어 터미널을 열 수 없습니다.', retry: false }
          : status === 403 ? { reason: '이 실행의 준비 기록을 볼 권한이 없어 터미널을 열 수 없습니다.', retry: false }
          : { reason: '이 실행의 작업공간과 터미널 정보를 읽지 못했습니다.', retry: true });
      }
      return { error, latest: latest() };
    }
  };

  useEffect(() => {
    setPreparedStart(null);
    setStartUnread(null);
    if (activeRunId && currentStep === 4) void readStart();
    return () => { startRead.current += 1; };
  }, [selectedProjectId, activeRunId, currentStep, startReads]);

  const refreshPreparedStart = async () => {
    const read = await readStart();
    if (read.value && read.latest) setLiveRun(observedRun(read.value.run));
    return read;
  };

  const longRunLimits: LongRunTimeoutLimits | undefined = startReadiness ? {
    maxTimeoutSeconds: startReadiness.profile.maxTimeoutSeconds,
    renewable: startReadiness.profile.renewable,
  } : undefined;
  const longRunTimeoutInvalid = Boolean(longRunLimits && !parseLongRunTimeout(longRunTimeout, longRunLimits).ok);

  const handleDispatchRun = async () => {
    setDispatchError(null);
    if (!startReadiness || !startReadiness.canPrepare) {
      setDispatchError(startReadinessError || '서버가 현재 실행 준비 요청을 허용하지 않습니다.');
      return;
    }
    if (!currentUser?.tenantId) {
      setDispatchError('인증 세션의 테넌트를 확인하지 못해 실행을 요청할 수 없습니다.');
      return;
    }
    const timeout = longRunTimeout.trim() === ''
      ? { ok: true as const }
      : startReadiness.blockedBy.includes('long_runs_closed')
      ? { ok: false as const, error: '운영자가 새 긴 작업 시작을 차단했습니다.' }
      : longRunLimits
      ? parseLongRunTimeout(longRunTimeout, longRunLimits)
      : { ok: false as const, error: '서버 실행 시간 한도를 확인하지 못해 시간을 변경할 수 없습니다.' };
    if (!timeout.ok) {
      setDispatchError(timeout.error);
      return;
    }
    // Whether the Node may execute is the server's answer (canPrepare, then start/prepare), not this node list's.

    if (!activeFile) {
      setDispatchError('실행할 파일을 먼저 만들거나 여세요.');
      return;
    }
    const owner = { tenantId: currentUser.tenantId, accountId: currentUser.id, projectId: selectedProjectId, workspaceId: selectedWorkspaceId };
    setIsExecuting(true);
    setLogs((previous) => [...previous, {
      timestamp: new Date().toLocaleTimeString(), level: 'INFO',
      message: `[Prepare] Run 생성과 불변 입력 준비를 요청합니다 (Workspace '${selectedWorkspaceId}').`,
    }]);
    try {
      const request = {
        readiness: startReadiness,
        terminal: withTerminal && terminal.available,
        tenantId: currentUser.tenantId!,
        objective: startReadiness.objectiveRequired ? runObjective : undefined,
        entrypoint: activeFile.path,
        files: files.map((file) => ({ path: file.path, content: file.content })),
        cpuMillis: Math.round(cores * 1000),
        memoryBytes: Math.round(memoryGib * 1024 ** 3),
        gpuCount: requiresGpu ? 1 : 0,
        timeoutSeconds: 'value' in timeout ? timeout.value : undefined,
      };
      const operation = await createWorkspaceStartOperation(request, recallStartIds(owner));
      rememberStartIds(owner, operation);
      const prepared = await submitWorkspaceStart(operation);
      forgetStartIds(owner);
      setSubmitted({ files, objective: runObjective });
      setRestored(false);
      setActiveRunId(prepared.run.runId);
      onRunPrepared?.(prepared.run.runId);
      setLiveRun(observedRun(prepared.run));
      setPreparedStart({
        startId: prepared.startId, workload: prepared.workload, run: prepared.run,
        approval: prepared.approval, frozenFiles: [],
      });
      onRefreshRuns?.();
      setLogs((previous) => [...previous, {
        timestamp: new Date().toLocaleTimeString(), level: 'SUCCESS',
        message: `[Prepared] Run '${prepared.run.runId}' 입력이 고정되었습니다. ${prepared.approval && singleOperatorFacts(prepared.approval) ? '운영자의' : '두 사람의'} 승인 전까지 실행되지 않습니다.`,
      }]);
      setCurrentStep(4);
    } catch (error: any) {
      const message = error?.problem?.detail || error?.detail || error?.message || '실행 준비 요청이 실패했습니다.';
      setDispatchError(message);
      // The Run of these IDs can no longer be prepared, so repeating them could never succeed.
      if (error?.problem?.code === 'GRAPH-0003') forgetStartIds(owner);
      setLogs((previous) => [...previous, {
        timestamp: new Date().toLocaleTimeString(), level: 'ERROR',
        message: `[Prepare Failed] ${message}. 새 Run이나 실행 성공을 추정하지 않습니다.`,
      }]);
      void loadStartReadiness();
    } finally {
      setIsExecuting(false);
    }
  };

  const handleEnqueueStart = async () => {
    if (!activeRunId) return;
    // The request goes on when another Run is opened meanwhile, but its answer is not written beside that Run.
    const shown = () => shownRunId.current === activeRunId;
    const alreadyAccepted = () => {
      if (shown()) setStudioActionNotice({ type: 'status', message: START_ALREADY_ACCEPTED });
      onRefreshRuns?.();
    };
    setIsEnqueueingStart(true);
    setStartError(null);
    try {
      const { value: current, error: unread } = await refreshPreparedStart();
      if (unread) throw unread;
      if (!current) throw new Error('준비된 실행을 찾지 못했습니다.');
      // An earlier request whose answer was lost may have been accepted; it is not sent again.
      if (startAccepted(current.run.state)) {
        alreadyAccepted();
        return;
      }
      const accepted = await enqueueWorkspaceStart(selectedProjectId, activeRunId, current);
      const run = await apiClient<ControlRunDetail>(
        `/v1/projects/${encodeURIComponent(selectedProjectId)}/runs/${encodeURIComponent(activeRunId)}`);
      if (shown()) {
        setLiveRun(observedRun(run));
        setStudioActionNotice({
          type: 'status',
          message: `서버가 시작 요청을 접수했습니다 (commandId: ${accepted.commandId}). 장비 시작과 종료는 실행 결과로 확인합니다.`,
        });
      }
      onRefreshRuns?.();
    } catch (error: any) {
      const refusal = startRefusal(error);
      if (refusal.outcomeUnknown) {
        // Ask the server what became of the request before telling the user anything.
        const { value: current } = await refreshPreparedStart();
        if (current && startAccepted(current.run.state)) {
          alreadyAccepted();
          return;
        }
      }
      if (shown()) setStartError(refusal);
    } finally {
      setIsEnqueueingStart(false);
    }
  };

  // Result Artifact Download handler
  const handleDownloadArtifact = async () => {
    if (!activeRunId) return;

    if (currentRun?.state === 'running') {
      setStudioActionNotice({
        type: 'info',
        message: '실행 진행 중인 작업의 아티팩트는 다운로드할 수 없습니다. 실행 완료 후 다시 시도하십시오.',
      });
      return;
    }

    setIsDownloadingArtifact(true);
    try {
      let serverPayload: any = null;
      if (!selectedProjectId) {
        setStudioActionNotice({
          type: 'error',
          message: '선택된 프로젝트가 없어 아티팩트를 다운로드할 수 없습니다.',
        });
        setIsDownloadingArtifact(false);
        return;
      }
      const prjId = selectedProjectId;
      try {
        const res = await apiClient<RunResultView>(`/v1/projects/${prjId}/runs/${activeRunId}/result`);
        if (res && res.output) {
          serverPayload = {
            runId: res.runId,
            outputHash: res.output.sha256,
            outputSizeBytes: res.output.sizeBytes,
            verifiedEvidenceId: res.evidence?.evidenceId || undefined,
            exitCode: res.stopReceipt?.exitCode ?? null,
            exportedAt: res.completedAt || null,
            fallbackUsed: false,
          };
          setArtifactData(serverPayload);
        } else {
          setStudioActionNotice({
            type: 'error',
            message: '서버로부터 유효한 실행 결과 아티팩트를 수신하지 못했습니다. (실행 진행 중이거나 산출물이 아직 생성되지 않았습니다)',
          });
          return;
        }
      } catch (err: any) {
        if (isRouteNotFoundError(err)) {
          try {
            const fallback = await apiClient<RunArtifactList>(`/v1/projects/${prjId}/runs/${activeRunId}/artifacts`);
            const fallbackAny = fallback as any;
            if (fallback && (fallbackAny.outputHash || (fallback.artifacts && fallback.artifacts.length > 0) || fallbackAny.items?.length > 0)) {
              serverPayload = { ...fallback, fallbackUsed: true };
              setArtifactData(serverPayload);
            } else {
              setStudioActionNotice({
                type: 'error',
                message: '레거시 산출물 목록이 비어 있거나 산출물을 찾을 수 없습니다.',
              });
              return;
            }
          } catch (fallbackErr: any) {
            const fbMsg = fallbackErr?.problem?.detail || fallbackErr?.message || '레거시 경로 조회 실패';
            setStudioActionNotice({
              type: 'error',
              message: `레거시 아티팩트 목록 조회 실패: ${fbMsg}`,
            });
            return;
          }
        } else {
          const errMsg = err?.problem?.detail || err?.message || `HTTP ${err?.problem?.status || err?.status || '오류'}`;
          setStudioActionNotice({
            type: 'error',
            message: `산출물 검증 및 다운로드 요청 실패 (${err?.problem?.code || err?.code || 'ERR'}): ${errMsg}`,
          });
          return;
        }
      }

      const effectivePayload = serverPayload;

      if (!effectivePayload || !effectivePayload.outputHash) {
        setStudioActionNotice({
          type: 'error',
          message: '서버로부터 유효한 실행 결과 아티팩트를 수신하지 못했습니다. (실행 진행 중이거나 산출물이 아직 생성되지 않았습니다)',
        });
        return;
      }

      const artifactMeta = {
        runId: activeRunId,
        projectId: selectedProjectId,
        workspaceId: runWorkspaceId,
        exportedAt: effectivePayload.exportedAt || null,
        manifest: {
          entrypoint: effectivePayload.entrypoint || null,
          outputDigest: effectivePayload.outputHash,
          outputSizeBytes: effectivePayload.outputSizeBytes ?? 0,
          verifiedEvidenceId: effectivePayload.verifiedEvidenceId || null,
        },
        executionReceipt: selectedReceipt || (effectivePayload.stopReceipt ? effectivePayload.stopReceipt : null),
      };

      const blob = new Blob([JSON.stringify(artifactMeta, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `saintvision-artifact-${activeRunId}.json`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);

      setLogs((prev) => [
        ...prev,
        { timestamp: new Date().toLocaleTimeString(), level: 'SUCCESS', message: `[산출물] 실행 '${activeRunId}'의 결과 목록을 내려받았습니다 (${artifactMeta.manifest.outputDigest.substring(0, 19)}...)` },
      ]);
      setStudioActionNotice({
        type: 'status',
        message: `[다운로드 완료] 실행 '${activeRunId}' 결과 아티팩트 매니페스트가 성공적으로 다운로드되었습니다.`,
      });
    } catch (err: any) {
      console.error('Artifact download failed:', err);
      setStudioActionNotice({
        type: 'error',
        message: `아티팩트 다운로드 실패: ${err.message || '네트워크 오류'}`,
      });
    } finally {
      setIsDownloadingArtifact(false);
    }
  };

  // Raw Output Artifact File Bytes Download handler (GM-01) with X-Content-SHA256 integrity verification
  const handleDownloadRawFile = async (targetPath?: string) => {
    if (!activeRunId) return;
    if (currentRun?.state === 'running') {
      setStudioActionNotice({
        type: 'info',
        message: '실행 진행 중인 작업의 산출물 파일은 다운로드할 수 없습니다. 실행 완료 후 다시 시도하십시오.',
      });
      return;
    }

    if (!selectedProjectId) {
      setStudioActionNotice({
        type: 'error',
        message: '선택된 프로젝트가 없어 파일을 다운로드할 수 없습니다.',
      });
      return;
    }

    setIsDownloadingArtifact(true);
    try {
      let filePath = targetPath;
      if (!filePath) {
        // Only the server knows which files the run left; the edited input is not one of them.
        const { artifacts } = await fetchRunArtifacts(selectedProjectId, activeRunId);
        if (artifacts.length === 0) throw new Error('서버에 이 실행의 산출물 파일이 없습니다.');
        if (artifacts.length > 1) {
          setOutputFiles({ runId: activeRunId, paths: artifacts.map((artifact) => artifact.path) });
          return;
        }
        filePath = artifacts[0].path;
      }
      const initialFileName = filePath.split('/').pop() || 'artifact.txt';
      const token = getAuthToken();
      const verification = await downloadAndVerifyArtifact(
        selectedProjectId,
        activeRunId,
        filePath,
        initialFileName,
        token
      );

      if (verification.integrity === 'verified') {
        const url = URL.createObjectURL(verification.blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = verification.fileName;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);

        setLogs((prev) => [
          ...prev,
          {
            timestamp: new Date().toLocaleTimeString(),
            level: 'SUCCESS',
            message: `[산출물 파일] '${filePath}' 전송 확인 (${verification.blob.size.toLocaleString()} Bytes, 전송 SHA-256 일치, 저장소 원본은 대조하지 않음)`,
          },
        ]);
        setStudioActionNotice({
          type: 'status',
          message: `[전송 확인 완료] 산출물 파일 '${verification.fileName}' (${verification.blob.size.toLocaleString()} Bytes, 수신 바이트와 서버 헤더 일치 · 저장소 원본 대조 아님) 다운로드 완료.`,
        });
      } else if (verification.integrity === 'mismatch') {
        setLogs((prev) => [
          ...prev,
          {
            timestamp: new Date().toLocaleTimeString(),
            level: 'ERROR',
            message: `[산출물 파일 전송 불일치] '${filePath}'의 체크섬이 다릅니다: 서버 값 ${verification.expectedSha256}, 받은 값 ${verification.calculatedSha256}`,
          },
        ]);
        setStudioActionNotice({
          type: 'error',
          message: `[전송 불일치 · 저장 차단] 산출물 파일 '${verification.fileName}'의 수신 바이트 체크섬(${verification.calculatedSha256})이 서버 전송 헤더(X-Content-SHA256: ${verification.expectedSha256})와 다릅니다. 전송 중 손상 위험으로 파일 저장을 차단했습니다.`,
        });
      } else {
        // Unverified: X-Content-SHA256 header missing from server response.
        // Under the ArtifactContentResponse contract, this header is mandatory.
        // To prevent downgrade attacks (stripping the header to bypass integrity checks),
        // file download is strictly BLOCKED with an alert banner.
        setLogs((prev) => [
          ...prev,
          {
            timestamp: new Date().toLocaleTimeString(),
            level: 'ERROR',
            message: `[산출물 파일 전송 확인 실패] '${filePath}' 응답에 필수 헤더 X-Content-SHA256이 없습니다`,
          },
        ]);
        setStudioActionNotice({
          type: 'error',
          message: `[전송 헤더 누락 · 저장 차단] 서버 응답에 전송 검증용 필수 헤더(X-Content-SHA256)가 없습니다. 전송 검증 생략 및 조용한 강등 위험을 방지하기 위해 파일 저장을 차단했습니다.`,
        });
      }
    } catch (err: any) {
      console.error('Raw artifact download failed:', err);
      setStudioActionNotice({
        type: 'error',
        message: `산출물 파일 바이트 다운로드 실패: ${err?.message || '서버 오류'}`,
      });
    } finally {
      setIsDownloadingArtifact(false);
    }
  };

  // Immediate Cancel handler
  const handleCancelSubmit = async () => {
    if (!activeRunId) return;
    setIsCancelling(true);
    try {
      await cancelKernelRun(selectedProjectId, activeRunId);
      setLogs((prev) => [
        ...prev,
        { timestamp: new Date().toLocaleTimeString(), level: 'WARN', message: `[Cancel Requested] Run '${activeRunId}' 취소 요청을 접수했습니다. NodeStopReceipt와 자원 회수는 별도로 확인합니다.` },
      ]);
      setReclaimNotice({ type: 'info', message: '⚡ 취소 명령이 발행되었습니다. NodeStopReceipt 수신 시까지 Outbox에 보류됩니다.' });
      setShowCancelModal(false);
      onRefreshRuns?.();
    } catch (err) {
      const message = cancelProblem(err);
      setShowCancelModal(false); // The notice is on the page behind it.
      setStudioActionNotice({ type: 'error', message });
      setLogs((prev) => [
        ...prev,
        { timestamp: new Date().toLocaleTimeString(), level: 'ERROR', message: `[취소 실패] ${message}` },
      ]);
    } finally {
      setIsCancelling(false);
    }
  };

  const handlePrepareResume = async () => {
    if (!activeRunId || !currentRun || currentRun.id !== activeRunId ||
        !Number.isSafeInteger(currentRun.version) || !Number.isSafeInteger(currentRun.attempt) ||
        (currentRun.attempt ?? 0) < 1) {
      setStudioActionNotice({ type: 'error', message: '재개할 Run·version·복원 attempt를 확인하지 못했습니다.' });
      return;
    }
    setIsExecuting(true);
    try {
      const input = {
        projectId: selectedProjectId, runId: activeRunId,
        runVersion: currentRun.version!, sourceAttempt: currentRun.attempt!,
      };
      if (!isSameResume(resumeOperationRef.current, input)) {
        resumeOperationRef.current = await createWorkspaceResumeOperation(input);
      }
      const prepared = await submitWorkspaceResume(resumeOperationRef.current);
      setLiveRun(observedRun(prepared.run));
      setLogs((previous) => [...previous, {
        timestamp: new Date().toLocaleTimeString(), level: 'SUCCESS',
        message: `[Resume Prepared] restore·checkout·prepare 완료. 승인 ${prepared.approval.approvalId}.`,
      }]);
      setStudioActionNotice({
        type: 'status',
        message: `복원 입력이 고정되어 승인 요청이 만들어졌습니다. ${singleOperatorFacts(prepared.approval) ? '운영자의' : '두 사람의'} 승인 후 재개 상태에서 실행하세요.`,
      });
      onRefreshRuns?.();
    } catch (err: any) {
      setStudioActionNotice({
        type: 'error',
        message: `재개 준비 실패: ${workspaceProblem(err, err.problem?.detail || err.message || '서버 오류')}`,
      });
    } finally {
      setIsExecuting(false);
    }
  };

  // Inspect NodeStopReceipt
  const handleInspectReceipt = async (receiptId: string) => {
    setIsLoadingReceipt(true);
    try {
      let receipt: NodeStopReceiptView | null = null;
      if (liveRun?.stopReceipt && ((liveRun.stopReceipt as any).receiptId === receiptId || !receiptId)) {
        receipt = liveRun.stopReceipt as NodeStopReceiptView;
      }
      if (!receipt && activeRunId) {
        const read = await readStopReceipt(selectedProjectId, activeRunId);
        if (shownRunId.current !== activeRunId) return; // Another Run is shown by now.
        if (read.error !== undefined) {
          setSelectedReceipt(null);
          setReclaimNotice({ type: 'error', message: '자원 회수 여부를 확인하지 못했습니다.' });
          setStudioActionNotice({ type: 'error', message: `물리 정지 영수증(NodeStopReceipt) 조회 실패: ${read.error}` });
          return;
        }
        receipt = read.receipt;
      }
      if (receipt) {
        setSelectedReceipt(receipt);
        setReceiptModalOpen(true);
        setReclaimNotice(receipt.resourceReclaimed
          ? { type: 'success', message: '✓ NodeStopReceipt와 서버의 Lease 자원 회수 완료 상태를 확인했습니다.' }
          : { type: 'info', message: 'NodeStopReceipt 수신을 확인했습니다. Lease 자원 회수는 아직 확인되지 않았습니다.' });
        setStudioActionNotice({
          type: 'status',
          message: '✓ 분산 노드로부터 NodeStopReceipt 수신을 확인하였습니다.',
        });
      } else {
        setSelectedReceipt(null);
        setStudioActionNotice({
          type: 'info',
          message: `물리 정지 영수증(NodeStopReceipt) 안내: 해당 실행(${activeRunId || '미지정'})의 영수증이 아직 발행되지 않았거나 서버에 보관되어 있지 않습니다.`,
        });
      }
    } catch (err: any) {
      console.warn('Failed to fetch NodeStopReceipt:', err);
      const errMsg = err?.detail || err?.message || 'RES-RECEIPT-404';
      setStudioActionNotice({
        type: 'error',
        message: `물리 정지 영수증(NodeStopReceipt) 조회 실패: 해당 실행(${activeRunId})의 영수증 조회 중 오류가 발생했습니다. (${errMsg})`,
      });
    } finally {
      setIsLoadingReceipt(false);
    }
  };

  const steps = [
    { num: 1, label: '1. 프로젝트 & 워크스페이스', desc: '프로젝트 선택 및 Git 저장소·예산 확인' },
    { num: 2, label: '2. 자원 배치 & 노드 검토', desc: '물리량·관측량·가용량 비교 및 배치 사유' },
    { num: 3, label: '3. 코드 편집 & 실행 설정', desc: '코드 편집기, 변경 비교 및 1-클릭 실행' },
    { num: 4, label: '4. 실행 상태 & 실시간 로그', desc: 'ANSI 로그 스트림, 즉시 취소 및 영수증 대조' },
  ] as const;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
      {lostDraft && <p role="alert">작업공간 또는 권한이 달라져 저장 전 편집을 버렸습니다.</p>}
      {restored && <div role="status" data-testid="studio-restored">
        로그인 만료 전 편집을 복원했습니다. 서버에 저장하거나 실행을 요청하지 않았습니다.
        <button type="button" onClick={discardStudio}>복원한 편집 버리기</button>
      </div>}
      {/* Top Banner & Stepper Bar */}
      <div
        style={{
          padding: '20px 24px',
          backgroundColor: 'var(--color-bg-surface)',
          borderRadius: 'var(--radius-lg)',
          border: '1px solid var(--color-border-subtle)',
          boxShadow: 'var(--shadow-sm)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '20px' }}>
          <div>
            <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: 'var(--color-text-primary)' }}>
              SaintVision 통합 개발 Studio
            </h1>
            <p style={{ fontSize: '0.875rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
              프로젝트 선택 → 자원 배치 분석 → 코드 편집 & 실행 → 실시간 결과 & 영수증 확인의 일관된 개발 주기
            </p>
          </div>

          <div style={{ display: 'flex', gap: '8px' }}>
            {selectedNodeId && (
              <span
                data-testid="studio-node-chip"
                style={{
                  padding: '4px 10px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-border-subtle)',
                  borderRadius: 'var(--radius-sm)',
                  fontSize: '0.75rem',
                  color: 'var(--color-brand-hover)',
                  fontWeight: 600,
                }}
              >
                바인딩 노드: {selectedNodeId}
              </span>
            )}
            {selectedWorkspaceId && (
              <span
                data-testid="studio-workspace-chip"
                style={{
                  padding: '4px 10px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-border-subtle)',
                  borderRadius: 'var(--radius-sm)',
                  fontSize: '0.75rem',
                  color: 'var(--color-status-online)',
                  fontWeight: 600,
                }}
              >
                워크스페이스: {selectedWorkspaceId}
              </span>
            )}
          </div>
        </div>

        {/* 4-Step Stepper Navigation */}
        <div
          role="tablist"
          aria-label="Studio 개발 진행 단계"
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(4, 1fr)',
            gap: '12px',
          }}
        >
          {steps.map((s) => {
            const isActive = currentStep === s.num;
            const isPassed = currentStep > s.num;
            return (
              <button
                key={s.num}
                role="tab"
                data-testid={`studio-stepper-step-${s.num}`}
                aria-selected={isActive}
                onClick={() => setCurrentStep(s.num)}
                style={{
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'flex-start',
                  padding: '12px 16px',
                  borderRadius: 'var(--radius-md)',
                  border: `2px solid ${isActive ? 'var(--color-brand-primary)' : isPassed ? 'var(--color-status-online)' : 'var(--color-border-subtle)'}`,
                  backgroundColor: 'var(--color-bg-subtle)',
                  cursor: 'pointer',
                  textAlign: 'left',
                  transition: 'all 0.2s ease',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '4px' }}>
                  <span
                    style={{
                      width: '20px',
                      height: '20px',
                      borderRadius: '50%',
                      display: 'inline-flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      fontSize: '0.75rem',
                      fontWeight: 700,
                      backgroundColor: isActive
                        ? 'var(--color-brand-primary-bg)'
                        : isPassed
                        ? 'var(--color-status-online)'
                        : 'var(--color-border-strong)',
                      color: isActive ? 'var(--color-brand-primary-fg)' : 'var(--color-text-inverse)',
                    }}
                  >
                    {isPassed ? '✓' : s.num}
                  </span>
                  <span
                    style={{
                      fontSize: '0.875rem',
                      fontWeight: isActive ? 700 : 600,
                      color: isActive ? 'var(--color-brand-primary)' : isPassed ? 'var(--color-status-online)' : 'var(--color-text-secondary)',
                    }}
                  >
                    {s.label}
                  </span>
                </div>
                <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>{s.desc}</span>
              </button>
            );
          })}
        </div>
      </div>

      {selectedProjectId && currentRun?.id && (currentRun.attempt ?? 0)>0 && (
        <ResumeSource projectId={selectedProjectId} runId={currentRun.id} state={currentRun.state}
          attempt={currentRun.attempt} version={currentRun.version} />
      )}
      {selectedProjectId && currentRun?.id && (currentRun.attempt ?? 0)>0 && (
        <ResumeProgress key={selectedProjectId+currentRun.id}
          projectId={selectedProjectId} runId={currentRun.id} version={currentRun.version} preparing={isExecuting} refresh={onRefreshRuns} />
      )}
      {studioActionNotice && (
        <div
          role={studioActionNotice.type === 'error' ? 'alert' : 'status'}
          data-testid="studio-action-notice"
          style={{
            marginBottom: '20px',
            padding: '12px 18px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: `1px solid ${
              studioActionNotice.type === 'error'
                ? 'var(--color-status-offline)'
                : studioActionNotice.type === 'status'
                ? 'var(--color-status-online)'
                : 'var(--color-brand-hover)'
            }`,
            borderRadius: 'var(--radius-md)',
            color:
              studioActionNotice.type === 'error'
                ? 'var(--color-status-offline)'
                : studioActionNotice.type === 'status'
                ? 'var(--color-status-online)'
                : 'var(--color-brand-hover)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            fontSize: '0.875rem',
            fontWeight: 500,
          }}
        >
          <span>{studioActionNotice.message}</span>
          <button
            type="button"
            data-testid="studio-action-notice-dismiss"
            onClick={() => setStudioActionNotice(null)}
            style={{
              marginLeft: '12px',
              padding: '2px 8px',
              backgroundColor: 'transparent',
              border: '1px solid currentColor',
              borderRadius: '4px',
              color: 'inherit',
              cursor: 'pointer',
              fontSize: '0.75rem',
            }}
          >
            닫기
          </button>
        </div>
      )}

      {/* STEP 1: 프로젝트 & 워크스페이스 선택 */}
      {currentStep === 1 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
          <div
            style={{
              padding: '24px',
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              border: '1px solid var(--color-border-subtle)',
            }}
          >
            <h2 style={{ fontSize: '1.125rem', fontWeight: 600, marginBottom: '16px' }}>
              Step 1: 프로젝트 선택 (Project Selection)
            </h2>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))', gap: '16px', marginBottom: '24px' }}>
              {projects.map((proj) => {
                const isSelected = selectedProjectId === proj.id;
                const budgetUsedPct = proj.budgetKrw && proj.remainingBudgetKrw
                  ? Math.round(((proj.budgetKrw - proj.remainingBudgetKrw) / proj.budgetKrw) * 100)
                  : 15;
                return (
                  <div
                    key={proj.id}

                    style={{
                      padding: '20px',
                      borderRadius: 'var(--radius-md)',
                      border: `2px solid ${isSelected ? 'var(--color-brand-primary)' : 'var(--color-border-subtle)'}`,
                      backgroundColor: isSelected ? 'var(--color-bg-subtle)' : 'var(--color-bg-surface)',
                      cursor: 'pointer',
                      boxShadow: isSelected ? '0 0 0 1px var(--color-brand-primary)' : 'none',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '8px' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                        <h3 style={{ fontSize: '1rem', fontWeight: 600 }}>{proj.name}</h3>
                        {proj.kernelLinked === false ? (
                          <span style={{ fontSize: '0.6875rem', padding: '2px 6px', borderRadius: 'var(--radius-sm)', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-status-degraded)', fontWeight: 600 }}>
                            ℹ️ 커널 미연결 (설명 상태)
                          </span>
                        ) : (
                          <span style={{ fontSize: '0.6875rem', padding: '2px 6px', borderRadius: 'var(--radius-sm)', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-status-online)', fontWeight: 600 }}>
                            ✅ 커널 연동
                          </span>
                        )}
                      </div>
                      <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontFamily: 'monospace' }}>
                        {proj.id}
                      </span>
                    </div>
                    <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-secondary)', marginBottom: '12px' }}>
                      {proj.description}
                    </p>

                    <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                      <div>📦 Git: <code style={{ color: 'var(--color-brand-primary)' }}>{proj.gitRepo}</code> ({proj.gitBranch})</div>
                      <div>👤 책임자: <strong>{proj.ownerId ?? '미관측'}</strong></div>
                      {proj.budgetKrw && proj.remainingBudgetKrw && (
                        <div style={{ marginTop: '6px' }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
                            <span>예산 잔여:</span>
                            <span>
                              <strong>{(proj.remainingBudgetKrw / 10000).toLocaleString()}만원</strong> / {(proj.budgetKrw / 10000).toLocaleString()}만원
                            </span>
                          </div>
                          <div style={{ height: '6px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '3px', overflow: 'hidden' }}>
                            <div style={{ width: `${budgetUsedPct}%`, height: '100%', backgroundColor: budgetUsedPct > 80 ? 'var(--color-status-offline)' : 'var(--color-status-online)' }} />
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>

            {/* kernelLinked=false Explanatory State Banner (Not an error, but an intended security separation) */}
            {projects.find((p) => p.id === selectedProjectId)?.kernelLinked === false && (
              <div
                style={{
                  padding: '16px 20px',
                  borderRadius: 'var(--radius-md)',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-border-subtle)',
                  marginBottom: '24px',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '6px' }}>
                  <span style={{ fontSize: '1.2rem' }}>ℹ️</span>
                  <strong style={{ color: 'var(--color-brand-hover)', fontSize: '0.9375rem' }}>
                    커널 미연결 상태 안내 (kernelLinked=false) — 오류가 아니라 설명할 정상 분리 상태입니다
                  </strong>
                </div>
                <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-secondary)', lineHeight: 1.6, margin: 0 }}>
                  새로 만든 프로젝트는 실행 커널(<code>inv.business_projects</code>)에 링크되기 전까지 원격 작업 실행이 보류됩니다.
                  이것은 결함이나 오류가 아니라 의도된 보안 분리입니다. 프로젝트 생성은 사업체 네임스페이스와 예산을 정의하는 과정이며,
                  타인의 기기(노드)에서 임의 코드를 실행할 권한(Execution Grant)과 자동 결합되어서는 안 됩니다.
                  운영자(Operator)가 이 프로젝트를 검토하고 커널 실행 대상으로 활성화할 때까지 실행 투입이 보류됩니다.
                </p>
              </div>
            )}

            <h3 style={{ fontSize: '1rem', fontWeight: 600, marginBottom: '12px' }}>
              연결된 격리 워크스페이스 (Workspace)
            </h3>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '12px', marginBottom: '24px' }}>
              {workspaceError ? <p role="alert">{workspaceError}</p> : workspaces.length === 0 && <p role="status">확인된 Workspace가 없습니다.</p>}
              {workspaces.map((wsp) => {
                const isWspSelected = selectedWorkspaceId === wsp.workspaceId;
                return (
                  <div
                    key={wsp.workspaceId}
                    role="button"
                    tabIndex={0}
                    aria-pressed={isWspSelected}
                    aria-label={`워크스페이스 ${wsp.name} 선택`}
                    onClick={() => selectWorkspace(wsp.workspaceId)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        selectWorkspace(wsp.workspaceId);
                      }
                    }}
                    style={{
                      padding: '14px 16px',
                      borderRadius: 'var(--radius-md)',
                      border: `1px solid ${isWspSelected ? 'var(--color-brand-primary)' : 'var(--color-border-subtle)'}`,
                      backgroundColor: 'var(--color-bg-subtle)',
                      cursor: 'pointer',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
                      <strong style={{ fontSize: '0.875rem' }}>{wsp.name}</strong>
                      <span
                        data-testid={`studio-wsp-status-${wsp.workspaceId}`}
                        style={{
                          fontSize: '0.6875rem',
                          padding: '2px 6px',
                          borderRadius: 'var(--radius-sm)',
                          border: `1px solid ${
                            wsp.status === 'ready'
                              ? 'var(--color-status-online)'
                              : wsp.status === 'provisioning'
                              ? 'var(--color-status-degraded)'
                              : wsp.status === 'deleting'
                              ? 'var(--color-status-offline)'
                              : 'var(--color-border-subtle)'
                          }`,
                          backgroundColor: 'var(--color-bg-subtle)',
                          color:
                            wsp.status === 'ready'
                              ? 'var(--color-status-online)'
                              : wsp.status === 'provisioning'
                              ? 'var(--color-status-degraded)'
                              : wsp.status === 'deleting'
                              ? 'var(--color-status-offline)'
                              : 'var(--color-text-muted)',
                        }}
                      >
                        {wsp.status}
                      </span>
                    </div>
                    <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                      <div>바인딩 노드: <code>{wsp.nodeId ?? '미연결'}</code></div>
                      <div>도구: <code>{wsp.toolName ?? '미지정'}</code></div>
                    </div>
                  </div>
                );
              })}
            </div>

            {/* Execution Readiness 7-Check Preconditions Matrix (ADR-063 / execution_readiness.py) */}
            <div
              style={{
                marginTop: '8px',
                marginBottom: '24px',
                padding: '18px 20px',
                backgroundColor: 'var(--color-bg-subtle)',
                borderRadius: 'var(--radius-md)',
                border: '1px solid var(--color-border-subtle)',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '14px', flexWrap: 'wrap', gap: '8px' }}>
                <div>
                  <h4 style={{ fontSize: '0.9375rem', fontWeight: 600, margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <span>🛡️ 워크스페이스 실행 준비 상태 검증 (Execution Readiness — 7대 전제조건)</span>
                  </h4>
                  <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '2px' }}>
                    실행 실패의 6대 사전 원인과 1개 입력 매니페스트를 종합 평가하며, 각 미충족 항목에 대해 권한 있는 해결 담당자를 반환합니다.
                  </div>
                </div>
                {readiness && (
                  <span
                    style={{
                      fontSize: '0.75rem',
                      padding: '4px 10px',
                      borderRadius: 'var(--radius-sm)',
                      fontWeight: 600,
                      backgroundColor: 'var(--color-bg-surface)',
                      border: `1px solid ${readiness.executable ? 'var(--color-status-online)' : 'var(--color-status-degraded)'}`,
                      color: readiness.executable ? 'var(--color-status-online)' : 'var(--color-status-degraded)',
                    }}
                  >
                    {readiness.executable ? '✅ 실행 가능 (Ready)' : '⚠️ 승인/조치 대기 중'}
                  </span>
                )}
              </div>

              {isLoadingReadiness ? (
                <div style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', padding: '12px 0' }}>
                  ⏳ 워크스페이스 사전 실행 전제조건을 검증하는 중...
                </div>
              ) : readinessError ? (
                <div
                  style={{
                    padding: '12px 14px',
                    borderRadius: 'var(--radius-sm)',
                    border: '1px solid var(--color-status-offline)',
                    backgroundColor: 'var(--color-bg-surface)',
                    color: 'var(--color-status-offline)',
                    fontSize: '0.8125rem',
                  }}
                >
                  <strong>⚠️ 준비 상태 검증 실패:</strong> {readinessError} (커널 서버 연결 및 워크스페이스 상태를 확인하십시오)
                </div>
              ) : readiness ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: '10px' }}>
                    {readiness.checks.map((chk) => {
                      const isSatisfied = chk.satisfied;
                      const checkTitles: Record<string, string> = {
                        project_linked_to_kernel: '1. 프로젝트 커널 연동',
                        requester_registered_with_kernel: '2. 실행 요청자 주체 등록',
                        role_permits_requesting: '3. 프로젝트 역할 요청 권한',
                        workspace_ready: '4. 워크스페이스 스토리지 준비',
                        kernel_request_permission: '5. 커널 실행 허가 (Execution Grant)',
                        tool_chosen_and_usable: '6. 개발 도구 선택 및 노드 검증',
                        input_prepared: '7. 입력 매니페스트 및 동결 파일 준비',
                        input_manifest_and_frozen_files: '7. 입력 매니페스트 및 동결 파일 준비',
                      };
                      return (
                        <div
                          key={chk.check}
                          style={{
                            padding: '12px 14px',
                            borderRadius: 'var(--radius-sm)',
                            border: `1px solid ${isSatisfied ? 'var(--color-status-online)' : 'var(--color-status-degraded)'}`,
                            backgroundColor: 'var(--color-bg-surface)',
                            fontSize: '0.8125rem',
                          }}
                        >
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
                            <strong style={{ color: isSatisfied ? 'var(--color-status-online)' : 'var(--color-status-degraded)' }}>
                              {isSatisfied ? '✅' : '⚠️'} {checkTitles[chk.check] || chk.check}
                            </strong>
                            {chk.resolvedBy && !isSatisfied && (
                              <span
                                style={{
                                  fontSize: '0.6875rem',
                                  padding: '2px 6px',
                                  borderRadius: 'var(--radius-sm)',
                                  backgroundColor: 'var(--color-bg-subtle)',
                                  border: '1px solid var(--color-status-degraded)',
                                  color: 'var(--color-status-degraded)',
                                  fontWeight: 600,
                                }}
                              >
                                해결 담당: {chk.resolvedBy}
                              </span>
                            )}
                          </div>
                          <div style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)', marginBottom: '4px' }}>
                            {chk.detail}
                          </div>
                          {chk.snapshotBytes !== undefined && chk.snapshotBytes !== null && (
                            <div style={{ fontSize: '0.75rem', color: 'var(--color-brand-hover)', marginBottom: '2px' }}>
                              📦 스냅샷 크기: {chk.snapshotBytes.toLocaleString()} / {chk.maxSnapshotBytes?.toLocaleString() || 65536} Bytes
                            </div>
                          )}
                          {chk.remedy && !isSatisfied && (
                            <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontStyle: 'italic' }}>
                              👉 조치 안내: {chk.remedy}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                  <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
                    요약: <strong>{readiness.summary}</strong>
                    {readiness.blockedBy && readiness.blockedBy.length > 0 && (
                      <span style={{ marginLeft: '8px', color: 'var(--color-status-degraded)' }}>
                        (필요 조치 권한자: <strong>{readiness.blockedBy.join(', ')}</strong>)
                      </span>
                    )}
                  </div>
                </div>
              ) : null}
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', borderTop: '1px solid var(--color-border-subtle)', paddingTop: '16px', flexWrap: 'wrap', gap: '12px' }}>
              <div style={{ fontSize: '0.8125rem', color: 'var(--color-text-secondary)', maxWidth: '650px' }}>
                💡 <strong>안내:</strong> 사전 준비 상태(Readiness) 진단과 실제 실행 투입(Admission)은 엄격히 분리되어 있습니다.
                파일 준비(<code>input_prepared</code>) 등 일부 미충족 항목이 있더라도 2단계(자원 배치 검토) 및 3단계(파일 편집 및 입력 동결)를 계속 진행하여 사전 조건을 완료할 수 있습니다.
              </div>
              <Button variant="primary" onClick={() => setCurrentStep(2)}>
                다음: 자원 배치 & 노드 검토 →
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* STEP 2: 자원 배치 & 노드 검토 */}
      {currentStep === 2 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
          {/* Workload Requirements Controls */}
          <div
            style={{
              padding: '20px 24px',
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              border: '1px solid var(--color-border-subtle)',
            }}
          >
            <h2 style={{ fontSize: '1.125rem', fontWeight: 600, marginBottom: '16px' }}>
              Step 2: 워크로드 요구 자원 및 다기준 배치 평가 (Placement Evaluation)
            </h2>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '16px', marginBottom: '20px' }}>
              <div>
                <label style={{ display: 'block', fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
                  필요 CPU 코어:
                </label>
                <select
                  data-testid="studio-cpu-size"
                  value={cores}
                  onChange={(e) => setReqCores(Number(e.target.value))}
                  style={{
                    width: '100%',
                    padding: '8px 12px',
                    borderRadius: 'var(--radius-md)',
                    border: '1px solid var(--color-border-strong)',
                    backgroundColor: 'var(--color-bg-subtle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {sizes.cores.map((size) => <option key={size} value={size}>{size} 코어</option>)}
                </select>
              </div>

              <div>
                <label style={{ display: 'block', fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
                  필요 메모리 (RAM):
                </label>
                <select
                  data-testid="studio-memory-size"
                  value={memoryGib}
                  onChange={(e) => setReqMemoryGb(Number(e.target.value))}
                  style={{
                    width: '100%',
                    padding: '8px 12px',
                    borderRadius: 'var(--radius-md)',
                    border: '1px solid var(--color-border-strong)',
                    backgroundColor: 'var(--color-bg-subtle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {sizes.memoryGib.map((size) => <option key={size} value={size}>{size} GiB</option>)}
                </select>
              </div>

              <div>
                <label style={{ display: 'block', fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
                  선호 운영체제:
                </label>
                <select
                  value={preferredOs || ''}
                  onChange={(e) => setPreferredOs(e.target.value ? (e.target.value as any) : undefined)}
                  style={{
                    width: '100%',
                    padding: '8px 12px',
                    borderRadius: 'var(--radius-md)',
                    border: '1px solid var(--color-border-strong)',
                    backgroundColor: 'var(--color-bg-subtle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  <option value="">모든 OS 허용 (Windows / Linux)</option>
                  <option value="windows">Windows 전용</option>
                  <option value="linux">Linux 전용</option>
                </select>
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', paddingTop: '22px' }}>
                <input
                  type="checkbox"
                  id="chk-gpu"
                  checked={requiresGpu}
                  onChange={(e) => setRequiresGpu(e.target.checked)}
                  style={{ width: '18px', height: '18px', cursor: 'pointer' }}
                />
                <label htmlFor="chk-gpu" style={{ fontSize: '0.875rem', fontWeight: 600, cursor: 'pointer' }}>
                  GPU 가속 워크로드 필수 (RTX 4090 / A4000)
                </label>
              </div>
            </div>

            {/* Placement Policy Formula Banner */}
            <div
              style={{
                padding: '12px 16px',
                backgroundColor: 'var(--color-bg-subtle)',
                borderRadius: 'var(--radius-md)',
                border: '1px solid var(--color-border-subtle)',
                fontSize: '0.8125rem',
                color: 'var(--color-text-secondary)',
              }}
            >
              <div style={{ fontWeight: 600, color: 'var(--color-brand-hover)', marginBottom: '4px' }}>
                📐 결정론적 다기준 배치 산출 공식 (ADR-018 / Strict Policy):
              </div>
              <div>
                <strong>종합 점수 (Total)</strong> = 데이터 로컬리티 (40%) + 자원 여유도 Headroom (30%) + 네트워크/GPU 적합도 (30%)
                <br />
                <em>(동점 발생 시 Node ID 사전순 확정적 Tie-breaker 적용)</em>
              </div>
            </div>
          </div>

          {/* 5-Node Comparison Grid (Total Physical vs Observed Usage vs Available Headroom) */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: '16px' }}>
            {nodes.map((node) => {
              const evalInfo = placementResult.evaluations.find((e) => e.nodeId === node.id);
              const isSelected = selectedNodeId === node.id;
              const isWinner = placementResult.selectedNodeId === node.id;

              // Physical Hardware Totals
              const totalCores = node.cpuCores;
              const totalRamGb = measured(node.memoryTotalBytes / 1024 ** 3, 1, 'G');
              const totalVramGb = node.gpuVramTotalBytes ? (node.gpuVramTotalBytes / 1024 ** 3).toFixed(1) : '0';

              // Observed Usage (Telemetry snapshot)
              const cpuUsagePct = node.cpuUsagePercent;
              const ramUsedGb = measured(node.memoryUsedBytes / 1024 ** 3, 1, 'G');
              const vramUsedGb = node.gpuVramUsedBytes ? (node.gpuVramUsedBytes / 1024 ** 3).toFixed(1) : '0';

              // Available Headroom (Schedulable capacity)
              const availCores = measured(totalCores * (1 - cpuUsagePct / 100), 1, 'C');
              const availRamGb = measured((node.memoryTotalBytes - node.memoryUsedBytes) / 1024 ** 3, 1, 'G');
              const availVramGb = node.gpuVramTotalBytes
                ? ((node.gpuVramTotalBytes - (node.gpuVramUsedBytes || 0)) / 1024 ** 3).toFixed(1)
                : '0';

              const placement = nodePlacement(node);
              const isNodeSchedulable = placement.state === 'ready';

              return (
                <div
                  key={node.id}
                  role="button"
                  tabIndex={isNodeSchedulable ? 0 : -1}
                  aria-pressed={isSelected}
                  aria-disabled={!isNodeSchedulable}
                  aria-label={`노드 ${node.hostname} 배치 선택 ${isNodeSchedulable ? '' : '(배치 불가)'}`}
                  onClick={() => {
                    if (isNodeSchedulable) setSelectedNodeId(node.id);
                  }}
                  onKeyDown={(e) => {
                    if (isNodeSchedulable && (e.key === 'Enter' || e.key === ' ')) {
                      e.preventDefault();
                      setSelectedNodeId(node.id);
                    }
                  }}
                  style={{
                    padding: '20px',
                    borderRadius: 'var(--radius-lg)',
                    border: `2px solid ${isWinner ? 'var(--color-status-online)' : isSelected ? 'var(--color-brand-primary)' : 'var(--color-border-subtle)'}`,
                    backgroundColor: 'var(--color-bg-surface)',
                    cursor: isNodeSchedulable ? 'pointer' : 'not-allowed',
                    boxShadow: 'var(--shadow-sm)',
                    position: 'relative',
                  }}
                >
                  {isWinner && (
                    <div
                      style={{
                        position: 'absolute',
                        top: '-12px',
                        right: '16px',
                        backgroundColor: 'var(--color-bg-subtle)',
                        border: '1px solid var(--color-status-online)',
                        color: 'var(--color-status-online)',
                        fontSize: '0.75rem',
                        fontWeight: 700,
                        padding: '2px 10px',
                        borderRadius: 'var(--radius-full)',
                        boxShadow: 'var(--shadow-sm)',
                      }}
                    >
                      👑 최적 노드 선정 (1순위)
                    </div>
                  )}

                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '12px' }}>
                    <div>
                      <h3 style={{ fontSize: '1rem', fontWeight: 600 }}>{node.hostname}</h3>
                      <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontFamily: 'monospace' }}>
                        {node.id} · {node.os.toUpperCase()}
                      </span>
                    </div>

                    <span
                      style={{
                        fontSize: '0.75rem',
                        padding: '2px 8px',
                        borderRadius: 'var(--radius-sm)',
                        fontWeight: 600,
                        backgroundColor: 'var(--color-bg-subtle)',
                        border: `1px solid ${evalInfo?.hardFilterPassed ? 'var(--color-status-online)' : evalInfo?.undetermined ? 'var(--color-border-strong)' : 'var(--color-status-offline)'}`,
                        color: evalInfo?.hardFilterPassed ? 'var(--color-status-online)' : evalInfo?.undetermined ? 'var(--color-text-secondary)' : 'var(--color-status-offline)',
                      }}
                    >
                      {evalInfo?.hardFilterPassed ? '하드 필터 통과' : evalInfo?.undetermined ? '용량 미확인' : '배치 부적합'}
                    </span>
                  </div>

                  {node.observationOnly && (
                    <div
                      style={{
                        marginBottom: '12px',
                        padding: '8px 12px',
                        borderRadius: 'var(--radius-sm)',
                        backgroundColor: 'var(--color-bg-subtle)',
                        border: '1px solid var(--color-status-degraded)',
                        color: 'var(--color-status-degraded)',
                        fontSize: '0.75rem',
                        fontWeight: 600,
                      }}
                    >
                      ⚠️ 관측 전용 노드 (원격 실행 프로필 미설치 - 업무 제출 비활성)
                    </div>
                  )}

                  <p data-testid={`studio-node-placement-${node.id}`}>{nodePlacementText(node)}</p>

                  {/* 4-Tier Metric Comparison (Physical vs Observed vs Headroom vs Schedulable) */}
                  <div
                    style={{
                      display: 'grid',
                      gridTemplateColumns: 'repeat(4, 1fr)',
                      gap: '6px',
                      padding: '10px',
                      backgroundColor: 'var(--color-bg-subtle)',
                      borderRadius: 'var(--radius-md)',
                      marginBottom: '12px',
                      fontSize: '0.75rem',
                      textAlign: 'center',
                    }}
                  >
                    <div>
                      <div style={{ color: 'var(--color-text-muted)', marginBottom: '2px' }}>물리 총량</div>
                      <div style={{ fontWeight: 600 }}>{measured(totalCores, 0, 'C')}</div>
                      <div style={{ color: 'var(--color-text-secondary)', fontSize: '0.6875rem' }}>{totalRamGb} RAM</div>
                      {node.gpuCount > 0 && <div style={{ color: 'var(--color-brand-hover)', fontSize: '0.6875rem' }}>{totalVramGb}G VRAM</div>}
                    </div>

                    <div style={{ borderLeft: '1px solid var(--color-border-subtle)' }}>
                      <div style={{ color: 'var(--color-text-muted)', marginBottom: '2px' }}>관측 사용</div>
                      <div style={{ fontWeight: 600, color: cpuUsagePct > 60 ? 'var(--color-status-offline)' : 'var(--color-text-primary)' }}>
                        {Number.isFinite(cpuUsagePct) ? `${cpuUsagePct}%` : '미확인'}
                      </div>
                      <div style={{ color: 'var(--color-text-secondary)', fontSize: '0.6875rem' }}>{ramUsedGb}</div>
                      {node.gpuCount > 0 && <div style={{ color: 'var(--color-brand-hover)', fontSize: '0.6875rem' }}>{vramUsedGb}G</div>}
                    </div>

                    <div style={{ borderLeft: '1px solid var(--color-border-subtle)' }}>
                      <div style={{ color: 'var(--color-text-muted)', marginBottom: '2px' }}>관측 여유</div>
                      <div style={{ fontWeight: 600, color: 'var(--color-status-online)' }}>{availCores}</div>
                      <div style={{ color: 'var(--color-status-online)', fontSize: '0.6875rem' }}>{availRamGb}</div>
                      {node.gpuCount > 0 && <div style={{ color: 'var(--color-brand-hover)', fontSize: '0.6875rem' }}>{availVramGb}G</div>}
                    </div>

                    <div style={{ borderLeft: '1px solid var(--color-border-subtle)', backgroundColor: 'var(--color-bg-subtle)' }}>
                      <div style={{ color: 'var(--color-text-muted)', marginBottom: '2px' }}>예약 가능</div>
                      <div style={{ fontWeight: 700, color: !isNodeSchedulable ? 'var(--color-status-degraded)' : 'var(--color-status-online)' }}>
                        {node.observationOnly
                          ? '0 C (차단)'
                          : node.schedulable === false || node.isDraining || node.killSwitchEngaged
                          ? '0 C (배치불가)'
                          : node.allocatableCores !== undefined
                          ? `${node.allocatableCores}C`
                          : '미확인'}
                      </div>
                      <div style={{ fontSize: '0.6875rem', color: !isNodeSchedulable ? 'var(--color-status-degraded)' : 'var(--color-status-online)', fontWeight: 600 }}>
                        {node.observationOnly
                          ? '관측전용'
                          : node.schedulable === false
                          ? '배치비활성'
                          : node.allocatableMemoryBytes !== undefined
                          ? `${(node.allocatableMemoryBytes / 1024 ** 3).toFixed(1)}G`
                          : '미확인'}
                      </div>
                    </div>
                  </div>

                  {/* Soft Score Breakdown if passed */}
                  {evalInfo?.scores ? (
                    <div style={{ fontSize: '0.75rem', display: 'flex', flexDirection: 'column', gap: '4px' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                        <span style={{ color: 'var(--color-text-muted)' }}>로컬리티 점수 (40%):</span>
                        <strong>{evalInfo.scores.localityScore}점</strong>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                        <span style={{ color: 'var(--color-text-muted)' }}>자원 여유도 점수 (30%):</span>
                        <strong>{evalInfo.scores.headroomScore}점</strong>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                        <span style={{ color: 'var(--color-text-muted)' }}>네트워크/GPU 점수 (30%):</span>
                        <strong>{evalInfo.scores.networkCostScore}점</strong>
                      </div>
                      <div
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          marginTop: '6px',
                          paddingTop: '6px',
                          borderTop: '1px solid var(--color-border-subtle)',
                          fontWeight: 700,
                          fontSize: '0.8125rem',
                        }}
                      >
                        <span>배치 종합 점수:</span>
                        <span style={{ color: isWinner ? 'var(--color-status-online)' : 'var(--color-brand-hover)' }}>
                          {evalInfo.scores.totalScore} / 100점
                        </span>
                      </div>
                    </div>
                  ) : evalInfo?.undetermined ? (
                    <div>
                      {evalInfo.unknowns?.join(', ')}
                    </div>
                  ) : (
                    <div style={{ fontSize: '0.75rem', color: 'var(--color-status-offline)', marginTop: '6px' }}>
                      <strong>탈락 사유:</strong> {evalInfo?.rejectionReasons.join(', ') || '요구조건 미달'}
                    </div>
                  )}

                  <div style={{ marginTop: '14px', textAlign: 'right' }}>
                    <Button
                      variant={isSelected ? 'primary' : 'secondary'}
                      size="sm"
                      disabled={!isNodeSchedulable}
                      onClick={(e) => {
                        e.stopPropagation();
                        if (isNodeSchedulable) {
                          setSelectedNodeId(node.id);
                        }
                      }}
                    >
                      {node.observationOnly
                        ? '관측전용 (선택불가)'
                        : node.schedulable === false || node.isDraining || node.killSwitchEngaged
                        ? '배치불가'
                        : !isNodeSchedulable
                        ? '확인되지 않아 선택 불가'
                        : isSelected
                        ? '✓ 선택됨'
                        : '이 노드 선택'}
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>

          {(() => {
            const stop = placementStopReason(nodes, nodesRead);
            const chosen = nodes.find((n) => n.id === selectedNodeId);
            const text = stop ?? (chosen && nodePlacement(chosen).state === 'ready' ? null
              : `노드는 실행을 요청할 때 서버가 고릅니다.${chosen ? ` 고른 노드: ${nodePlacementText(chosen)}.` : ''}`);
            return text && <p role={stop ? 'alert' : 'status'} data-testid="studio-placement-notice">{text}</p>;
          })()}
          <div style={{ display: 'flex', justifyContent: 'space-between', borderTop: '1px solid var(--color-border-subtle)', paddingTop: '16px' }}>
            <Button variant="secondary" onClick={() => setCurrentStep(1)}>
              ← 이전: 프로젝트 선택
            </Button>
            {(() => {
              const selectedNode = nodes.find((n) => n.id === selectedNodeId);
              // The server places the work. Only what it reported may stop the person here; an unread
              // capacity may not, and the server still refuses the request itself when it has to.
              const stop = placementStopReason(nodes, nodesRead);
              const serverChose = Boolean(startReadiness?.canPrepare && startReadiness.profile.nodeId === selectedNodeId) &&
                !nodes.some((n) => n.killSwitchEngaged === true);
              const canProceed = serverChose || stop === null;
              return (
                <Button
                  variant="primary"
                  disabled={!canProceed}
                  title={!canProceed ? stop ?? undefined : undefined}
                  onClick={() => {
                    // A Node that takes no work is not the target; the server picks another.
                    if (!serverChose && selectedNode && nodePlacement(selectedNode).state === 'blocked') setSelectedNodeId(null);
                    setCurrentStep(3);
                  }}
                >
                  다음: 코드 편집 & 실행 설정 →
                </Button>
              );
            })()}
          </div>
        </div>
      )}

      {/* STEP 3: 코드 편집 & 실행 설정 */}
      {currentStep === 3 && waitingFor(selectedProjectId, selectedWorkspaceId) && (
        <div role="status">저장 전 편집을 열기 위해 권한을 확인합니다. {startReadinessError}
          <button type="button" disabled={isCheckingStart} onClick={() => void loadStartReadiness()}>권한 다시 확인</button>
          <button type="button" disabled={isCheckingStart} onClick={() => {
            takeStudio(selectedProjectId, selectedWorkspaceId);
            discardStudio();
            setStartReadinessError(null);
          }}>저장 전 편집 버리기</button>
        </div>
      )}
      {currentStep === 3 && !waitingFor(selectedProjectId, selectedWorkspaceId) && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
          <div
            style={{
              padding: '24px',
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              border: '1px solid var(--color-border-subtle)',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
              <div>
                <h2 style={{ fontSize: '1.125rem', fontWeight: 600 }}>Step 3: Studio 코드 편집 & 격리 실행 파라미터</h2>
                <span style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)' }}>
                  대상 노드: <strong>{selectedNodeId || '(자동 배치)'}</strong> · 워크스페이스: <strong>{selectedWorkspaceId}</strong>
                </span>
              </div>

              <div style={{ display: 'flex', gap: '8px' }}>
                <Button
                  variant={editorMode === 'edit' ? 'primary' : 'secondary'}
                  size="sm"
                  onClick={() => setEditorMode('edit')}
                >
                  📝 코드 편집
                </Button>
                <Button
                  variant={editorMode === 'diff' ? 'primary' : 'secondary'}
                  size="sm"
                  onClick={() => setEditorMode('diff')}
                >
                  🔍 Myers Diff 변경점 ({activeDiff.additionsCount > 0 || activeDiff.deletionsCount > 0 ? `+${activeDiff.additionsCount} -${activeDiff.deletionsCount}` : '변경 없음'})
                </Button>
              </div>
            </div>

            <p data-testid="studio-draft-warning">
              <strong>여기서 만든 파일과 편집 내용은 자동 저장되지 않습니다.</strong>{' '}
              Studio를 떠나거나 새로고침하면 이 창의 편집 내용이 사라질 수 있습니다. 원본은 내 PC에 따로 보관하세요.
              <br />
              실행 준비를 요청할 때 이 목록의 모든 파일을 서버로 보냅니다. 요청 뒤에 수정한 내용은 이미 보낸 파일에 반영되지 않습니다.
            </p>
            <form
              style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', marginBottom: '12px' }}
              onSubmit={(event) => {
                event.preventDefault();
                if (addFile(newFilePath.trim(), '')) setNewFilePath('');
              }}
            >
              <label>새 파일 경로 <input data-testid="studio-new-file-path" placeholder="예: scripts/main.py" value={newFilePath}
                onChange={(event) => setNewFilePath(event.target.value)} /></label>
              <Button type="submit" size="sm" variant="secondary" data-testid="studio-new-file" disabled={!newFilePath.trim()}>파일 만들기</Button>
              <label>내 PC에서 열기 <input type="file" data-testid="studio-open-file"
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  if (file) void openLocalFile(file);
                  event.target.value = '';
                }} /></label>
              {activeFile && (
                <Button type="button" size="sm" variant="secondary" data-testid="studio-remove-file"
                  onClick={() => { setFiles((previous) => previous.filter((file) => file.path !== activeFile.path)); setActiveFilePath(null); }}>
                  {activeFile.name} 빼기
                </Button>
              )}
            </form>
            {fileError && <p role="alert" data-testid="studio-file-error">{fileError}</p>}
            {files.length === 0 && (
              <p role="status" data-testid="studio-no-files">
                실행할 파일이 없습니다. 새 파일을 만들거나 내 PC의 파일을 여세요.
              </p>
            )}

            {/* File Tabs */}
            <div style={{ display: 'flex', gap: '4px', borderBottom: '1px solid var(--color-border-subtle)', marginBottom: '12px' }}>
              {files.map((file) => {
                const isCurrent = file.path === activeFile?.path;
                return (
                  <button
                    key={file.path}
                    onClick={() => setActiveFilePath(file.path)}
                    style={{
                      padding: '8px 14px',
                      fontSize: '0.8125rem',
                      fontWeight: isCurrent ? 600 : 400,
                      color: isCurrent ? 'var(--color-brand-primary)' : 'var(--color-text-secondary)',
                      backgroundColor: isCurrent ? 'var(--color-bg-surface)' : 'var(--color-bg-subtle)',
                      border: '1px solid var(--color-border-subtle)',
                      borderBottom: isCurrent ? '1px solid transparent' : '1px solid var(--color-border-subtle)',
                      borderRadius: 'var(--radius-sm) var(--radius-sm) 0 0',
                      cursor: 'pointer',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '6px',
                    }}
                  >
                    <span>📄 {file.name}</span>
                  </button>
                );
              })}
            </div>

            {/* Editor Area */}
            {activeFile && editorMode === 'edit' && (
              <div style={{ marginBottom: '20px' }}>
                <textarea
                  aria-label={activeFile.path}
                  value={activeFile.content}
                  onChange={(e) => {
                    const newText = e.target.value;
                    setActiveFilePath(activeFile.path);
                    setFiles((prev) =>
                      prev.map((f) => (f.path === activeFile.path ? { ...f, content: newText } : f))
                    );
                  }}
                  rows={16}
                  style={{
                    width: '100%',
                    fontFamily: 'Consolas, Monaco, "Courier New", monospace',
                    fontSize: '0.875rem',
                    lineHeight: '1.5',
                    padding: '16px',
                    backgroundColor: 'var(--color-bg-subtle)',
                    color: 'var(--color-text-primary)',
                    border: '1px solid var(--color-border-strong)',
                    borderRadius: 'var(--radius-md)',
                    resize: 'vertical',
                  }}
                />
              </div>
            )}

            {activeFile && editorMode === 'diff' && (
              <div
                style={{
                  marginBottom: '20px',
                  padding: '16px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: 'var(--radius-md)',
                  border: '1px solid var(--color-border-strong)',
                  fontFamily: 'monospace',
                  fontSize: '0.8125rem',
                  maxHeight: '400px',
                  overflowY: 'auto',
                }}
              >
                <div style={{ marginBottom: '8px', fontWeight: 600, color: 'var(--color-text-muted)' }}>
                  {activeFile.path}의 변경 비교 (Myers LCS):
                </div>
                {activeDiff.lines.map((l, idx) => (
                  <div
                    key={idx}
                    style={{
                      padding: '2px 6px',
                      backgroundColor:
                        l.type === 'added' || l.type === 'removed'
                          ? 'var(--color-bg-subtle)'
                          : 'transparent',
                      color:
                        l.type === 'added'
                          ? 'var(--color-status-online)'
                          : l.type === 'removed'
                          ? 'var(--color-status-offline)'
                          : 'var(--color-text-secondary)',
                    }}
                  >
                    <span style={{ display: 'inline-block', width: '20px' }}>
                      {l.type === 'added' ? '+' : l.type === 'removed' ? '-' : ' '}
                    </span>
                    {l.content}
                  </div>
                ))}
              </div>
            )}

            {/* Run Objective & Execution Dispatch Controls */}
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: '1fr auto',
                gap: '16px',
                alignItems: 'flex-end',
                paddingTop: '16px',
                borderTop: '1px solid var(--color-border-subtle)',
              }}
            >
              <div>
                <label htmlFor="studio-run-objective" style={{ display: 'block', fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
                  실행 작업 목표 (Run Objective):
                </label>
                <input
                  id="studio-run-objective"
                  data-testid="studio-run-objective-input"
                  type="text"
                  value={runObjective}
                  onChange={(event) => setRunObjective(event.target.value)}
                  disabled={!startReadiness?.objectiveRequired}
                  placeholder="예: 입력 데이터 전처리 결과 확인"
                  style={{
                    width: '100%', padding: '8px 12px', borderRadius: 'var(--radius-md)',
                    border: '1px solid var(--color-border-strong)', backgroundColor: 'var(--color-bg-subtle)',
                    color: 'var(--color-text-primary)', fontSize: '0.875rem',
                  }}
                />
                <p role="status" style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                  {startReadiness?.objectiveRequired
                    ? '1~500자의 한 줄로 입력하며 서버가 업무 기록에 저장합니다.'
                    : '서버가 이 프로젝트의 objective 저장을 사용하지 않으므로 요청에 넣지 않습니다.'}
                </p>

                <LongRunTimeoutField
                  id="studio-long-run-timeout"
                  value={longRunTimeout}
                  onChange={setLongRunTimeout}
                  limits={longRunLimits}
                />
                {startReadiness?.blockedBy.includes('long_runs_closed') && (
                  <p role="status" data-testid="studio-long-runs-closed">
                    운영자가 새 긴 작업 시작을 차단했습니다. 실행 시간을 늘린 새 작업을 시작할 수 없습니다.
                  </p>
                )}
                {startReadiness && (
                  <p data-testid="studio-start-profile" style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                    서버 승인 프로필: {startReadiness.profile.name} · 노드 {startReadiness.profile.nodeId} · {startReadiness.approvalMode === 'single-operator' ? SINGLE_OPERATOR_LABEL : <>필수 승인 {startReadiness.requiredApprovals}명</>}
                  </p>
                )}
              </div>

              <label>
                <input type="checkbox" data-testid="studio-start-terminal"
                  disabled={!terminal.available || !startReadiness?.canPrepare}
                  checked={withTerminal && terminal.available}
                  onChange={(event) => setWithTerminal(event.target.checked)} />
                터미널로 실행
              </label>
              {!terminal.available && <p data-testid="studio-terminal-reason">{terminal.reason}</p>}
              {startReadinessError ? (
                <div role="alert" data-testid="studio-start-readiness-error">
                  실행 준비 상태를 확인하지 못했습니다: {startReadinessError}
                </div>
              ) : startReadiness && !startReadiness.canPrepare ? (
                <div role="status" data-testid="studio-start-readiness-blocked">
                  실행 준비 요청 보류:
                  <StartBlockReasons codes={startReadiness.blockedBy} />
                  {startReadiness.operatorCommand && (
                    <p data-testid="studio-start-operator-command">
                      운영자가 <code>{startReadiness.operatorCommand}</code> 명령을 실행해야 합니다. 실행한 뒤 다시 확인하세요.
                    </p>
                  )}
                </div>
              ) : null}
              {activeFile && programMissing && (
                <p role="alert" data-testid="studio-start-program-missing">
                  {activeFile.path} 파일은 서버가 허용한 프로그램({allowedPrograms?.map((command) => command.split('/').pop()).join(', ')})으로
                  실행할 수 없습니다. 실행할 수 있는 파일을 선택하세요.
                </p>
              )}
              <p data-testid="studio-start-approval-notice" style={{ fontSize: '0.8125rem', color: 'var(--color-status-degraded)' }}>
                이 값은 실행 승인이 아닙니다. 요청 뒤 {startsWithOne ? '운영자의 승인' : !startReadiness?.approvalMode && modeUnread ? '승인' : '두 사람의 승인'}과 서버의 최종 검사가 남아 있습니다.
              </p>

              <div style={{ display: 'flex', gap: '8px' }}>
                <Button
                  variant="primary"
                  data-testid="studio-run-prepare-button"
                  onClick={handleDispatchRun}
                  disabled={isExecuting || !startReadiness?.canPrepare || !currentUser?.tenantId || longRunTimeoutInvalid || programMissing || !activeFile}
                  style={{ padding: '8px 20px', fontWeight: 600 }}
                >
                  {isExecuting
                    ? '⏳ 실행 준비 요청 중...'
                    : startReadinessError
                    ? '🔒 실행 준비 불가 (조회 실패)'
                    : !startReadiness
                    ? '🔒 실행 준비 대기 (확인 중)'
                    : !startReadiness.canPrepare
                    ? '🔒 실행 준비 보류'
                    : '⚡ 실행 준비 요청 (Create + Prepare)'}
                </Button>
                <Button
                  variant="secondary"
                  data-testid="studio-start-readiness-refresh"
                  onClick={() => void loadStartReadiness()}
                  disabled={isCheckingStart || !selectedWorkspaceId}
                >
                  {isCheckingStart ? '확인 중...' : '준비 상태 다시 확인'}
                </Button>
                <Button
                  variant="secondary"
                  data-testid="studio-resume-prepare"
                  onClick={handlePrepareResume}
                  disabled={isExecuting || !canPrepareResume}
                  aria-describedby={canPrepareResume ? undefined : 'studio-resume-unsupported'}
                >
                  🔄 복구 Step 준비
                </Button>
              </div>
              {!canPrepareResume && (
                <p id="studio-resume-unsupported" data-testid="studio-resume-unsupported">
                  복구 대기 중(recovering)인 실행만 이어서 실행할 수 있습니다. 실패하거나 취소된 작업은 새 실행으로 다시 요청하세요.
                </p>
              )}
            </div>

            {dispatchError && (
              <div
                style={{
                  marginTop: '16px',
                  padding: '16px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: 'var(--radius-md)',
                  border: '1px solid var(--color-status-offline)',
                  color: 'var(--color-status-offline)',
                  fontSize: '0.875rem',
                }}
              >
                <div style={{ fontWeight: 700, marginBottom: '4px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span>❌ 원격 실행 요청 실패 (Execution Dispatch Failed)</span>
                </div>
                <div style={{ color: 'var(--color-text-primary)', marginTop: '4px' }}>{dispatchError}</div>
                <div style={{ marginTop: '8px', fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                  ※ Codex 원칙: 네트워크 오류 또는 원격 노드 미설치 시 가짜 Run 생성을 금지하고 실제 서버 상태를 보존합니다.
                </div>
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'space-between', borderTop: '1px solid var(--color-border-subtle)', paddingTop: '16px', marginTop: '20px' }}>
              <Button variant="secondary" onClick={() => setCurrentStep(2)}>
                ← 이전: 자원 배치 검토
              </Button>
              <Button variant="primary" onClick={() => setCurrentStep(4)}>
                실시간 로그 & 결과 확인 바로가기 →
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* STEP 4: 실행 상태, 실시간 로그 & 영수증/결과 확인 */}
      {currentStep === 4 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
          {activeRunId && (currentPreparedStart?.workload?.terminal && runWorkspaceId && runWorkspaceId === selectedWorkspaceId
            ? <RunTerminal key={activeRunId} projectId={selectedProjectId} workspaceId={selectedWorkspaceId} runId={activeRunId} />
            : (
              <div role="status" data-testid="studio-terminal-unavailable" className="studio-terminal-unavailable">
                {!currentPreparedStart || takingWorkspace ? <>
                  <span>{startUnread?.reason ?? '이 실행의 작업공간과 터미널 정보를 읽는 중입니다.'}</span>
                  {startUnread?.retry && (
                    <Button variant="secondary" size="sm" onClick={() => setStartReads((count) => count + 1)}>다시 확인</Button>
                  )}
                </> : !currentPreparedStart.workload?.terminal
                  ? <span>터미널 없이 준비한 실행이라 연결할 터미널이 없습니다.</span>
                  : !runWorkspaceId ? <span>서버의 준비 기록에 작업공간이 없어 터미널을 열 수 없습니다.</span>
                  : <>
                    <span>
                      이 실행의 작업공간은 <code>{runWorkspaceId}</code>입니다. {selectedWorkspaceId
                        ? <>지금은 <code>{selectedWorkspaceId}</code> 작업공간을 골라 두어 터미널을 보여 주지 않습니다.</>
                        : '보내지 않은 편집이 있어 작업공간을 자동으로 고르지 않았습니다.'}
                    </span>
                    <Button variant="secondary" size="sm" onClick={() => selectWorkspace(runWorkspaceId!)}>이 실행의 작업공간 고르기</Button>
                  </>}
              </div>
            ))}
          {/* Active Run Status & Actions Bar */}
          <div
            style={{
              padding: '20px 24px',
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              border: '1px solid var(--color-border-subtle)',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '16px' }}>
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                  <h2 style={{ fontSize: '1.25rem', fontWeight: 700 }}>
                    실행 세션: <code>{activeRunId || '미지정'}</code>
                  </h2>
                  <span
                    data-testid="studio-execution-status-badge"
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: '6px',
                      padding: '3px 10px',
                      borderRadius: 'var(--radius-sm)',
                      fontSize: '0.75rem',
                      fontWeight: 700,
                      backgroundColor: 'var(--color-bg-subtle)',
                      border: `1px solid ${
                        currentRun?.state === 'succeeded'
                          ? 'var(--color-status-online)'
                          : currentRun?.state === 'running'
                          ? 'var(--color-brand-hover)'
                          : currentRun?.state === 'awaiting_approval'
                          ? 'var(--color-status-degraded)'
                          : currentRun?.state === 'recovering'
                          ? 'var(--color-status-active)'
                          : currentRun?.state === 'cancelled'
                          ? 'var(--color-border-strong)'
                          : 'var(--color-status-offline)'
                      }`,
                      color:
                        currentRun?.state === 'succeeded'
                          ? 'var(--color-status-online)'
                          : currentRun?.state === 'running'
                          ? 'var(--color-brand-hover)'
                          : currentRun?.state === 'awaiting_approval'
                          ? 'var(--color-status-degraded)'
                          : currentRun?.state === 'recovering'
                          ? 'var(--color-status-active)'
                          : currentRun?.state === 'cancelled'
                          ? 'var(--color-status-neutral)'
                          : 'var(--color-status-offline)',
                    }}
                  >
                    {currentRun?.state === 'running' && (
                      <span
                        style={{
                          width: '8px',
                          height: '8px',
                          borderRadius: '50%',
                          backgroundColor: 'var(--color-brand-hover)',
                        }}
                      />
                    )}
                    {currentRun?.state ? currentRun.state.toUpperCase() : '상태 미관측'}
                  </span>
                  <StopConfirmationBadge result={shownResult} testId="studio-stop-confirmation" />
                  <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                    Attempt {currentRun?.attempt !== undefined ? `#${currentRun.attempt}` : '미관측'}
                  </span>
                  {currentRun?.version && (
                    <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontFamily: 'monospace' }}>
                      v{currentRun.version}
                    </span>
                  )}
                </div>
                <div style={{ fontSize: '0.875rem', color: 'var(--color-text-secondary)', marginTop: '4px' }}>
                  목표: <strong>{currentRun?.objective || '미관측'}</strong>
                </div>
                <StopConfirmationNote result={shownResult} testId="studio-stop-confirmation-note" />
                {timeLimitRunId !== null && timeLimitRunId === activeRunId && (
                  <TimeLimitNotice testId="studio-time-limit-notice" />
                )}
                {beforeExecutionReason(shownResult?.evidence?.action) && (
                  <p role="status" data-testid="studio-not-started-reason">
                    시작하지 않은 이유: {beforeExecutionReason(shownResult?.evidence?.action)}
                  </p>
                )}
                {shownResult?.state === 'scheduled' && currentRun?.state === 'scheduled' && (
                  <RunWaitNotice waiting={shownResult.waiting} testId="studio-wait-reason" />
                )}
                {shownResult?.longRun && (
                  <LongRunStatusPanel result={shownResult}
                    canCancel={project?.canRequest !== false && ['running', 'verifying'].includes(shownResult.state)} />
                )}
                {/* Node binding & Schedulable capacity note */}
                <div style={{ display: 'flex', gap: '12px', marginTop: '6px', fontSize: '0.75rem', color: 'var(--color-text-muted)', flexWrap: 'wrap' }}>
                  <span>🖥️ 바인딩 노드: <strong>{currentRun?.nodeId || selectedNodeId || '(미정)'}</strong> ({boundNode?.hostname || '미확인'})</span>
                  <span>🔒 격리 세부사항: 미관측</span>
                  {(currentRun?.stateUpdatedAt || artifactData?.stateUpdatedAt) && (
                    <span data-testid="studio-run-state-updated-at" style={{ color: 'var(--color-brand-hover)' }}>
                      실행 상태 갱신: {new Date(currentRun?.stateUpdatedAt || artifactData?.stateUpdatedAt || '').toLocaleString('ko-KR')}
                    </span>
                  )}
                  {artifactData?.completedAt && (
                    <span data-testid="studio-run-completed-at" style={{ color: 'var(--color-status-online)' }}>
                      실행 완료 시각: {new Date(artifactData.completedAt).toLocaleString('ko-KR')}
                    </span>
                  )}
                  <span style={{ color: boundNode?.observationOnly ? 'var(--color-status-degraded)' : (boundNode?.allocatableCores !== undefined ? 'var(--color-status-online)' : 'var(--color-text-muted)'), fontWeight: 600 }}>
                    ⚡ 노드 예약가능량: {boundNode?.observationOnly ? '0C (차단)' : (boundNode?.allocatableCores !== undefined ? `${boundNode.allocatableCores}C` : '미확인')}
                  </span>
                </div>
              </div>

              {/* Action Buttons */}
              <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={refreshActiveRun}
                  title="실행 상태 및 산출물 수신을 수동으로 새로고침합니다"
                >
                  🔄 상태 새로고침
                </Button>

                <Button
                  variant="secondary"
                  size="sm"
                  data-testid="artifact-action-download-btn"
                  onClick={handleDownloadArtifact}
                  disabled={isDownloadingArtifact || currentRun?.state === 'running' || !artifactData?.outputHash}
                  title={
                    currentRun?.state === 'running'
                      ? '실행 진행 중인 작업의 아티팩트는 다운로드할 수 없습니다 (실행 완료 후 활성화)'
                      : !artifactData?.outputHash
                      ? '생성된 산출물 다이제스트가 없어 다운로드할 수 없습니다'
                      : '실행 결과 아티팩트 매니페스트 및 Evidence를 다운로드합니다'
                  }
                >
                  {isDownloadingArtifact ? '⏳ 다운로드 중...' : '📥 결과 다운로드 (Artifact)'}
                </Button>

                <Button
                  variant="danger"
                  size="sm"
                  onClick={() => setShowCancelModal(true)}
                  disabled={currentRun?.state === 'succeeded' || currentRun?.state === 'cancelled'}
                >
                  ⏹️ 즉시 취소 (Cancel)
                </Button>

                <Button
                  variant="secondary"
                  size="sm"
                  data-testid="inspect-receipt-btn"
                  onClick={() => activeRunId && handleInspectReceipt(`rcp_${activeRunId}`)}
                  disabled={isLoadingReceipt || !activeRunId}
                >
                  🧾 영수증 & Evidence 대조
                </Button>

                {currentRun?.state === 'awaiting_approval' && onNavigateTab && (
                  <Button
                    variant="primary"
                    size="sm"
                    onClick={() => onNavigateTab('approvals', currentRun.id)}
                  >
                    📋 승인 센터로 이동
                  </Button>
                )}

                {currentRun?.state === 'recovering' && (
                  <Button
                    variant="primary"
                    size="sm"
                    onClick={handlePrepareResume}
                  >
                    🔄 ADR-044 복구 Step 준비
                  </Button>
                )}

                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setCurrentStep(3)}
                >
                  ✏️ Studio에서 코드 수정
                </Button>
              </div>
            </div>

            {reclaimNotice && (
              <div
                role={reclaimNotice.type === 'error' ? 'alert' : 'status'}
                data-testid="reclaim-notice-banner"
                style={{
                  marginTop: '12px',
                  padding: '8px 12px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: `1px solid ${reclaimNotice.type === 'error' ? 'var(--color-status-offline)' : reclaimNotice.type === 'success' ? 'var(--color-status-online)' : 'var(--color-text-secondary)'}`,
                  borderRadius: 'var(--radius-sm)',
                  fontSize: '0.8125rem',
                  color: reclaimNotice.type === 'error' ? 'var(--color-status-offline)' : reclaimNotice.type === 'success' ? 'var(--color-status-online)' : 'var(--color-text-secondary)',
                }}
              >
                {reclaimNotice.message}
              </div>
            )}
          </div>

          {/* Governance Approval Attention & Action Card */}
          {startError && (
            <div role="alert" data-testid="studio-start-error" className="studio-start-error">
              <strong>{startError.title}</strong>
              <p>{startError.advice}</p>
              <p>서버 응답: {startError.detail}</p>
            </div>
          )}
          {currentRun?.state === 'awaiting_approval' && (
            <div
              style={{
                padding: '20px 24px',
                backgroundColor: 'var(--color-bg-subtle)',
                borderRadius: 'var(--radius-lg)',
                border: '1px solid var(--color-status-degraded)',
                boxShadow: 'var(--shadow-sm)',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: '16px' }}>
                <div style={{ flex: 1, minWidth: '280px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginBottom: '8px' }}>
                    <span style={{ fontSize: '1.25rem' }}>⚠️</span>
                    <h3 style={{ fontSize: '1.125rem', fontWeight: 700, color: 'var(--color-status-degraded)' }}>
                      거버넌스 승인 대기 중 (Awaiting Governance Approval)
                    </h3>
                    {matchedApproval?.riskLevel ? <RiskBadge level={matchedApproval.riskLevel} singleOperator={singleOperatorFacts(matchedApproval) !== null} /> : <span>위험도 미관측</span>}
                  </div>
                  <p style={{ fontSize: '0.875rem', color: 'var(--color-text-secondary)', marginBottom: '12px', lineHeight: 1.5 }}>
                    {matchedApproval?.policyReason || '원격 노드 실행 또는 특권 자원 접근 정책(Rule No. 304)에 따라 검토자의 승인이 완료되어야 실행이 재개됩니다.'}
                  </p>

                  <div style={{ display: 'flex', gap: '16px', fontSize: '0.75rem', color: 'var(--color-text-muted)', flexWrap: 'wrap' }}>
                    <span>🆔 안건 ID: <code>{matchedApproval?.id ?? currentPreparedStart?.approval?.approvalId ?? '미관측'}</code></span>
                    <span>🔑 Idempotency Nonce: <code>{matchedApproval?.nonce ?? '승인 시 challenge 발급'}</code></span>
                    <span>🎯 대상: <strong>{matchedApproval?.target ?? currentPreparedStart?.workload.workspaceId ?? '미관측'}</strong></span>
                    <span data-testid="studio-start-approval-status">서버 승인 상태: {currentPreparedStart?.approval?.status ?? '확인 필요'}</span>
                    {matchedApproval?.expiresAt && (
                      <span>⏳ 만료 예정: {new Date(matchedApproval.expiresAt).toLocaleTimeString()}</span>
                    )}
                  </div>
                </div>

                <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
                  <Button
                    data-testid="studio-start-approval-refresh"
                    onClick={async () => {
                      setStartError(null);
                      const { error, latest } = await refreshPreparedStart();
                      if (error && latest) setStartError({ ...startRefusal(error), title: '승인 상태를 확인하지 못했습니다' });
                    }}
                  >
                    승인 상태 다시 확인
                  </Button>
                  {currentPreparedStart?.approval?.status === 'approved' && (
                    <Button
                      variant="primary"
                      data-testid="studio-start-enqueue-button"
                      disabled={isEnqueueingStart}
                      onClick={handleEnqueueStart}
                    >
                      {isEnqueueingStart ? '시작 접수 중...' : '승인된 작업 시작 접수'}
                    </Button>
                  )}
                  {matchedApproval && <Button onClick={() => onNavigateTab?.('approvals')}>
                    작업 내용 확인 및 승인
                  </Button>}
                  {onReject && matchedApproval && (
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={async () => {
                        const reason = prompt('승인 반려 사유를 입력하십시오:', '개발자 요청으로 Studio에서 반려');
                        if (reason && reason.trim()) {
                          try {
                            await onReject(matchedApproval.id, reason.trim());
                            refreshActiveRun();
                            onRefreshRuns?.();
                          } catch {
                            // Error alert handled by onReject
                          }
                        }
                      }}
                    >
                      ✕ 반려 (Reject)
                    </Button>
                  )}
                  {onNavigateTab && (
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => onNavigateTab('approvals', matchedApproval?.id)}
                    >
                      📋 승인 센터 상세 보기 →
                    </Button>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* Dedicated Output Artifact & Verified Evidence Card */}
          <div
            style={{
              padding: '20px 24px',
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              border: '1px solid var(--color-border-subtle)',
              boxShadow: 'var(--shadow-sm)',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', flexWrap: 'wrap', gap: '12px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' }}>
                <h3 style={{ fontSize: '1.0625rem', fontWeight: 600, margin: 0 }}>
                  📦 실행 산출물 및 불변 증거 (Output Artifact & Verified Evidence)
                </h3>
                {artifactData?.fallbackUsed && (
                  <span
                    data-testid="artifact-fallback-badge"
                    style={{
                      padding: '2px 6px',
                      borderRadius: '4px',
                      backgroundColor: 'var(--color-bg-subtle)',
                      border: '1px solid var(--color-status-degraded)',
                      color: 'var(--color-status-degraded)',
                      fontSize: '0.6875rem',
                      fontWeight: 600,
                    }}
                  >
                    404 호환 폴백: /artifacts
                  </span>
                )}
                <span
                  style={{
                    padding: '2px 8px',
                    borderRadius: 'var(--radius-sm)',
                    fontSize: '0.75rem',
                    fontWeight: 700,
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: `1px solid ${
                      currentRun?.state === 'succeeded' && Boolean(artifactData?.verifiedEvidenceId) && !artifactData?.fallbackUsed
                        ? 'var(--color-status-online)'
                        : currentRun?.state === 'running'
                        ? 'var(--color-brand-hover)'
                        : 'var(--color-status-degraded)'
                    }`,
                    color:
                      currentRun?.state === 'succeeded' && Boolean(artifactData?.verifiedEvidenceId) && !artifactData?.fallbackUsed
                        ? 'var(--color-status-online)'
                        : currentRun?.state === 'running'
                        ? 'var(--color-brand-hover)'
                        : 'var(--color-status-degraded)',
                  }}
                >
                  {currentRun?.state === 'succeeded' && Boolean(artifactData?.verifiedEvidenceId) && !artifactData?.fallbackUsed
                    ? '✓ 산출물 검증 완료 (Output Verified)'
                    : artifactData?.fallbackUsed
                    ? '⚠️ 산출물 아티팩트 폴백 (Artifact Fallback / UNVERIFIED)'
                    : currentRun?.state === 'succeeded'
                    ? '⚠️ 실행 완료 · 출력 무결성 미검증 (Completed / UNVERIFIED)'
                    : currentRun?.state === 'running'
                    ? '⏳ 실행 중 - 산출물 생성 대기'
                    : '⚠️ 실행 종료/스냅샷 확보'}
                </span>
              </div>

              <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setShowArtifactInspector((prev) => !prev)}
                >
                  {showArtifactInspector ? '▲ JSON 접기' : '🔍 산출물 JSON 인스펙터'}
                </Button>
                <Button
                  variant="primary"
                  size="sm"
                  data-testid="artifact-raw-download-btn"
                  onClick={() => handleDownloadRawFile()}
                  disabled={isDownloadingArtifact || isLoadingArtifact || currentRun?.state === 'running' || !artifactData?.outputHash}
                  title={
                    currentRun?.state === 'running'
                      ? '실행 진행 중인 작업의 산출물 파일은 다운로드할 수 없습니다 (실행 완료 후 활성화)'
                      : !artifactData?.outputHash
                      ? '산출물 다이제스트가 아직 준비되지 않았습니다'
                      : '실행 커널이 생성한 실제 산출물 파일 바이트를 다운로드합니다'
                  }
                >
                  {isDownloadingArtifact ? '⏳ 다운로드 중...' : '📥 결과 파일 다운로드 (Bytes)'}
                </Button>
                {outputFiles?.runId === activeRunId && outputFiles.paths.map((path) => (
                  <Button key={path} variant="secondary" size="sm" data-testid={`studio-output-${path}`}
                    disabled={isDownloadingArtifact} onClick={() => handleDownloadRawFile(path)}>
                    {path}
                  </Button>
                ))}
                <Button
                  variant="secondary"
                  size="sm"
                  data-testid="artifact-meta-download-btn"
                  onClick={handleDownloadArtifact}
                  disabled={isDownloadingArtifact || isLoadingArtifact || currentRun?.state === 'running' || !artifactData?.outputHash}
                  title={
                    currentRun?.state === 'running'
                      ? '실행 진행 중인 작업의 아티팩트는 다운로드할 수 없습니다 (실행 완료 후 활성화)'
                      : !artifactData?.outputHash
                      ? '산출물 다이제스트가 아직 준비되지 않았습니다'
                      : '실행 영수증과 검증 다이제스트를 포함한 JSON 매니페스트를 다운로드합니다'
                  }
                >
                  📜 영수증 메타 (.json)
                </Button>
              </div>
            </div>

            {artifactError && (
              <div
                role="alert"
                data-testid="artifact-error-banner"
                style={{
                  padding: '10px 14px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-offline)',
                  borderRadius: 'var(--radius-md)',
                  color: 'var(--color-status-offline)',
                  marginBottom: '16px',
                  fontSize: '0.8125rem',
                }}
              >
                ⚠️ 산출물 조회 오류: {artifactError}
              </div>
            )}

            {/* 4-Column Key Verification Evidence Grid */}
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))',
                gap: '12px',
                marginBottom: showArtifactInspector ? '16px' : '0',
              }}
            >
              <div
                style={{
                  padding: '12px 14px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: 'var(--radius-md)',
                  border: '1px solid var(--color-border-subtle)',
                }}
              >
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
                  산출물 다이제스트 (Output Hash)
                </div>
                <div style={{ fontFamily: 'monospace', fontSize: '0.8125rem', wordBreak: 'break-all', fontWeight: 600, color: 'var(--color-text-primary)' }}>
                  {artifactData?.outputHash ? (
                    artifactData.outputHash
                  ) : currentRun?.state === 'running' ? (
                    <span style={{ color: 'var(--color-brand-hover)' }}>⏳ 생성 대기 중 (실행 진행 중)</span>
                  ) : (
                    <span style={{ color: 'var(--color-text-muted)' }}>{currentRun && ['cancelled', 'failed'].includes(currentRun.state) ? '확인된 산출물 없음 (끝난 실행)' : '미확인 (서버 응답 대기)'}</span>
                  )}
                </div>
              </div>

              <div
                style={{
                  padding: '12px 14px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: 'var(--radius-md)',
                  border: '1px solid var(--color-border-subtle)',
                }}
              >
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
                  산출물 크기 및 포맷
                </div>
                <div style={{ fontSize: '0.875rem', fontWeight: 600, color: 'var(--color-text-primary)' }}>
                  {artifactData?.outputSizeBytes !== undefined ? (
                    `${artifactData.outputSizeBytes.toLocaleString()} Bytes · application/json`
                  ) : (
                    '-'
                  )}
                </div>
                <div style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', marginTop: '2px' }}>
                  엔트리포인트: <code>{artifactData?.entrypoint || '미관측'}</code>
                </div>
              </div>

              <div
                style={{
                  padding: '12px 14px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: 'var(--radius-md)',
                  border: '1px solid var(--color-border-subtle)',
                }}
              >
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
                  불변 검증 증거 식별자 (Evidence ID)
                </div>
                <div style={{ fontFamily: 'monospace', fontSize: '0.8125rem', fontWeight: 600, color: artifactData?.verifiedEvidenceId ? 'var(--color-status-online)' : 'var(--color-text-muted)' }}>
                  {artifactData?.verifiedEvidenceId ? (
                    artifactData.verifiedEvidenceId
                  ) : currentRun?.state === 'running' ? (
                    <span style={{ color: 'var(--color-brand-hover)' }}>⏳ 미발행 (실행 완료 후 생성)</span>
                  ) : (
                    '미발행 (실행 완료 후 생성)'
                  )}
                </div>
                <div style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', marginTop: '2px' }}>
                  불변 보존 정책: shard-completion:v1
                </div>
              </div>

              <div
                style={{
                  padding: '12px 14px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: 'var(--radius-md)',
                  border: '1px solid var(--color-border-subtle)',
                }}
              >
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
                  프로세스 종료 및 영수증 대조
                </div>
                <div style={{ fontSize: '0.875rem', fontWeight: 600, color: currentRun?.state === 'succeeded' ? 'var(--color-status-online)' : 'var(--color-text-primary)' }}>
                  exitCode: {selectedReceipt?.exitCode ?? (stopReceipt?.exitCode ?? artifactData?.exitCode ?? (currentRun?.state === 'running' ? 'N/A (실행 중)' : '미확인'))}
                </div>
                <div style={{ fontSize: '0.6875rem', marginTop: '2px', fontWeight: 600 }}>
                  {selectedReceipt?.physicallyStopped || (currentRun as any)?.allPhysicallyStopped ? (
                    <span style={{ color: 'var(--color-status-online)' }}>✓ NodeStopReceipt 물리 정지 및 자원 반환 일치</span>
                  ) : (
                    <span style={{ color: 'var(--color-text-muted)' }}>{stopReceipt || typeof artifactData?.exitCode === 'number'
                      ? '정지 영수증 받음 · 자세한 내용은 영수증 & Evidence 대조에서 확인'
                      : shownResult && stopConfirmation(shownResult)?.state === 'unknown' ? '정지 영수증을 받을 수 없음'
                      : resultFinished && !shownResult.commandId && !shownResult.resourceReleasePending ? '기기로 보내지 않아 정지 영수증이 없음'
                      : '미수신 (정지 영수증 대기 중)'}</span>
                  )}
                </div>
                {stopReceipt && <div data-testid="studio-stop-receipt">{stopReceiptText(stopReceipt, !!shownResult?.longRun)}</div>}
                {resultFinished && !shownResult.output && <div data-testid="studio-output-missing">결과 파일 없음</div>}
              </div>
            </div>

            {/* Expandable Artifact JSON Inspector */}
            {showArtifactInspector && (
              <div
                style={{
                  padding: '16px',
                  backgroundColor: 'var(--color-bg-canvas)',
                  borderRadius: 'var(--radius-md)',
                  border: '1px solid var(--color-border-subtle)',
                  fontSize: '0.8125rem',
                  fontFamily: 'Consolas, Monaco, "Courier New", monospace',
                  color: 'var(--color-text-primary)',
                  maxHeight: '320px',
                  overflowY: 'auto',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', color: 'var(--color-text-secondary)', marginBottom: '8px', fontSize: '0.75rem' }}>
                  <span>Artifact Manifest & Evidence Inspection ({activeRunId})</span>
                  <span>application/json</span>
                </div>
                <pre style={{ margin: 0 }}>
                  {JSON.stringify(
                    {
                      runId: activeRunId,
                      projectId: selectedProjectId,
                      workspaceId: runWorkspaceId,
                      stateUpdatedAt: currentRun?.stateUpdatedAt || artifactData?.stateUpdatedAt || null,
                      completedAt: artifactData?.completedAt || null,
                      exportedAt: artifactData?.exportedAt || null,
                      manifest: artifactData ? {
                        entrypoint: artifactData.entrypoint || null,
                        outputDigest: artifactData.outputHash || null,
                        outputSizeBytes: artifactData.outputSizeBytes ?? null,
                        verifiedEvidenceId: artifactData.verifiedEvidenceId || null,
                      } : null,
                      executionReceipt: selectedReceipt || null,
                    },
                    null,
                    2
                  )}
                </pre>
              </div>
            )}
          </div>

          {/* Live Real-time ANSI Console Stream */}
          <div
            style={{
              backgroundColor: 'var(--color-bg-canvas)',
              borderRadius: 'var(--radius-lg)',
              border: '1px solid var(--color-border-subtle)',
              overflow: 'hidden',
              boxShadow: 'var(--shadow-md)',
            }}
          >
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                padding: '10px 16px',
                backgroundColor: 'var(--color-bg-subtle)',
                borderBottom: '1px solid var(--color-border-subtle)',
                fontSize: '0.8125rem',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', color: 'var(--color-text-secondary)' }}>
                <span style={{ width: '8px', height: '8px', borderRadius: '50%', backgroundColor: 'var(--color-status-online)' }} />
                <span>실시간 ANSI 로그 스트림 (Control Plane SSE)</span>
              </div>

              <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: '4px', color: 'var(--color-text-secondary)', cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={autoScroll}
                    onChange={(e) => setAutoScroll(e.target.checked)}
                  />
                  자동 스크롤
                </label>
                <button
                  onClick={() => setLogs([])}
                  style={{
                    background: 'none',
                    border: 'none',
                    color: 'var(--color-text-secondary)',
                    cursor: 'pointer',
                    fontSize: '0.75rem',
                  }}
                >
                  지우기
                </button>
              </div>
            </div>

            <div
              ref={logContainerRef}
              style={{
                padding: '16px',
                height: '320px',
                overflowY: 'auto',
                fontFamily: 'Consolas, Monaco, "Courier New", monospace',
                fontSize: '0.8125rem',
                lineHeight: 1.6,
                color: 'var(--color-text-primary)',
              }}
            >
              {logs.map((log, index) => {
                const color =
                  log.level === 'SUCCESS'
                    ? 'var(--color-status-online)'
                    : log.level === 'ERROR'
                    ? 'var(--color-status-offline)'
                    : log.level === 'WARN'
                    ? 'var(--color-status-degraded)'
                    : 'var(--color-brand-hover)';
                return (
                  <div key={index} style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
                    <span style={{ color: 'var(--color-text-secondary)', marginRight: '8px' }}>[{log.timestamp}]</span>
                    <span style={{ color, fontWeight: 600, marginRight: '8px' }}>[{log.level}]</span>
                    <span>{log.message}</span>
                  </div>
                );
              })}
            </div>
          </div>

          <section data-testid="studio-result-details-unobserved" role="status" style={{ padding: '16px 20px', backgroundColor: 'var(--color-bg-surface)', borderRadius: 'var(--radius-lg)', border: '1px solid var(--color-border-subtle)' }}>
            <h3 style={{ fontSize: '0.9375rem', fontWeight: 600, marginBottom: '8px' }}>격리·동결·모델 성능 관측</h3>
            <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-secondary)', margin: 0 }}>
              서버가 파일 권한, 동결 스냅샷, 재시도 상한, 추론 성능, 모델 적합성 점수나 계보 다이제스트를 제공하지 않았습니다. 확인되지 않은 수치와 검증 완료 상태는 표시하지 않습니다.
            </p>
          </section>

          <div style={{ display: 'flex', justifyContent: 'flex-start', borderTop: '1px solid var(--color-border-subtle)', paddingTop: '16px' }}>
            <Button variant="secondary" onClick={() => setCurrentStep(3)}>
              ← 이전: Studio 코드 편집으로 돌아가기
            </Button>
          </div>
        </div>
      )}

      {/* Cancel Run Modal */}
      {showCancelModal && (
        <div
          ref={cancelModalRef}
          role="dialog"
          data-testid="cancel-modal"
          aria-labelledby="cancel-title"
          aria-modal="true"
          onKeyDown={handleCancelKeyDown}
          tabIndex={-1}
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            backgroundColor: 'var(--color-bg-backdrop)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 100,
          }}
        >
          <div
            style={{
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              padding: '24px',
              maxWidth: '480px',
              width: '90%',
              border: '1px solid var(--color-border-subtle)',
              boxShadow: 'var(--shadow-lg)',
            }}
          >
            <h3 id="cancel-title" style={{ fontSize: '1.125rem', fontWeight: 600, marginBottom: '8px' }}>
              ⏹️ 실행 취소 확인
            </h3>
            <p style={{ fontSize: '0.875rem', color: 'var(--color-text-secondary)', marginBottom: '16px' }}>
              Run <code>{activeRunId}</code>의 취소를 요청합니다. 실제 장비 정지와 Lease 회수는 실행 결과에서 확인합니다.
            </p>
            {currentRun?.state === 'recovering' && (
              <p role="alert" data-testid="cancel-ends-resume">
                취소하면 이 실행은 다시 재개할 수 없습니다. 저장점부터 이어서 실행하려면 취소하지 말고 재개를 준비하세요.
              </p>
            )}
            <p style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginBottom: '20px' }}>
              서버는 취소 사유를 받지 않으며 현재 Run version과 멱등 키로 요청을 고정합니다.
            </p>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px' }}>
              <Button variant="secondary" onClick={() => setShowCancelModal(false)} disabled={isCancelling}>
                닫기
              </Button>
              <Button variant="danger" onClick={handleCancelSubmit} disabled={isCancelling}>
                {isCancelling ? '취소 처리 중...' : '즉시 취소 실행'}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* NodeStopReceipt & Evidence Reconciliation Modal */}
      {receiptModalOpen && selectedReceipt && (
        <div
          ref={receiptModalRef}
          role="dialog"
          data-testid="receipt-modal"
          aria-labelledby="receipt-title"
          aria-modal="true"
          onKeyDown={handleReceiptKeyDown}
          tabIndex={-1}
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            backgroundColor: 'var(--color-bg-backdrop)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 100,
          }}
        >
          <div
            style={{
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              padding: '24px',
              maxWidth: '640px',
              width: '90%',
              border: '1px solid var(--color-border-subtle)',
              boxShadow: 'var(--shadow-lg)',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '16px' }}>
              <div>
                <h3 id="receipt-title" style={{ fontSize: '1.125rem', fontWeight: 600 }}>
                  🧾 Node 정지 영수증 (NodeStopReceipt) 대조
                </h3>
                <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontFamily: 'monospace' }}>
                  {selectedReceipt.receiptId}
                </span>
              </div>
              <Button variant="ghost" size="sm" onClick={() => setReceiptModalOpen(false)}>
                ✕
              </Button>
            </div>

            {/* ADR-028/041 Warning Callout */}
            <div
              style={{
                padding: '12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-degraded)',
                borderRadius: 'var(--radius-md)',
                fontSize: '0.8125rem',
                color: 'var(--color-status-degraded)',
                marginBottom: '16px',
              }}
            >
              <strong>⚠️ ADR-028 / ADR-041 정지 영수증 vs 응용 성공 분리 원칙:</strong>
              <div style={{ marginTop: '4px', fontSize: '0.75rem' }}>
                <code>exitCode: {selectedReceipt.exitCode}</code>는 물리적 프로세스가 멈췄음을 증명할 뿐, 워크로드의 기능적/의학적 합격(verified: true)을 의미하지 않습니다.
              </div>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '12px', fontSize: '0.8125rem', marginBottom: '16px' }}>
              <div>바인딩 노드: <strong>{selectedReceipt.nodeId}</strong></div>
              <div>실행 명령: <strong>{selectedReceipt.commandId}</strong></div>
              <div>물리 정지 확인: <strong style={{ color: selectedReceipt.physicallyStopped ? 'var(--color-status-online)' : 'var(--color-status-offline)' }}>{selectedReceipt.physicallyStopped ? '✓ Stopped' : 'Running'}</strong></div>
              <div>자원 회수 상태: <strong style={{ color: selectedReceipt.resourceReclaimed ? 'var(--color-status-online)' : 'var(--color-status-offline)' }}>{selectedReceipt.resourceReclaimed ? '✓ Reclaimed' : 'Pending'}</strong></div>
              <div>애플리케이션 검증: <strong style={{ color: selectedReceipt.verified ? 'var(--color-status-online)' : 'var(--color-status-degraded)' }}>{selectedReceipt.verified ? '✓ Application Verified' : 'Unverified'}</strong></div>
              <div>종료 시각: <strong>{new Date(selectedReceipt.stoppedAt).toLocaleTimeString()}</strong></div>
            </div>

            <div style={{ padding: '12px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-md)', fontSize: '0.75rem', marginBottom: '20px' }}>
              <div style={{ fontWeight: 600, marginBottom: '4px' }}>영수증 세부 메타데이터:</div>
              <div>• Supervisor: <code>{selectedReceipt.supervisorLabel || 'isolated_sandbox'}</code></div>
              <div>• 다이제스트: <code>{selectedReceipt.output?.sha256 || 'N/A'}</code> ({selectedReceipt.output?.sizeBytes ?? 0} Bytes)</div>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
              <Button variant="primary" onClick={() => setReceiptModalOpen(false)}>
                확인 완료
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
