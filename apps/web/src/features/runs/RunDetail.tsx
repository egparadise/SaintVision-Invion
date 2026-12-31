import { ResumeProgress } from '@/features/runs/ResumeProgress';
import { ResumeSource } from '@/features/runs/ResumeSource';
import { workspaceProblem } from '@/shared/api/workspaceProblem';
import React, { useState, useEffect, useRef } from 'react';
import { RunItem, RunState, ShardExecutionItem, NodeStopReceiptView, RunResultView, RunLogView, RunArtifactList, RunAttemptList, ShardObservation, ModelRetryPrepareResult } from '@/contracts/types';
import { Button } from '@/shared/ui/Button';
import { useModalA11y } from '@/shared/ui/useModalA11y';
import { apiClient, ApiError, getAuthToken } from '@/shared/api/client';
import { saveBlob } from '@/shared/utils/saveBlob';
import { cancelKernelRun, cancelProblem } from '@/shared/api/kernelMutations';
import { fetchShardObservationIfSplit, shardRows, shardRefreshNotice } from '@/shared/api/shardObservation';
import { fetchRunLogs } from '@/shared/api/runLogObservation';
import { downloadAndVerifyArtifact, fetchRunArtifacts } from '@/shared/api/runArtifactObservation';
import { fetchRunAttempts } from '@/shared/api/runAttemptObservation';
import { prepareModelRetry, formatModelRetryProblem } from '@/shared/api/modelRetry';
import { SealRecordPanel } from './SealRecordPanel';
import { LongRunStatusPanel } from './LongRunStatusPanel';
import { RunWaitNotice } from './RunWaitNotice';
import { TimeLimitNotice } from './TimeLimitNotice';
import { awaitsReceipt, finishedRunText, readStopReceipt, stopConfirmation } from './stopReceipt';
import { StopConfirmationBadge, StopConfirmationNote } from './StopConfirmationBadge';
import { beforeExecutionReason } from './beforeExecution';
import { endedByTimeLimit, evaluateLongRunReconnect, isLongRunObservationComplete, LongRunNotice } from './longRunObservation';
import {
  createWorkspaceResumeOperation,
  currentResumption,
  submitWorkspaceResume,
  isSameResume,
  type WorkspaceResumeOperation,
} from '@/shared/api/workspaceResume';
import { answerRun, keepAnswer, openRun, runKey, setRunTask, useRunTask, type RunAnswer } from './runAnswers';

export interface RunDetailProps {
  run: RunItem;
  onBack: () => void;
  onNavigateEvidence?: (runId: string) => void;
  onNavigateApproval?: (runId: string) => void;
  onNavigateRun?: (runId: string) => void;
  onCancelRun?: (runId: string) => Promise<void>;
  onRefreshRun?: () => void;
  onOpenStudio?: (runId: string) => void;
  onOpenEditor?: (runId: string) => void;
}

const LIFECYCLE_STEPS: RunState[] = [
  'draft',
  'validated',
  'planned',
  'awaiting_approval',
  'scheduled',
  'running',
  'verifying',
  'succeeded',
];

/** What a waiting answer still says, by what the server holds now; null when the server shows otherwise. */
async function answerNow(projectId: string, runId: string, answer: RunAnswer): Promise<RunAnswer | null> {
  const run = `/v1/projects/${encodeURIComponent(projectId)}/runs`;
  if (answer.kind === 'resume' && answer.resumeId) {
    const held = await currentResumption(projectId, runId).then((now) => now.preparedResumeId === answer.resumeId, () => null);
    // Unread: say what the server answered at the time; the resume state below says it could not be read.
    return held === null || held !== answer.failed ? answer : null;
  }
  if (answer.kind === 'retry') {
    const child = answer.result.run;
    const state = await apiClient<{ runId?: string; state?: string }>(`${run}/${encodeURIComponent(child.runId)}`)
      .then((now) => (now?.runId === child.runId && now.state) || '확인 못 함', () => '확인 못 함');
    return { ...answer, result: { ...answer.result, run: { ...child, state: state as typeof child.state } } };
  }
  if (answer.kind === 'cancel-failed' || answer.kind === 'shard-cancel-failed') {
    const state = await apiClient<RunResultView>(`${run}/${encodeURIComponent(runId)}/result`).then((now) => now?.state, () => null);
    return state === 'cancelled' ? null : answer;
  }
  return answer;
}

export const RunDetail: React.FC<RunDetailProps> = ({
  run: listedRun,
  onBack,
  onNavigateEvidence,
  onNavigateApproval,
  onNavigateRun,
  onCancelRun,
  onRefreshRun,
  onOpenStudio,
  onOpenEditor,
}) => {
  const [activeTab, setActiveTab] = useState<'timeline' | 'logs' | 'artifacts' | 'explain' | 'shards' | 'attempts' | 'seal'>('timeline');
  const [showCancelModal, setShowCancelModal] = useState(false);
  const cancelModalOpen = useRef(false);
  cancelModalOpen.current = showCancelModal;
  const [shards, setShards] = useState<ShardExecutionItem[]>([]);
  const [shardObservation, setShardObservation] = useState<ShardObservation | null>(null);
  const [isLoadingShards, setIsLoadingShards] = useState(false);
  /** The server confirmed that this Run was never split into shards. */
  const [isUnsplitRun, setIsUnsplitRun] = useState(false);
  const [reclaimNotice, setReclaimNotice] = useState<{ type: 'success' | 'info' | 'error'; message: string } | null>(null);
  // The key an answer belongs to; the Run shown can change, and this detail can be closed, before it comes.
  const identity = runKey(listedRun.projectId, listedRun.id);
  const runIdentity = useRef('');
  runIdentity.current = identity;
  const isReclaiming = useRunTask(identity, 'reclaim') !== undefined;
  const isBulkCancelling = useRunTask(identity, 'cancel-shards') !== undefined;
  const isPreparingResume = useRunTask(identity, 'resume') !== undefined;
  const isCancelling = useRunTask(identity, 'cancel') !== undefined;
  const resumeOperationRef = useRef<WorkspaceResumeOperation | null>(null);
  const [resumeNotice, setResumeNotice] = useState<string | null>(null);
  const [selectedReceipt, setSelectedReceipt] = useState<NodeStopReceiptView | null>(null);

  const { containerRef: cancelModalRef, handleKeyDown: handleCancelKeyDown } = useModalA11y({
    isOpen: showCancelModal,
    onClose: () => setShowCancelModal(false),
  });

  const { containerRef: receiptModalRef, handleKeyDown: handleReceiptKeyDown } = useModalA11y({
    isOpen: Boolean(selectedReceipt),
    onClose: () => setSelectedReceipt(null),
  });
  const [isLoadingReceipt, setIsLoadingReceipt] = useState(false);
  const [logView, setLogView] = useState<RunLogView | null>(null);
  const [isLoadingLogs, setIsLoadingLogs] = useState(false);
  const [logError, setLogError] = useState<string | null>(null);
  const [artifactList, setArtifactList] = useState<RunArtifactList | null>(null);
  const [isLoadingArtifacts, setIsLoadingArtifacts] = useState(false);
  const [artifactError, setArtifactError] = useState<string | null>(null);
  const downloadingPath = useRunTask(identity, 'download') ?? null;
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [runResult, setRunResult] = useState<RunResultView | null>(null);
  // The result is read more often than the list. A finished Run never changes state again,
  // so once the result says it ended, a list that still says "running" is the older answer.
  const run: RunItem = runResult?.runId === listedRun.id && ['succeeded', 'failed', 'cancelled'].includes(runResult.state)
    ? { ...listedRun, state: runResult.state }
    : listedRun;
  const shownResult = runResult?.runId === listedRun.id ? runResult : null;
  const [runResultError, setRunResultError] = useState<string | null>(null);
  const [reconnectNotice, setReconnectNotice] = useState<LongRunNotice | null>(null);
  const [canRequest, setCanRequest] = useState<boolean | null>(null);
  const [cancelRequested, setCancelRequested] = useState(false);
  const runResultRef = useRef<RunResultView | null>(null);
  const beforeDisconnectRef = useRef<RunResultView | null>(null);
  const disconnectedAtRef = useRef<number | null>(null);
  const [attemptList, setAttemptList] = useState<RunAttemptList | null>(null);
  const [isLoadingAttempts, setIsLoadingAttempts] = useState(false);
  const [attemptError, setAttemptError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<{ type: 'error' | 'success' | 'info'; message: string } | null>(null);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const isPreparingRetry = useRunTask(identity, 'retry') !== undefined;
  const [retryResult, setRetryResult] = useState<ModelRetryPrepareResult | null>(null);
  const [retryError, setRetryError] = useState<string | null>(null);

  const hasObservedResources = Boolean(
    run.resourceRequest &&
    typeof run.resourceRequest.cpuMillis === 'number' &&
    run.resourceRequest.cpuMillis > 0 &&
    typeof run.resourceRequest.memoryBytes === 'number' &&
    run.resourceRequest.memoryBytes > 0
  );

  const downloadArtifact = async (path: string) => {
    setRunTask(identity, 'download', path);
    setDownloadError(null);
    try {
      const received = await downloadAndVerifyArtifact(run.projectId, run.id, path, undefined, getAuthToken());
      if (received.integrity !== 'verified') {
        throw new Error(received.integrity === 'mismatch'
          ? '받은 내용이 서버가 알린 해시와 달라 저장하지 않았습니다.'
          : '서버가 해시를 알려 주지 않아 저장하지 않았습니다.');
      }
      saveBlob(received.blob, path.split('/').pop() || received.fileName);
    } catch (error) {
      answerRun(identity, { kind: 'download-failed', message: `${path}: ${error instanceof Error ? error.message : '내려받지 못했습니다.'}` });
    } finally {
      setRunTask(identity, 'download');
    }
  };

  const handlePrepareModelRetry = async () => {
    if (!run.projectId) {
      setRetryError('프로젝트 식별자(projectId)가 없어 Model Retry를 요청할 수 없습니다. (위조 식별자 합성 방지)');
      return;
    }
    if (!hasObservedResources || !run.resourceRequest?.cpuMillis || !run.resourceRequest?.memoryBytes) {
      setRetryError('입력 사양 미관측: 부모 Run의 실제 자원 요구 사양(CPU/RAM)이 관측되지 않아 재시도 배치를 요청할 수 없습니다. (합성 기본값 금지)');
      return;
    }
    setRunTask(identity, 'retry', 'preparing');
    setRetryError(null);
    try {
      const result = await prepareModelRetry(
        run.projectId,
        run.id,
        {
          cpuMillis: run.resourceRequest.cpuMillis,
          memoryBytes: run.resourceRequest.memoryBytes,
          gpuCount: run.resourceRequest.gpuCount ?? 0,
          minVramBytes: run.resourceRequest.minVramBytes ?? 0,
          requiredBytes: run.resourceRequest.requiredBytes ?? 0,
          maxHostLoad: 0.8,
          runtime: 'container',
          policyVersion: 'model-retry:1',
          ttlSeconds: 30,
        },
        {
          runVersion: run.version,
        }
      );
      answerRun(identity, { kind: 'retry', result });
      onRefreshRun?.();
    } catch (err: any) {
      if (err instanceof ApiError && err.problem) {
        answerRun(identity, { kind: 'retry-failed', message: formatModelRetryProblem(err.problem, run.projectId) });
      } else {
        const detail = err?.problem?.detail || err?.detail || err?.message || 'Model Retry 요청 실패';
        answerRun(identity, { kind: 'retry-failed', message: `Model Retry 요청 실패: ${detail}` });
      }
    } finally {
      setRunTask(identity, 'retry');
    }
  };

  const handlePrepareResume = async () => {
    if (!run.projectId || !Number.isSafeInteger(run.version) || !Number.isSafeInteger(run.attempt) || (run.attempt ?? 0) < 1) {
      setResumeNotice('❌ 재개 준비 실패: 프로젝트·Run version·복원 attempt를 확인하지 못했습니다.');
      return;
    }
    setRunTask(identity, 'resume', 'preparing');
    let resumeId: string | undefined;
    try {
      const input = {
        projectId: run.projectId, runId: run.id,
        runVersion: run.version!, sourceAttempt: run.attempt!,
      };
      let operation = resumeOperationRef.current;
      if (!isSameResume(operation, input)) {
        operation = await createWorkspaceResumeOperation(input);
        if (runIdentity.current === identity) resumeOperationRef.current = operation;
      }
      resumeId = operation.resumeId;
      const prepared = await submitWorkspaceResume(operation);
      answerRun(identity, {
        kind: 'resume', failed: false, resumeId,
        message: `✓ Workspace 복원·checkout·재개 준비 완료: 승인 ${prepared.approval.approvalId}. 두 사람의 승인 후 재개 상태에서 실행하세요.`,
      });
      onRefreshRun?.();
    } catch (err: any) {
      const msg = err?.problem?.detail || err?.detail || err?.message || '재개 준비 요청 실패';
      answerRun(identity, { kind: 'resume', failed: true, resumeId, message: `❌ 재개 준비 실패: ${workspaceProblem(err, msg)}` });
    } finally {
      setRunTask(identity, 'resume');
    }
  };

  useEffect(() => {
    let mounted = true;
    setShards([]);
    setShardObservation(null);
    setIsUnsplitRun(false);
    setReclaimNotice(null);
    setRetryResult(null);
    setRetryError(null);
    setIsLoadingShards(true);
    fetchShardObservationIfSplit(run.projectId, run.id).then(result => {
      if (mounted) {
        setIsUnsplitRun(result === null);
        setShardObservation(result);
        setShards(result ? shardRows(result) : []);
      }
    }).catch(() => {
      if (mounted) setReclaimNotice({ type: 'error', message: '샤드 상태를 확인하지 못했습니다. 권한과 연결 상태를 확인하세요.' });
    }).finally(() => {
      if (mounted) setIsLoadingShards(false);
    });
    return () => { mounted = false; };
  }, [run.id, run.projectId]);

  useEffect(() => {
    let mounted = true;
    if (activeTab === 'logs') {
      if (!run.projectId) {
        setIsLoadingLogs(false);
        setLogError('실행에 연결된 프로젝트 식별자(projectId)가 없어 로그를 조회할 수 없습니다.');
        return;
      }
      setIsLoadingLogs(true);
      setLogError(null);
      fetchRunLogs(run.projectId, run.id)
        .then((res) => {
          if (mounted) setLogView(res);
        })
        .catch((err) => {
          if (mounted) setLogError(err?.message || '로그 조회 실패');
        })
        .finally(() => {
          if (mounted) setIsLoadingLogs(false);
        });
    }
    return () => {
      mounted = false;
    };
  }, [activeTab, run.id, run.projectId]);

  useEffect(() => {
    setRunResult(null);
    runResultRef.current = null;
    beforeDisconnectRef.current = null;
    disconnectedAtRef.current = null;
    setRunResultError(null);
    setReconnectNotice(null);
    setCanRequest(null);
    setCancelRequested(false);
    setLogView(null);
    setLogError(null);
    setArtifactList(null);
    setArtifactError(null);
    setDownloadError(null);
    setAttemptList(null);
    setAttemptError(null);
    setShards([]);
    setShardObservation(null);
    resumeOperationRef.current = null;
    setResumeNotice(null);
    setActionNotice(null);
    setShowCancelModal(false);
    setCancelError(null);
  }, [run.id, run.projectId]);

  const showAnswer = (answer: RunAnswer) => {
    if (answer.kind === 'resume') setResumeNotice(answer.message);
    else if (answer.kind === 'retry') setRetryResult(answer.result);
    else if (answer.kind === 'retry-failed') setRetryError(answer.message);
    else if (answer.kind === 'download-failed') setDownloadError(answer.message);
    else if (answer.kind === 'cancel-sent') {
      setCancelRequested(true);
      setShowCancelModal(false);
      setActionNotice({ type: 'success', message: `✓ Run (${run.id}) 취소 요청이 전달되었습니다. 장비 정지는 결과 상태로 확인합니다.` });
    } else if (answer.kind === 'cancel-failed') {
      if (answer.denied) setCanRequest(false);
      if (!cancelModalOpen.current) setActionNotice({ type: 'error', message: `❌ ${answer.message}` });
      if (answer.denied) setShowCancelModal(false);
      setCancelError(answer.detail);
    } else setActionNotice({ type: 'error', message: answer.message });
  };
  const showAnswerRef = useRef(showAnswer);
  showAnswerRef.current = showAnswer;

  // Runs after the resets above. An answer that waited is compared with what the server holds now.
  useEffect(() => {
    const show = async (answer: RunAnswer, late: boolean) => {
      const current = late ? await answerNow(run.projectId, run.id, answer) : answer;
      if (!current) return;
      if (!late || (runIdentity.current === identity && shown)) showAnswerRef.current(current);
      else keepAnswer(identity, answer);
    };
    let shown = true;
    const close = openRun(identity, (answer, late) => { void show(answer, late); });
    return () => { shown = false; close(); };
  }, [identity, run.id, run.projectId]);

  useEffect(() => {
    if (!run.projectId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    const load = async () => {
      try {
        const res = await apiClient<RunResultView>(`/v1/projects/${encodeURIComponent(run.projectId)}/runs/${encodeURIComponent(run.id)}/result`);
        if (!active) return;
        failures = 0;
        runResultRef.current = res;
        setRunResult(res);
        setRunResultError(null);
        // A revoked Node answers no more: its session stays open in the records, but nothing new can come.
        if (stopConfirmation(res)?.state === 'unknown') return;
        // The Node's stop receipt can follow the end of the Run, so the page keeps reading until it is there.
        if (!isLongRunObservationComplete(res)) timer = setTimeout(load, 2000);
        else if (awaitsReceipt(res)) timer = setTimeout(load, 5000);
      } catch (error) {
        if (!active) return;
        if (error instanceof ApiError && error.problem.status === 403) {
          runResultRef.current = null;
          setRunResult(null);
          setReconnectNotice(null);
          setCanRequest(false);
          setShowCancelModal(false);
          setLogView(null);
          setArtifactList(null);
          setAttemptList(null);
          setShardObservation(null);
          setShards([]);
          setRunResultError('작업 결과를 볼 권한이 없습니다. 이전 작업 내용은 표시하지 않습니다.');
          return;
        }
        const stale = runResultRef.current
          ? '마지막으로 읽은 값이며 지금은 확인하지 못했습니다.'
          : '작업 상태를 확인하지 못했습니다.';
        if (error instanceof ApiError && error.problem.status === 401) {
          setRunResultError(`${stale} 로그인이 만료되어 반복 조회를 멈췄습니다. 다시 로그인한 뒤 확인하세요.`);
          return;
        }
        const reason = error instanceof ApiError && error.problem.status === 404
          ? 'Run 결과를 찾지 못했습니다.'
          : '작업 상태 조회에 실패했습니다.';
        failures += 1;
        setRunResultError(`${stale} ${reason} 잠시 후 다시 확인합니다.`);
        timer = setTimeout(load, Math.min(30_000, 2000 * (2 ** Math.min(failures, 4))));
      }
    };
    void load();
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [run.id, run.projectId, run.version]);

  useEffect(() => {
    if (!run.projectId) return;
    let active = true;
    apiClient(`/v1/projects/${encodeURIComponent(run.projectId)}/execution-limits`)
      .then(() => { if (active) setCanRequest(true); })
      .catch((error) => {
        if (!active) return;
        const denied = error instanceof ApiError && error.problem.status === 403;
        setCanRequest(denied ? false : null);
        if (denied) setShowCancelModal(false);
      });
    return () => { active = false; };
  }, [run.id, run.projectId]);

  useEffect(() => {
    runResultRef.current = runResult;
  }, [runResult]);

  useEffect(() => {
    if (!run.projectId) return;
    let active = true;
    const offline = () => {
      beforeDisconnectRef.current = runResultRef.current;
      disconnectedAtRef.current = performance.now();
      setReconnectNotice({ kind: 'info', text: '사용자 네트워크 연결이 끊겼습니다. 작업을 새로 만들지 않고 기존 상태를 보존합니다.' });
    };
    const online = async () => {
      if (disconnectedAtRef.current === null) return;
      const disconnectedAt = disconnectedAtRef.current;
      try {
        const after = await apiClient<RunResultView>(`/v1/projects/${encodeURIComponent(run.projectId)}/runs/${encodeURIComponent(run.id)}/result`);
        if (!active) return;
        runResultRef.current = after;
        setRunResult(after);
        setRunResultError(null);
        setReconnectNotice(evaluateLongRunReconnect(
          beforeDisconnectRef.current, after, disconnectedAt, performance.now(),
        ));
        disconnectedAtRef.current = null;
      } catch (error) {
        if (!active) return;
        if (error instanceof ApiError && error.problem.status === 403) {
          runResultRef.current = null;
          setRunResult(null);
          setReconnectNotice(null);
          setCanRequest(false);
          setShowCancelModal(false);
          setLogView(null);
          setArtifactList(null);
          setAttemptList(null);
          setShardObservation(null);
          setShards([]);
          setRunResultError('작업 결과를 볼 권한이 없습니다. 이전 작업 내용은 표시하지 않습니다.');
          return;
        }
        const stale = runResultRef.current
          ? '마지막으로 읽은 값이며 지금은 확인하지 못했습니다.'
          : '작업 상태를 확인하지 못했습니다.';
        if (error instanceof ApiError && error.problem.status === 401) {
          setRunResultError(`${stale} 로그인이 만료되었습니다. 다시 로그인한 뒤 확인하세요.`);
        } else {
          setRunResultError(`${stale} 네트워크 복귀 후 상태 조회에 실패했습니다.`);
        }
        setReconnectNotice({
          kind: 'error',
          text: '네트워크는 복구됐지만 기존 작업 상태를 확인하지 못했습니다. 새 작업은 만들지 않았습니다.',
        });
      }
    };
    window.addEventListener('offline', offline);
    window.addEventListener('online', online);
    return () => {
      active = false;
      window.removeEventListener('offline', offline);
      window.removeEventListener('online', online);
    };
  }, [run.id, run.projectId]);

  useEffect(() => {
    let mounted = true;
    if (activeTab === 'artifacts') {
      if (!run.projectId) {
        setIsLoadingArtifacts(false);
        setArtifactError('실행에 연결된 프로젝트 식별자(projectId)가 없어 산출물을 조회할 수 없습니다.');
        return;
      }
      setIsLoadingArtifacts(true);
      setArtifactError(null);
      fetchRunArtifacts(run.projectId, run.id)
        .then((res) => {
          if (mounted) setArtifactList(res);
        })
        .catch((err) => {
          if (mounted) setArtifactError(err?.message || '산출물 조회 실패');
        })
        .finally(() => {
          if (mounted) setIsLoadingArtifacts(false);
        });
    }
    return () => {
      mounted = false;
    };
  }, [activeTab, run.id, run.projectId]);

  useEffect(() => {
    let mounted = true;
    if (activeTab === 'attempts') {
      if (!run.projectId) {
        setIsLoadingAttempts(false);
        setAttemptError('실행에 연결된 프로젝트 식별자(projectId)가 없어 시도 이력을 조회할 수 없습니다.');
        return;
      }
      setIsLoadingAttempts(true);
      setAttemptError(null);
      fetchRunAttempts(run.projectId, run.id)
        .then((res) => {
          if (mounted) setAttemptList(res);
        })
        .catch((err) => {
          if (mounted) setAttemptError(err?.message || '시도 이력 조회 실패');
        })
        .finally(() => {
          if (mounted) setIsLoadingAttempts(false);
        });
    }
    return () => {
      mounted = false;
    };
  }, [activeTab, run.id, run.projectId]);

  const refreshShardState = async () => {
    const result = await fetchShardObservationIfSplit(run.projectId, run.id);
    if (runIdentity.current !== identity) return;
    setIsUnsplitRun(result === null);
    setShardObservation(result);
    if (!result) {
      setShards([]);
      setReclaimNotice({ type: 'info', message: '샤드로 나누지 않은 실행이라 확인할 샤드가 없습니다. 정지와 자원 반환은 이 실행의 상태에서 확인하세요.' });
      return;
    }
    setShards(shardRows(result));
    setReclaimNotice({ type: result.allPhysicallyStopped ? 'success' : 'info', message: shardRefreshNotice(result) });
  };

  const handleBulkCancelShards = async () => {
    setRunTask(identity, 'cancel-shards', 'cancelling');
    try {
      await cancelKernelRun(run.projectId, run.id);
      await refreshShardState();
      onRefreshRun?.();
    } catch (e: any) {
      answerRun(identity, { kind: 'shard-cancel-failed', message: `❌ 샤드 취소 또는 상태 확인 실패: ${e.message || '서버 응답 오류'}` });
    } finally {
      setRunTask(identity, 'cancel-shards');
    }
  };

  const handleReclaimResources = async () => {
    setRunTask(identity, 'reclaim', 'reading');
    try {
      await refreshShardState();
      await onRefreshRun?.();
    } catch {
      // Only a reading: the Run opened since reads its own shards, and this one is read again when opened.
      if (runIdentity.current !== identity) return;
      setReclaimNotice({ type: 'error', message: '샤드 상태 새로고침에 실패했습니다. 마지막 확인 상태를 표시합니다.' });
    } finally {
      setRunTask(identity, 'reclaim');
    }
  };

  const handleInspectReceipt = async (receiptId: string) => {
    setIsLoadingReceipt(true);
    try {
      let receipt: NodeStopReceiptView | null = null;
      if (run.stopReceipt && ((run.stopReceipt as any).receiptId === receiptId || !receiptId)) {
        receipt = run.stopReceipt as NodeStopReceiptView;
      }
      if (!receipt) {
        const identity = runIdentity.current;
        const read = await readStopReceipt(run.projectId, run.id);
        if (runIdentity.current !== identity) return;
        if (read.error !== undefined) {
          setSelectedReceipt(null);
          setActionNotice({ type: 'error', message: `물리 정지 영수증(NodeStopReceipt) 조회 실패: ${read.error}` });
          return;
        }
        receipt = read.receipt;
      }
      if (!receipt) {
        setActionNotice({
          type: 'info',
          message: `ℹ️ 물리 정지 영수증(NodeStopReceipt) 조회: 실행(${run.id})의 영수증이 아직 발행되지 않았거나 서버에 보관되어 있지 않습니다.`,
        });
      }
      setSelectedReceipt(receipt);
    } catch (e: any) {
      setActionNotice({ type: 'error', message: `❌ 영수증 조회 실패: ${e.message || '통신 오류'}` });
    } finally {
      setIsLoadingReceipt(false);
    }
  };

  const canCancel =
    canRequest !== false && !cancelRequested &&
    !['succeeded', 'failed', 'cancelled'].includes(runResult?.runId === run.id ? runResult.state : run.state);

  const handleCancelSubmit = async () => {
    if (!onCancelRun) return;
    setRunTask(identity, 'cancel', 'cancelling');
    setCancelError(null);
    try {
      await onCancelRun(run.id);
      answerRun(identity, { kind: 'cancel-sent' });
    } catch (e: any) {
      answerRun(identity, {
        kind: 'cancel-failed', message: cancelProblem(e), detail: e.message || '취소 실패',
        denied: e instanceof ApiError && e.problem.status === 403,
      });
    } finally {
      setRunTask(identity, 'cancel');
    }
  };

  return (
    <div>
      {/* Action Feedback Notice Banner */}
      {actionNotice && (
        <div
          role={actionNotice.type === 'error' ? 'alert' : 'status'}
          data-testid={`run-action-${actionNotice.type}-notice`}
          style={{
            padding: '12px 16px',
            marginBottom: '16px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: `1px solid ${actionNotice.type === 'error' ? 'var(--color-status-offline)' : 'var(--color-brand-hover)'}`,
            borderRadius: 'var(--radius-md)',
            color: actionNotice.type === 'error' ? 'var(--color-status-offline)' : 'var(--color-brand-hover)',
            fontSize: '0.875rem',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <span>{actionNotice.message}</span>
          <button
            type="button"
            data-testid="close-action-notice-btn"
            onClick={() => setActionNotice(null)}
            style={{ background: 'none', border: 'none', color: 'inherit', cursor: 'pointer', fontSize: '1rem' }}
          >
            ×
          </button>
        </div>
      )}

      {/* Model Retry Error Alert */}
      {retryError && (
        <div
          role="alert"
          data-testid="model-retry-error-alert"
          style={{
            padding: '12px 16px',
            marginBottom: '16px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-offline)',
            borderRadius: 'var(--radius-md)',
            color: 'var(--color-status-offline)',
            fontSize: '0.875rem',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <span>{retryError}</span>
          <button
            type="button"
            data-testid="close-retry-error-btn"
            onClick={() => setRetryError(null)}
            style={{ background: 'none', border: 'none', color: 'inherit', cursor: 'pointer', fontSize: '1rem' }}
          >
            ×
          </button>
        </div>
      )}

      {/* Model Retry Success Banner with Honest Disclosure (requiresFrozenInputAndApproval: true) */}
      {retryResult && (
        <div
          role="status"
          data-testid="model-retry-success-banner"
          style={{
            padding: '16px 20px',
            marginBottom: '20px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-online)',
            borderRadius: 'var(--radius-md)',
            color: 'var(--color-text-secondary)',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
            <div>
              <h4 style={{ margin: '0 0 8px 0', color: 'var(--color-status-online)', fontSize: '1rem', fontWeight: 600 }}>
                ✓ Model Retry 배치 예약 준비 완료 (세대: Generation {retryResult.generation})
              </h4>
              <p style={{ margin: '0 0 8px 0', fontSize: '0.875rem', lineHeight: 1.5 }}>
                배치 예약만 준비됨 (신규 자식 Run: <code>{retryResult.run.runId}</code>, 상태: <code>{retryResult.run.state.toUpperCase()}</code>, 노드: <code>{retryResult.placement.nodeId}</code>, 리스 {retryResult.placement.leases.length}건) — 입력 동결과 거버넌스 승인은 별도 단계가 필요합니다 (<code>requiresFrozenInputAndApproval: true</code>).
              </p>
              <div
                style={{
                  padding: '8px 12px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderLeft: '3px solid var(--color-status-degraded)',
                  borderRadius: '4px',
                  fontSize: '0.8125rem',
                  color: 'var(--color-status-degraded)',
                  marginBottom: '12px',
                }}
              >
                ⚠️ <strong>정직 고지</strong>: 본 재시도는 자동 실행되지 않으며, 인공지능 거버넌스 2인 규칙에 따라 <strong>거버넌스 승인 센터(S04)의 정식 검토 및 승인이 완료된 후</strong> 스케줄링됩니다.
              </div>
            </div>
            <button
              type="button"
              data-testid="close-retry-success-btn"
              onClick={() => setRetryResult(null)}
              style={{ background: 'none', border: 'none', color: 'var(--color-text-muted)', cursor: 'pointer', fontSize: '1.25rem', marginLeft: '12px' }}
            >
              ×
            </button>
          </div>
          <div style={{ display: 'flex', gap: '8px', marginTop: '8px' }}>
            {onNavigateApproval && (
              <Button
                variant="primary"
                size="sm"
                data-testid="goto-approval-from-retry-btn"
                onClick={() => onNavigateApproval(retryResult.run.runId)}
              >
                🛡️ 승인 센터로 이동 (S04)
              </Button>
            )}
            {onNavigateRun && (
              <Button
                variant="secondary"
                size="sm"
                data-testid="goto-child-run-btn"
                onClick={() => onNavigateRun(retryResult.run.runId)}
              >
                📄 신규 Run 상세 보기
              </Button>
            )}
          </div>
        </div>
      )}

      {/* Top Header */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '20px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '16px' }}>
          <Button variant="ghost" size="sm" onClick={onBack}>
            ← 목록으로
          </Button>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <h2 style={{ fontSize: '1.25rem', fontWeight: 600 }}>
                Run 상세: <code>{run.id}</code>
              </h2>
              <span
                style={{
                  fontSize: '0.75rem',
                  padding: '2px 8px',
                  borderRadius: '12px',
                  fontWeight: 600,
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-brand-hover)',
                  color: 'var(--color-brand-hover)',
                }}
              >
                Attempt {run.attempt !== undefined ? `#${run.attempt}` : '미관측'} / 최대 {run.maxAttempts !== undefined ? `${run.maxAttempts}회` : '미관측'}
              </span>
              <span
                data-testid="run-detail-status-badge"
                style={{
                  fontSize: '0.75rem',
                  padding: '2px 8px',
                  borderRadius: '12px',
                  fontWeight: 600,
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: `1px solid ${
                    run.state === 'succeeded'
                      ? 'var(--color-status-online)'
                      : run.state === 'running'
                      ? 'var(--color-brand-hover)'
                      : run.state === 'awaiting_approval'
                      ? 'var(--color-status-degraded)'
                      : run.state === 'recovering'
                      ? 'var(--color-status-active)'
                      : run.state === 'cancelled'
                      ? 'var(--color-border-strong)'
                      : run.state === 'failed'
                      ? 'var(--color-status-offline)'
                      : 'var(--color-border-subtle)'
                  }`,
                  color:
                    run.state === 'succeeded'
                      ? 'var(--color-status-online)'
                      : run.state === 'running'
                      ? 'var(--color-brand-hover)'
                      : run.state === 'awaiting_approval'
                      ? 'var(--color-status-degraded)'
                      : run.state === 'recovering'
                      ? 'var(--color-status-active)'
                      : run.state === 'cancelled'
                      ? 'var(--color-status-neutral)'
                      : run.state === 'failed'
                      ? 'var(--color-status-offline)'
                      : 'var(--color-text-secondary)',
                }}
              >
                {run.state.toUpperCase()}
              </span>
              <StopConfirmationBadge result={shownResult} testId="run-stop-confirmation" />
            </div>
            <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginTop: '2px' }}>
              {run.objective ?? '작업 목적 미관측'}
              {run.frozenInputHash && (
                <span style={{ marginLeft: '12px', color: 'var(--color-brand-hover)', fontFamily: 'monospace' }}>
                  🔒 Frozen: {run.frozenInputHash.slice(0, 18)}... ({run.frozenInputSizeBytes !== undefined ? `${run.frozenInputSizeBytes} B` : '크기 미관측'})
                </span>
              )}
            </p>
            <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '4px', display: 'flex', gap: '12px', flexWrap: 'wrap' }}>
              <span data-testid="run-detail-created-at">
                생성: {run.createdAt ? new Date(run.createdAt).toLocaleString('ko-KR') : '미관측 (CreatedAt Absent)'}
              </span>
              {run.retryOfRunId && <span data-testid="run-detail-retry-of">재시도 (원래 실행: {run.retryOfRunId})</span>}
              {(run.stateUpdatedAt || runResult?.stateUpdatedAt || run.updatedAt) && (
                <span data-testid="run-state-updated-at" style={{ color: 'var(--color-brand-hover)' }}>
                  실행 상태 갱신: {new Date(run.stateUpdatedAt || runResult?.stateUpdatedAt || run.updatedAt!).toLocaleString('ko-KR')}
                </span>
              )}
              {(runResult?.completedAt || run.completedAt) ? (
                <span data-testid="run-detail-completed-at" style={{ color: run.state === 'succeeded' ? 'var(--color-status-online)' : 'var(--color-status-offline)' }}>
                  실행 완료 시각: {new Date(runResult?.completedAt || run.completedAt!).toLocaleString('ko-KR')}
                </span>
              ) : (run.state === 'succeeded' || run.state === 'failed') && (
                <span data-testid="run-detail-completed-at" style={{ color: run.state === 'succeeded' ? 'var(--color-status-online)' : 'var(--color-status-offline)' }}>
                  종료: {run.updatedAt ? new Date(run.updatedAt).toLocaleString('ko-KR') : '미관측 (UpdatedAt Absent)'}
                </span>
              )}
              {retryResult && (
                <div data-testid="retry-child-lineage-section" style={{ width: '100%', marginTop: '8px', fontSize: '0.8125rem', color: 'var(--color-brand-hover)' }}>
                  <span>루트: <code>{retryResult.rootRunId}</code></span>
                  <span style={{ margin: '0 8px' }}>•</span>
                  <span>부모: <code>{retryResult.parentRunId}</code></span>
                  <span style={{ margin: '0 8px' }}>•</span>
                  <span>세대: <strong>Gen {retryResult.generation}</strong></span>
                  <span style={{ margin: '0 8px' }}>•</span>
                  <span>자식 Run: <code>{retryResult.run.runId}</code> ({retryResult.run.state.toUpperCase()})</span>
                  <span style={{ margin: '0 8px' }}>•</span>
                  <span>노드: <code>{retryResult.placement.nodeId}</code></span>
                </div>
              )}
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', gap: '8px' }}>
          {run.state === 'recovering' && (
            <Button variant="primary" size="md" onClick={handlePrepareResume} disabled={isPreparingResume}>
              {isPreparingResume ? '준비 중...' : '🚀 재개 Step 승인 준비 (ADR-044)'}
            </Button>
          )}

          {run.state === 'failed' && (
            <Button
              variant="primary"
              size="md"
              data-testid="model-retry-prepare-btn"
              onClick={handlePrepareModelRetry}
              disabled={isPreparingRetry || !run.projectId || !hasObservedResources}
              title={
                !run.projectId
                  ? '프로젝트 미지정 실행 (재시도 불가)'
                  : !hasObservedResources
                  ? '입력 사양 미관측 (부모 Run의 자원 요구가 관측되지 않아 재시도 배치 예약 불가)'
                  : undefined
              }
            >
              {!hasObservedResources
                ? '입력 사양 미관측'
                : isPreparingRetry
                ? '⏳ 배치 예약 준비 중...'
                : '🔄 Model Retry 준비'}
            </Button>
          )}

          {run.state === 'awaiting_approval' && onNavigateApproval && (
            <Button variant="danger" size="md" onClick={() => onNavigateApproval(run.id)}>
              🚨 승인 검토 이동
            </Button>
          )}

          {canCancel && onCancelRun && (
            <Button variant="secondary" size="md" onClick={() => setShowCancelModal(true)}>
              ⛔ Run 취소 (S04)
            </Button>
          )}

          {onNavigateEvidence && (
            <Button variant="secondary" size="md" onClick={() => onNavigateEvidence(run.id)}>
              🔍 불변 증거 열람
            </Button>
          )}

          {onOpenStudio && (
            <Button variant="primary" size="md" onClick={() => onOpenStudio(run.id)}>
              ⚡ Developer Studio에서 열기
            </Button>
          )}
        </div>
      </div>

      {runResultError && <p role="alert" data-testid="run-result-error">{runResultError}</p>}
      {runResult && !runResult.longRun && endedByTimeLimit(runResult) && (
        <TimeLimitNotice testId="run-time-limit-notice" />
      )}
      {runResult?.runId === run.id && ['succeeded', 'failed', 'cancelled'].includes(runResult.state) && (
        <p data-testid="run-stop-receipt">{finishedRunText(runResult)}</p>
      )}
      <StopConfirmationNote result={shownResult} testId="run-stop-confirmation-note" />
      {runResult?.runId === run.id && beforeExecutionReason(runResult.evidence?.action) && (
        <p role="status" data-testid="run-not-started-reason">시작하지 않은 이유: {beforeExecutionReason(runResult.evidence?.action)}</p>
      )}
      {runResult?.runId === run.id && !runResultError && run.state === 'scheduled' && runResult.state === 'scheduled' && (
        <RunWaitNotice waiting={runResult.waiting} testId="run-wait-reason" />
      )}
      {runResult?.longRun && (
        <LongRunStatusPanel result={runResult} reconnectNotice={reconnectNotice} cancellationRequested={cancelRequested}
          canCancel={canCancel && !!onCancelRun} />
      )}

      {/* Cancellation Modal (S04-FE / AC-04) */}
      {showCancelModal && (
        <div
          ref={cancelModalRef}
          role="dialog"
          aria-modal="true"
          aria-labelledby="run-cancel-modal-title"
          onKeyDown={handleCancelKeyDown}
          tabIndex={-1}
          style={{
            position: 'fixed',
            inset: 0,
            backgroundColor: 'var(--color-bg-backdrop)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 1000,
            padding: '16px',
          }}
        >
          <div
            style={{
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              border: '1px solid var(--color-border-subtle)',
              padding: '24px',
              maxWidth: '440px',
              width: '100%',
              boxShadow: 'var(--shadow-md)',
            }}
          >
            <h3 id="run-cancel-modal-title" style={{ fontSize: '1.125rem', fontWeight: 600, color: 'var(--color-status-offline)' }}>
              Run 실행 취소 확인 (AC-04)
            </h3>
            <p style={{ fontSize: '0.875rem', color: 'var(--color-text-muted)', marginTop: '8px' }}>
              현재 진행 중인 <code>{run.id}</code> 작업의 취소를 요청합니다. 실제 장비 정지와 자원 회수는 실행 결과에서 확인합니다.
            </p>
            {run.state === 'recovering' && (
              <p role="alert" data-testid="cancel-ends-resume">
                취소하면 이 실행은 다시 재개할 수 없습니다. 저장점부터 이어서 실행하려면 취소하지 말고 재개를 준비하세요.
              </p>
            )}
            <p style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '12px' }}>
              서버는 취소 사유를 받지 않으며 현재 Run version과 멱등 키로 요청을 고정합니다.
            </p>

            {cancelError && (
              <div
                role="alert"
                data-testid="cancel-modal-error"
                style={{
                  padding: '8px 12px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-offline)',
                  borderRadius: 'var(--radius-sm)',
                  color: 'var(--color-status-offline)',
                  fontSize: '0.8125rem',
                  marginTop: '12px',
                }}
              >
                ❌ 취소 요청 실패: {cancelError}
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '20px' }}>
              <Button variant="secondary" size="md" onClick={() => setShowCancelModal(false)} disabled={isCancelling}>
                닫기
              </Button>
              <Button variant="danger" size="md" onClick={handleCancelSubmit} disabled={isCancelling}>
                {isCancelling ? '취소 처리 중...' : '즉시 취소 실행'}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* NodeStopReceipt Modal (ADR-027 / ADR-028 / ADR-040 / ADR-041) */}
      {selectedReceipt && (
        <div
          ref={receiptModalRef}
          role="dialog"
          aria-modal="true"
          aria-labelledby="receipt-modal-title"
          onKeyDown={handleReceiptKeyDown}
          tabIndex={-1}
          data-testid="receipt-modal"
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
            zIndex: 1100,
            padding: '20px',
          }}
        >
          <div
            style={{
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              border: '1px solid var(--color-border-subtle)',
              padding: '24px',
              maxWidth: '680px',
              width: '100%',
              boxShadow: 'var(--shadow-lg)',
              maxHeight: '90vh',
              overflowY: 'auto',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '16px' }}>
              <div>
                <h3 id="receipt-modal-title" style={{ fontSize: '1.125rem', fontWeight: 600, display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span>🧾</span> NodeStopReceipt 물리 정지 영수증 검증
                </h3>
                <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
                  ADR-027 / ADR-028 / ADR-041 분산 노드 커널 정지 영수증 및 결과 검증 상태
                </p>
              </div>
              <Button variant="ghost" size="sm" onClick={() => setSelectedReceipt(null)}>
                ✕
              </Button>
            </div>

            {/* Contrast Callout */}
            <div
              style={{
                padding: '12px 14px',
                borderRadius: 'var(--radius-md)',
                backgroundColor: 'var(--color-bg-subtle)',
                border: `1px solid ${selectedReceipt.verified ? 'var(--color-status-online)' : 'var(--color-status-offline)'}`,
                marginBottom: '16px',
                fontSize: '0.8125rem',
              }}
            >
              <div style={{ fontWeight: 600, color: selectedReceipt.verified ? 'var(--color-status-online)' : 'var(--color-status-offline)', marginBottom: '4px' }}>
                {selectedReceipt.verified
                  ? '✓ 물리 정지 영수증 수신 및 비즈니스 결과 검증(verified) 동시 합격'
                  : `⚠️ 물리 정지(exitCode ${selectedReceipt.exitCode}) 확인됨 / 그러나 애플리케이션 결과 검증(verified) 미합격`}
              </div>
              <div style={{ color: 'var(--color-text-secondary)', lineHeight: 1.4 }}>
                {selectedReceipt.verified
                  ? '컨테이너 프로세스가 정상 종료(exit 0)되었고, 검증기가 생성된 아티팩트의 스키마 및 체크섬을 승인하였습니다.'
                  : selectedReceipt.exitCode !== 0
                  ? `종료 코드 ${selectedReceipt.exitCode}: 프로세스가 정상으로 끝나지 않았거나 시작되지 않았습니다. 이 영수증은 멈췄다는 사실만 확인하며, 결과 합격의 증거가 아닙니다.`
                  : 'ADR-028/ADR-041 핵심 규칙: exitCode 0은 컨테이너가 물리적으로 정상 중단되었다는 영수증일 뿐이며, 비즈니스 결과 합격의 증거가 될 수 없습니다.'}
              </div>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '12px', marginBottom: '16px' }}>
              <div style={{ padding: '10px 12px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>영수증 식별자 (Receipt ID)</div>
                <div style={{ fontSize: '0.875rem', fontWeight: 600, fontFamily: 'monospace' }}>{selectedReceipt.receiptId}</div>
              </div>
              <div style={{ padding: '10px 12px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>대상 Run ID</div>
                <div style={{ fontSize: '0.875rem', fontWeight: 600, fontFamily: 'monospace' }}>{selectedReceipt.runId}</div>
              </div>
              <div style={{ padding: '10px 12px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>할당 노드 ID</div>
                <div style={{ fontSize: '0.875rem', fontWeight: 600, fontFamily: 'monospace' }}>{selectedReceipt.nodeId}</div>
              </div>
              <div style={{ padding: '10px 12px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>명령 식별자 (Command ID)</div>
                <div style={{ fontSize: '0.875rem', fontWeight: 600, fontFamily: 'monospace' }}>{selectedReceipt.commandId}</div>
              </div>
              <div style={{ padding: '10px 12px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>프로세스 Exit Code</div>
                <div style={{ fontSize: '0.875rem', fontWeight: 700, fontFamily: 'monospace', color: selectedReceipt.exitCode === 0 ? 'var(--color-status-online)' : 'var(--color-status-offline)' }}>
                  {selectedReceipt.exitCode} ({selectedReceipt.exitCode === 0 ? '정상 프로세스 종료' : '오류 종료'})
                </div>
              </div>
              <div style={{ padding: '10px 12px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>물리 정지 상태 (Physically Stopped)</div>
                <div style={{ fontSize: '0.875rem', fontWeight: 600, color: selectedReceipt.physicallyStopped ? 'var(--color-status-online)' : 'var(--color-status-degraded)' }}>
                  {selectedReceipt.physicallyStopped ? '✓ 물리 정지 영수증 확정' : '동작 중'}
                </div>
              </div>
              <div style={{ padding: '10px 12px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>자원 반환 (Resource Reclaimed)</div>
                <div style={{ fontSize: '0.875rem', fontWeight: 600, color: selectedReceipt.resourceReclaimed ? 'var(--color-status-online)' : 'var(--color-status-degraded)' }}>
                  {selectedReceipt.resourceReclaimed ? '✓ 자원 반환 완료' : '반환 대기 중 (Release Pending)'}
                </div>
              </div>
              <div style={{ padding: '10px 12px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)' }}>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>정지 시각 (Stopped At)</div>
                <div style={{ fontSize: '0.8125rem', fontFamily: 'monospace' }}>{selectedReceipt.stoppedAt}</div>
              </div>
            </div>

            <div style={{ marginBottom: '16px' }}>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>Supervisor Label</div>
              <code style={{ display: 'block', padding: '6px 10px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)', fontSize: '0.75rem' }}>
                {selectedReceipt.supervisorLabel}
              </code>
            </div>

            <div style={{ marginBottom: '20px' }}>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
                출력 다이제스트 & 페이로드 (SHA-256 / Size: {selectedReceipt.output?.sizeBytes} bytes)
              </div>
              <div style={{ padding: '10px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: 'var(--radius-sm)', fontFamily: 'monospace', fontSize: '0.75rem' }}>
                <div style={{ color: 'var(--color-brand-hover)', marginBottom: '4px' }}>{selectedReceipt.output?.sha256}</div>
                <div style={{ color: 'var(--color-text-muted)', wordBreak: 'break-all' }}>{selectedReceipt.output?.data}</div>
              </div>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
              <Button variant="secondary" size="md" onClick={() => setSelectedReceipt(null)}>
                영수증 확인 완료
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Workspace Recovery Banner (ADR-044 / ADR-045) */}
      {run.state === 'recovering' && (
        <div
          style={{
            padding: '14px 18px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-degraded)',
            borderRadius: 'var(--radius-md)',
            marginBottom: '16px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <div>
            <div style={{ fontWeight: 600, color: 'var(--color-status-degraded)', fontSize: '0.875rem' }}>
              🔄 워크스페이스 장애 복구 대기 (Workspace Recovering - ADR-044 / ADR-045)
            </div>
            <div style={{ fontSize: '0.8125rem', color: 'var(--color-text-secondary)', marginTop: '4px' }}>
              현재 RunAttempt: <strong>{run.attempt !== undefined ? `#${run.attempt}` : '미관측'} / 최대 {run.maxAttempts !== undefined ? `${run.maxAttempts}회` : '미관측'}</strong>.
              작업 공간의 체크포인트 상태를 불변 스냅샷으로 고정하고 새 L2 승인을 발행하여 다음 Step 실행으로 원자 전이할 수 있습니다.
            </div>
          </div>
          <Button variant="primary" size="sm" data-testid="resume-prepare" onClick={handlePrepareResume} disabled={isPreparingResume}>
            {isPreparingResume ? '고정 중...' : '다음 Step 승인 준비 (prepare)'}
          </Button>
        </div>
      )}

      {(run.state === 'succeeded' || run.state === 'recovering') && onOpenEditor && (
        <p>
          <Button variant="secondary" size="sm" data-testid="run-open-editor" onClick={() => onOpenEditor(run.id)}>
            편집기에서 열기
          </Button>{' '}
          {run.state === 'recovering'
            ? '파일을 고쳐 저장한 뒤 여기로 돌아와 재개를 준비하면 고친 파일로 이어서 실행합니다.'
            : '결과 파일의 복사본을 고쳐 Git 게시를 제안합니다. 이 실행의 결과는 바뀌지 않습니다.'}
        </p>
      )}

      {/* Resume Notice Banner */}
      {run.projectId && run?.id && (run.attempt ?? 0)>0 && (
        <ResumeSource projectId={run.projectId} runId={run.id} state={run.state} attempt={run.attempt} version={run.version} />
      )}
      {run.projectId && run?.id && (run.attempt ?? 0)>0 && (
        <ResumeProgress key={run.projectId+run.id}
          projectId={run.projectId} runId={run.id} version={run.version} preparing={isPreparingResume} refresh={onRefreshRun} />
      )}
      {resumeNotice && (
        <div
          style={{
            padding: '12px 18px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-online)',
            color: 'var(--color-status-online)',
            borderRadius: 'var(--radius-md)',
            marginBottom: '16px',
            fontSize: '0.875rem',
            fontWeight: 500,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <span>{resumeNotice}</span>
          {onNavigateApproval && (
            <Button variant="secondary" size="sm" onClick={() => onNavigateApproval(run.id)}>
              승인 화면으로 이동 →
            </Button>
          )}
        </div>
      )}

      {/* Parent Shard Navigation Banner */}
      {run.parentId && (
        <div
          style={{
            padding: '12px 18px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-brand-hover)',
            borderRadius: 'var(--radius-md)',
            marginBottom: '16px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <div style={{ fontSize: '0.875rem', color: 'var(--color-brand-hover)' }}>
            <strong>↳ 하위 분산 샤드:</strong> 이 작업은 상위 분산 계획 <code>{run.parentId}</code>의 샤드 #{((run.shardIndex ?? 0) + 1)}입니다.
          </div>
          {onNavigateRun && (
            <Button variant="secondary" size="sm" onClick={() => onNavigateRun(run.parentId!)}>
              상위 부모 Run으로 이동
            </Button>
          )}
        </div>
      )}

      {/* Resource Release Pending Banner (ADR-040/042) */}
      {run.resourceReleasePending && (
        <div
          style={{
            padding: '14px 18px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-degraded)',
            borderRadius: 'var(--radius-md)',
            marginBottom: '16px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <div>
            <div style={{ fontWeight: 600, color: 'var(--color-status-degraded)', fontSize: '0.875rem' }}>
              ⏳ 자원 반환 대기 중 (Resource Release Pending - ADR-040/042)
            </div>
            <div style={{ fontSize: '0.8125rem', color: 'var(--color-text-secondary)', marginTop: '2px' }}>
              작업이 취소/종료되었으나 분산 노드의 물리적 NodeStopReceipt fsync 및 안전한 Lease 반환 절차를 확인 중입니다.
            </div>
          </div>
          <Button variant="secondary" size="sm" onClick={handleReclaimResources} disabled={isReclaiming}>
            {isReclaiming ? '동기화 중...' : '자원 회수 상태 동기화'}
          </Button>
        </div>
      )}

      {/* Reclaim / Bulk Cancel Notice Banner */}
      {reclaimNotice && (
        <div
          role={reclaimNotice.type === 'error' ? 'alert' : 'status'}
          data-testid="run-reclaim-notice"
          data-tone={reclaimNotice.type}
          style={{
            padding: '12px 18px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: `1px solid ${reclaimNotice.type === 'error' ? 'var(--color-status-offline)' : reclaimNotice.type === 'success' ? 'var(--color-status-online)' : 'var(--color-text-secondary)'}`,
            color: reclaimNotice.type === 'error' ? 'var(--color-status-offline)' : reclaimNotice.type === 'success' ? 'var(--color-status-online)' : 'var(--color-text-secondary)',
            borderRadius: 'var(--radius-md)',
            marginBottom: '16px',
            fontSize: '0.875rem',
            fontWeight: 500,
          }}
        >
          {reclaimNotice.message}
        </div>
      )}

      {/* 5 Tabs */}
      <div
        style={{
          display: 'flex',
          gap: '8px',
          borderBottom: '1px solid var(--color-border-subtle)',
          marginBottom: '24px',
        }}
      >
        {[
          { id: 'timeline', label: '1. 상태 전이 타임라인' },
          { id: 'logs', label: '2. 실시간 SSE 로그' },
          { id: 'artifacts', label: '3. 산출물 (Artifacts)' },
          { id: 'explain', label: '4. 자원 배치 Explain' },
          { id: 'shards', label: `5. 분산 샤드 & 자원 회수 (${shards.length > 0 ? shards.length : 'ADR-040'})` },
          { id: 'attempts', label: `6. 시도 이력 (${attemptList ? attemptList.count : 'Attempts'})` },
          { id: 'seal', label: '7. 봉인 기록 (Seal Record)' },
        ].map((t) => {
          const isActive = activeTab === t.id;
          return (
            <button
              key={t.id}
              data-testid={`tab-${t.id}`}
              onClick={() => setActiveTab(t.id as typeof activeTab)}
              style={{
                padding: '10px 16px',
                fontSize: '0.875rem',
                fontWeight: isActive ? 600 : 500,
                color: isActive ? 'var(--color-brand-primary)' : 'var(--color-text-secondary)',
                borderBottom: isActive ? '2px solid var(--color-brand-primary)' : '2px solid transparent',
                background: 'none',
                cursor: 'pointer',
              }}
            >
              {t.label}
            </button>
          );
        })}
      </div>

      {/* Tab 1: Timeline */}
      {activeTab === 'timeline' && (
        <div
          style={{
            padding: '24px',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: 'var(--radius-lg)',
            border: '1px solid var(--color-border-subtle)',
          }}
        >
          <h3 style={{ fontSize: '1.0625rem', fontWeight: 600, marginBottom: '20px' }}>
            RunGraph 상태 전이 파이프라인 (불변 전이 계약 준수)
          </h3>

          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', overflowX: 'auto', padding: '16px 0' }}>
            {LIFECYCLE_STEPS.map((step, idx) => {
              const currentStepIdx = LIFECYCLE_STEPS.indexOf(run.state as RunState);
              const isPassed = currentStepIdx >= idx;
              const isCurrent = run.state === step;

              return (
                <div key={step} style={{ display: 'flex', alignItems: 'center', flex: 1, minWidth: '90px' }}>
                  <div style={{ textAlign: 'center', width: '100%' }}>
                    <div
                      data-testid={`run-step-indicator-${step}`}
                      style={{
                        width: '32px',
                        height: '32px',
                        borderRadius: '50%',
                        margin: '0 auto 8px',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        fontSize: '0.875rem',
                        fontWeight: 700,
                        backgroundColor: isCurrent
                          ? 'var(--color-brand-primary-bg)'
                          : isPassed
                          ? 'var(--color-status-online)'
                          : 'var(--color-bg-subtle)',
                        color: isCurrent
                          ? 'var(--color-brand-primary-fg)'
                          : isPassed
                          ? 'var(--color-text-inverse)'
                          : 'var(--color-text-muted)',
                        outline: isCurrent ? '3px solid var(--color-border-strong)' : 'none',
                        outlineOffset: '2px',
                      }}
                    >
                      {isPassed && !isCurrent ? '✓' : idx + 1}
                    </div>
                    <div style={{ fontSize: '0.75rem', fontWeight: isCurrent ? 700 : 500 }}>
                      {step}
                    </div>
                  </div>
                  {idx < LIFECYCLE_STEPS.length - 1 && (
                    <div
                      style={{
                        height: '2px',
                        flex: 1,
                        backgroundColor: isPassed ? 'var(--color-status-online)' : 'var(--color-border-subtle)',
                      }}
                    />
                  )}
                </div>
              );
            })}
          </div>
          {['recovering', 'failed', 'cancelled'].includes(run.state) && (
            <p data-testid="run-step-outside-notice">
              {run.state === 'recovering' ? '지금은 복구를 기다리는 중' : run.state === 'failed' ? '이 실행은 실패로 끝났으며' : '이 실행은 취소로 끝났으며'}
              {run.state === 'recovering' ? '이며 ' : ' '}위 순서에 들지 않는 상태입니다. 어느 단계까지 진행했는지는 이 그림에 표시하지 않습니다.
            </p>
          )}
        </div>
      )}

      {/* Tab 2: Logs (Streaming & Kernel Contract View) */}
      {activeTab === 'logs' && (
        <div
          data-testid="run-detail-logs-panel"
          style={{
            padding: '20px',
            backgroundColor: 'var(--color-bg-canvas)',
            color: 'var(--color-text-secondary)',
            borderRadius: 'var(--radius-lg)',
            border: '1px solid var(--color-border-subtle)',
            fontFamily: 'monospace',
            fontSize: '0.8125rem',
            lineHeight: 1.6,
            maxHeight: '450px',
            overflowY: 'auto',
          }}
        >
          {logView?.completedAt ? (
            <div
              role="status"
              data-testid="logs-freshness-banner"
              style={{
                padding: '6px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-brand-hover)',
                borderRadius: '4px',
                fontSize: '0.75rem',
                color: 'var(--color-brand-hover)',
                marginBottom: '10px',
              }}
            >
              ℹ️ <strong>[실행 완료 시각]</strong> <span data-testid="log-completed-at">{new Date(logView.completedAt).toLocaleString('ko-KR')}</span> (커널 결과 완료 커밋 시각이며, 실시간 로그 캡처나 화면 갱신 시각이 아닙니다)
            </div>
          ) : (
            <div
              role="status"
              data-testid="logs-query-time-notice"
              style={{
                padding: '6px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-brand-hover)',
                borderRadius: '4px',
                fontSize: '0.75rem',
                color: 'var(--color-brand-hover)',
                marginBottom: '10px',
              }}
            >
              ℹ️ <strong>[화면 확인 기준]</strong> 실시간 커널 로그는 백엔드 관측 시각(observedAt) 미노출 상태이며, 화면 수신 시점 기준입니다.
            </div>
          )}

          <div style={{ color: 'var(--color-text-muted)', borderBottom: '1px solid var(--color-border-subtle)', paddingBottom: '8px', marginBottom: '12px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span>[Run Kernel Logs: /v1/projects/{run.projectId || '(none)'}/runs/{run.id}/logs]</span>
            {logView && (
              <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                <span data-testid="run-logs-source-badge" style={{ fontSize: '0.75rem', color: 'var(--color-brand-hover)' }}>
                  출처: {logView.source}
                </span>
                {logView.completedAt && (
                  <span data-testid="log-completed-at-badge" style={{ fontSize: '0.75rem', color: 'var(--color-brand-hover)' }}>
                    완료 커밋: {new Date(logView.completedAt).toLocaleString('ko-KR')}
                  </span>
                )}
              </div>
            )}
          </div>

          {isLoadingLogs && (
            <div data-testid="run-logs-loading" style={{ color: 'var(--color-text-muted)', padding: '8px 0' }}>
              ⏳ 커널 프로세스 로그 수신 중...
            </div>
          )}

          {logError && (
            <div role="alert" data-testid="run-logs-error" style={{ color: 'var(--color-status-offline)', padding: '8px', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-status-offline)', borderRadius: '4px', marginBottom: '12px' }}>
              ⚠️ 로그 조회 실패: {logError}
            </div>
          )}

          {logView && (
            <div>
              <div style={{ display: 'flex', gap: '8px', marginBottom: '8px' }}>
                {logView.redacted && (
                  <span data-testid="run-logs-redacted-badge" style={{ backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-status-degraded)', color: 'var(--color-status-degraded)', padding: '2px 6px', borderRadius: '4px', fontSize: '0.75rem' }}>
                    🔒 민감정보 마스킹됨 (Redacted)
                  </span>
                )}
                {logView.truncated && (
                  <span data-testid="run-logs-truncated-badge" style={{ backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-status-offline)', color: 'var(--color-status-offline)', padding: '2px 6px', borderRadius: '4px', fontSize: '0.75rem' }}>
                    ✂️ 로그 잘림 (Truncated)
                  </span>
                )}
              </div>

              {logView.absentReason ? (
                <div data-testid="run-logs-absent" style={{ color: 'var(--color-text-muted)', padding: '8px 0' }}>
                  ℹ️ {logView.absentReason}
                </div>
              ) : (
                <>
                  {logView.stdout && (
                    <div data-testid="run-log-stdout" style={{ whiteSpace: 'pre-wrap', marginBottom: '8px' }}>
                      {logView.stdout}
                    </div>
                  )}
                  {logView.stderr && (
                    <div data-testid="run-log-stderr" style={{ whiteSpace: 'pre-wrap', color: 'var(--color-status-offline)', marginBottom: '8px' }}>
                      {logView.stderr}
                    </div>
                  )}
                  {!logView.stdout && !logView.stderr && (
                    <div data-testid="run-log-empty" style={{ color: 'var(--color-text-muted)' }}>
                      (출력된 표준 출력 및 에러 로그가 없습니다.)
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          {!isLoadingLogs && !logError && !logView && (
            <div data-testid="run-logs-none" style={{ color: 'var(--color-text-muted)', padding: '16px 0', textAlign: 'center' }}>
              기록된 실행 로그가 없습니다. (서버 응답 없음)
            </div>
          )}
        </div>
      )}

      {/* Tab 3: Artifacts */}
      {activeTab === 'artifacts' && (
        <div
          data-testid="run-detail-artifacts-panel"
          style={{
            padding: '24px',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: 'var(--radius-lg)',
            border: '1px solid var(--color-border-subtle)',
          }}
        >
          {artifactList?.completedAt ? (
            <div
              role="status"
              data-testid="artifacts-freshness-banner"
              style={{
                padding: '8px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-brand-hover)',
                borderRadius: '6px',
                fontSize: '0.75rem',
                color: 'var(--color-brand-hover)',
                marginBottom: '14px',
              }}
            >
              ℹ️ <strong>[실행 완료 시각]</strong> <span data-testid="artifact-completed-at">{new Date(artifactList.completedAt).toLocaleString('ko-KR')}</span> (커널 결과 완료 커밋 시각이며, 파일 다운로드 또는 화면 조회 시각이 아닙니다)
            </div>
          ) : (
            <div
              role="status"
              data-testid="artifacts-query-time-notice"
              style={{
                padding: '8px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-brand-hover)',
                borderRadius: '6px',
                fontSize: '0.75rem',
                color: 'var(--color-brand-hover)',
                marginBottom: '14px',
              }}
            >
              ℹ️ <strong>[화면 확인 기준]</strong> 산출물 목록은 백엔드 관측 시각(observedAt) 미노출 상태이며, 화면 조회 시점 기준입니다.
            </div>
          )}

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
            <h3 style={{ fontSize: '1.0625rem', fontWeight: 600, margin: 0 }}>생성된 아티팩트 목록</h3>
            {artifactList && (
              <span data-testid="run-artifacts-source-badge" style={{ fontSize: '0.75rem', color: 'var(--color-brand-hover)' }}>
                출처: {artifactList.source} (총 {artifactList.count}건 / 검증: {artifactList.verifiedCount}건)
              </span>
            )}
          </div>

          {isLoadingArtifacts && (
            <div data-testid="artifacts-loading" style={{ color: 'var(--color-text-muted)', padding: '16px 0' }}>
              ⏳ 커널 산출물 목록 조회 중...
            </div>
          )}

          {artifactError && (
            <div role="alert" data-testid="artifacts-error" style={{ color: 'var(--color-status-offline)', padding: '8px 12px', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-status-offline)', borderRadius: '4px', marginBottom: '12px' }}>
              ⚠️ 산출물 목록 조회 실패: {artifactError}
            </div>
          )}

          {downloadError && <p role="alert" data-testid="artifact-download-error">⚠️ 내려받기 실패 · {downloadError}</p>}

          {/* Actual Artifacts List from API */}
          {artifactList && artifactList.artifacts.length > 0 ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              {artifactList.artifacts.map((art) => (
                <div
                  key={art.path}
                  data-testid={`artifact-row-${art.path}`}
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    padding: '12px 16px',
                    backgroundColor: 'var(--color-bg-canvas)',
                    borderRadius: 'var(--radius-md)',
                    border: '1px solid var(--color-border-subtle)',
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 600, fontSize: '0.875rem' }}>📄 {art.path}</div>
                    <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontFamily: 'monospace' }}>
                      크기: {art.byteSize.toLocaleString()} B · SHA-256: {art.checksumSha256 ? `${art.checksumSha256.slice(0, 16)}...` : '-'}
                      {art.evidenceId && <span> · 증거: {art.evidenceId}</span>}
                    </div>
                  </div>
                  <Button
                    variant="secondary"
                    size="sm"
                    data-testid={`download-artifact-${art.path}`}
                    disabled={!run.projectId || downloadingPath !== null}
                    onClick={() => void downloadArtifact(art.path)}
                  >
                    {downloadingPath === art.path ? '받는 중' : '📥 다운로드'}
                  </Button>
                </div>
              ))}
            </div>
          ) : artifactList && artifactList.artifacts.length === 0 ? (
            <div data-testid="artifacts-empty" style={{ color: 'var(--color-text-muted)', padding: '24px 0', textAlign: 'center' }}>
              {artifactList.absentReason || '(생성된 산출물이 없습니다.)'}
            </div>
          ) : (
            <div data-testid="artifacts-unavailable" role="status" style={{ color: 'var(--color-text-muted)', padding: '24px 0', textAlign: 'center' }}>
              {isLoadingArtifacts
                ? '서버 산출물 목록을 조회하는 중입니다.'
                : '서버 산출물 목록을 확인하지 못했습니다. 파일 이름·크기·해시와 다운로드 주소를 생성하지 않습니다.'}
            </div>
          )}
        </div>
      )}

      {/* Tab 4: Explain */}
      {activeTab === 'explain' && (
        <div
          style={{
            padding: '24px',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: 'var(--radius-lg)',
            border: '1px solid var(--color-border-subtle)',
          }}
        >
          <h3 style={{ fontSize: '1.0625rem', fontWeight: 600, marginBottom: '16px' }}>자원 배치 Explain</h3>
          <p role="status" data-testid="run-explain-unavailable" style={{ fontSize: '0.875rem', lineHeight: 1.6, color: 'var(--color-text-secondary)' }}>
            서버가 이 Run의 노드별 필터 결과와 가중치 점수를 제공하지 않았습니다. 확인되지 않은 노드 이름·자원·점수는 표시하지 않습니다.
          </p>
        </div>
      )}

      {/* Tab 5: Shards & Resource Reclamation (ADR-040 / ADR-042 / SHARD-I07) */}
      {activeTab === 'shards' && (
        <div
          style={{
            padding: '24px',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: 'var(--radius-lg)',
            border: '1px solid var(--color-border-subtle)',
          }}
        >
          {shardObservation?.stateAsOf ? (
            <div
              role="status"
              data-testid="shards-freshness-banner"
              style={{
                padding: '8px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-brand-hover)',
                borderRadius: '6px',
                fontSize: '0.75rem',
                color: 'var(--color-brand-hover)',
                marginBottom: '16px',
              }}
            >
              ℹ️ <strong>[샤드 상태 기준]</strong> <span data-testid="shard-state-as-of">{new Date(shardObservation.stateAsOf).toLocaleString('ko-KR')}</span> (포함된 Run 행들의 최신 DB 갱신 시각 기준이며, 단일 공통 스냅샷이나 조회 시각이 아닙니다)
            </div>
          ) : (
            <div
              role="status"
              data-testid="shards-query-time-notice"
              style={{
                padding: '8px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-brand-hover)',
                borderRadius: '6px',
                fontSize: '0.75rem',
                color: 'var(--color-brand-hover)',
                marginBottom: '16px',
              }}
            >
              ℹ️ <strong>[화면 확인 기준]</strong> 분산 샤드 실행 원장은 백엔드 관측 시각(observedAt) 미노출 상태이며, 표시된 정보는 화면 조회 시점 기준 스냅샷입니다.
            </div>
          )}

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '20px' }}>
            <div>
              <h3 style={{ fontSize: '1.0625rem', fontWeight: 600 }}>
                분산 샤드 실행 & 물리 자원 회수 상태 (ADR-040 / ADR-042 / SHARD-I07)
              </h3>
              <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginTop: '2px' }}>
                독립 샤드의 물리 정지(NodeStopReceipt), 단조 Fencing, 출력 해시 확정 및 자원 반환 관리
              </p>
            </div>
            <div style={{ display: 'flex', gap: '8px' }}>
              {canCancel && (
                <Button
                  variant="danger"
                  size="sm"
                  onClick={handleBulkCancelShards}
                  disabled={isBulkCancelling}
                >
                  {isBulkCancelling ? '일괄 취소 중...' : '⚡ 전체 샤드 일괄 취소 (Bulk Cancel)'}
                </Button>
              )}
            </div>
          </div>

          {/* Advisory Notice on Stop Receipt vs Verification */}
          <div
            style={{
              padding: '12px 16px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-status-degraded)',
              borderRadius: 'var(--radius-md)',
              marginBottom: '16px',
              fontSize: '0.8125rem',
              color: 'var(--color-status-degraded)',
              display: 'flex',
              alignItems: 'center',
              gap: '10px',
            }}
          >
            <span style={{ fontSize: '1.25rem' }}>⚠️</span>
            <div>
              <strong>ADR-028 / ADR-041 정지 영수증 대조 원칙:</strong> 정지 영수증(NodeStopReceipt)과 종료 코드는 프로세스가 멈췄다는 기록일 뿐이며, 비즈니스 애플리케이션 결과 검증(verified) 합격을 뜻하지 않습니다. 물리 정지와 결과 검증은 분리 대조됩니다.
            </div>
          </div>

          {/* Aggregate Manifest Card: a Run that was not split has no shards to add up. */}
          {!isUnsplitRun && <div
            data-testid="shard-aggregate-card"
            style={{
              padding: '16px 20px',
              backgroundColor: 'var(--color-bg-subtle)',
              borderRadius: 'var(--radius-md)',
              border: '1px solid var(--color-border-subtle)',
              marginBottom: '24px',
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
              gap: '16px',
            }}
          >
            <div>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>완료 집계 정책 버전</div>
              <div style={{ fontSize: '0.875rem', fontWeight: 600, fontFamily: 'monospace' }}>
                shard-completion:v1
              </div>
            </div>
            {shardObservation?.stateAsOf && (
              <div>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>샤드 상태 기준 (stateAsOf)</div>
                <div data-testid="shard-state-as-of-card" style={{ fontSize: '0.8125rem', fontWeight: 600, fontFamily: 'monospace' }}>
                  {new Date(shardObservation.stateAsOf).toLocaleString('ko-KR')}
                </div>
              </div>
            )}
            {shardObservation && (
              <div>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>커널 분산 계획 ID (Gen)</div>
                <div style={{ fontSize: '0.8125rem', fontWeight: 600, fontFamily: 'monospace' }}>
                  {shardObservation.planId} (Gen {shardObservation.generation})
                </div>
              </div>
            )}
            <div>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>결과 Manifest 다이제스트</div>
              <div
                style={{
                  fontSize: '0.8125rem',
                  fontWeight: 600,
                  fontFamily: 'monospace',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                }}
              >
                {run.manifestDigest || '미확정 (실행/수집 중)'}
              </div>
            </div>
            <div>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>전체 물리 정지 (Physical Stop)</div>
              <div style={{ fontSize: '0.875rem', fontWeight: 600 }}>
                {run.allPhysicallyStopped ? (
                  <span style={{ color: 'var(--color-status-online)' }}>✓ 전원 정지 영수증 수신</span>
                ) : (
                  <span style={{ color: 'var(--color-status-degraded)' }}>대기 중 (동작 중인 샤드 존재)</span>
                )}
              </div>
            </div>
            <div>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>전체 결과 검증 (Verified)</div>
              <div style={{ fontSize: '0.875rem', fontWeight: 600 }}>
                {run.allSucceeded ? (
                  <span style={{ color: 'var(--color-status-online)' }}>✓ 전원 검증 합격</span>
                ) : (
                  <span style={{ color: 'var(--color-text-muted)' }}>미완료</span>
                )}
              </div>
            </div>
          </div>}

          {/* Shards Table */}
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left', fontSize: '0.875rem' }}>
              <thead>
                <tr style={{ backgroundColor: 'var(--color-bg-canvas)', borderBottom: '1px solid var(--color-border-subtle)' }}>
                  <th style={{ padding: '10px 12px', fontWeight: 600 }}>샤드 ID</th>
                  <th style={{ padding: '10px 12px', fontWeight: 600 }}>할당 노드</th>
                  <th style={{ padding: '10px 12px', fontWeight: 600 }}>Attempt</th>
                  <th style={{ padding: '10px 12px', fontWeight: 600 }}>실행 상태</th>
                  <th style={{ padding: '10px 12px', fontWeight: 600 }}>물리 정지 영수증</th>
                  <th style={{ padding: '10px 12px', fontWeight: 600 }}>출력 해시 (SHA-256)</th>
                  <th style={{ padding: '10px 12px', fontWeight: 600 }}>결과 검증</th>
                  <th style={{ padding: '10px 12px', fontWeight: 600 }}>작업</th>
                </tr>
              </thead>
              <tbody>
                {isLoadingShards ? (
                  <tr>
                    <td colSpan={8} style={{ padding: '24px', textAlign: 'center', color: 'var(--color-text-muted)' }}>
                      샤드 상태 조회 중...
                    </td>
                  </tr>
                ) : shards.length === 0 ? (
                  <tr>
                    <td colSpan={8} style={{ padding: '24px', textAlign: 'center', color: 'var(--color-text-muted)' }}>
                      {isUnsplitRun ? '샤드로 나누지 않은 실행입니다.' : shardObservation ? '관측된 샤드가 없습니다.' : '샤드 상태가 확인되지 않았습니다.'}
                    </td>
                  </tr>
                ) : (
                  shards.map((s) => (
                    <tr key={s.shardId} style={{ borderBottom: '1px solid var(--color-border-subtle)' }}>
                      <td style={{ padding: '10px 12px', fontFamily: 'monospace', fontWeight: 600 }}>
                        {s.shardId}
                      </td>
                      <td style={{ padding: '10px 12px' }}>
                        <div>{s.hostname}</div>
                        <div style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', fontFamily: 'monospace' }}>
                          {s.nodeId}
                        </div>
                      </td>
                      <td style={{ padding: '10px 12px', fontFamily: 'monospace' }}>{s.attempt === undefined ? '미관측' : `#${s.attempt}`}</td>
                      <td style={{ padding: '10px 12px' }}>
                        <span
                          style={{
                            display: 'inline-block',
                            padding: '2px 6px',
                            borderRadius: 'var(--radius-sm)',
                            fontSize: '0.75rem',
                            fontWeight: 600,
                            backgroundColor: 'var(--color-bg-subtle)',
                            border:
                              s.executionState === 'running'
                                ? '1px solid var(--color-brand-hover)'
                                : s.executionState === 'succeeded'
                                ? '1px solid var(--color-status-online)'
                                : '1px solid var(--color-status-offline)',
                            color:
                              s.executionState === 'running'
                                ? 'var(--color-brand-hover)'
                                : s.executionState === 'succeeded'
                                ? 'var(--color-status-online)'
                                : 'var(--color-status-offline)',
                          }}
                        >
                          {s.executionState}
                        </span>
                      </td>
                      <td style={{ padding: '10px 12px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                          {s.physicallyStopped ? (
                            <span style={{ color: 'var(--color-status-online)', fontWeight: 600 }}>
                              ✓ 수신 완료
                            </span>
                          ) : (
                            <span style={{ color: 'var(--color-status-degraded)', fontSize: '0.8125rem' }}>
                              ⏳ fsync 대기
                            </span>
                          )}
                          {s.receiptId && (
                            <Button
                              variant="ghost"
                              size="sm"
                              data-testid={`inspect-receipt-${s.receiptId}`}
                              onClick={() => handleInspectReceipt(s.receiptId!)}
                              disabled={isLoadingReceipt}
                              style={{ padding: '2px 6px', fontSize: '0.6875rem' }}
                            >
                              🧾 영수증 검증
                            </Button>
                          )}
                        </div>
                        {s.receiptId && (
                          <div style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', fontFamily: 'monospace', marginTop: '2px' }}>
                            {s.receiptId}
                          </div>
                        )}
                      </td>
                      <td style={{ padding: '10px 12px', fontFamily: 'monospace', fontSize: '0.75rem' }}>
                        {s.outputHash ? s.outputHash.slice(0, 18) + '...' : '-'}
                      </td>
                      <td style={{ padding: '10px 12px' }}>
                        {s.verified ? (
                          <span style={{ color: 'var(--color-status-online)', fontWeight: 600 }}>✓ 합격</span>
                        ) : (
                          <span style={{ color: 'var(--color-text-muted)', fontSize: '0.8125rem' }}>미검증</span>
                        )}
                      </td>
                      <td style={{ padding: '10px 12px' }}>
                        {s.runId && s.runId !== run.id && onNavigateRun && (
                          <Button variant="ghost" size="sm" onClick={() => onNavigateRun(s.runId)}>
                            상세
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Tab 6: Attempts */}
      {activeTab === 'attempts' && (
        <div
          data-testid="run-detail-attempts-panel"
          style={{
            padding: '24px',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: 'var(--radius-lg)',
            border: '1px solid var(--color-border-subtle)',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
            <h3 style={{ fontSize: '1.0625rem', fontWeight: 600 }}>
              실행 시도 이력 (Kernel Run Attempts)
            </h3>
            {attemptList && (
              <span data-testid="run-attempts-source-badge" style={{ fontSize: '0.75rem', color: 'var(--color-brand-hover)' }}>
                출처: {attemptList.source} (총 {attemptList.count}건)
              </span>
            )}
          </div>

          {isLoadingAttempts && (
            <div data-testid="run-attempts-loading" style={{ color: 'var(--color-text-muted)', padding: '16px 0' }}>
              ⏳ 커널 실행 시도 이력 수신 중...
            </div>
          )}

          {attemptError && (
            <div role="alert" data-testid="run-attempts-error" style={{ color: 'var(--color-status-offline)', padding: '12px', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-status-offline)', borderRadius: '4px', marginBottom: '16px' }}>
              ⚠️ 시도 이력 조회 실패: {attemptError}
            </div>
          )}

          {attemptList && (
            <div>
              {attemptList.attempts.length === 0 ? (
                <div data-testid="run-attempts-empty" style={{ color: 'var(--color-text-muted)', padding: '16px 0' }}>
                  (기록된 실행 시도가 없습니다.)
                </div>
              ) : (
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.8125rem' }}>
                    <thead>
                      <tr style={{ borderBottom: '1px solid var(--color-border-subtle)', textAlign: 'left', color: 'var(--color-text-muted)' }}>
                        <th style={{ padding: '8px' }}>시도 #</th>
                        <th style={{ padding: '8px' }}>노드 ID</th>
                        <th style={{ padding: '8px' }}>시작 시각</th>
                        <th style={{ padding: '8px' }}>종료 코드</th>
                        <th style={{ padding: '8px' }}>사유</th>
                        <th style={{ padding: '8px' }}>명령 ID</th>
                        <th style={{ padding: '8px' }}>영수증 ID</th>
                      </tr>
                    </thead>
                    <tbody>
                      {attemptList.attempts.map((att) => (
                        <tr
                          key={att.attemptNumber}
                          data-testid={`run-attempt-row-${att.attemptNumber}`}
                          style={{ borderBottom: '1px solid var(--color-border-subtle)' }}
                        >
                          <td style={{ padding: '8px', fontWeight: 600 }}>#{att.attemptNumber}</td>
                          <td style={{ padding: '8px', fontFamily: 'monospace' }}>
                            {att.nodeId ? (
                              <span data-testid={`run-attempt-node-${att.attemptNumber}`}>{att.nodeId}</span>
                            ) : (
                              <span data-testid={`run-attempt-node-unassigned-${att.attemptNumber}`} style={{ color: 'var(--color-text-muted)' }}>
                                (미배정)
                              </span>
                            )}
                          </td>
                          <td style={{ padding: '8px' }}>
                            {att.startedAt ? (
                              <span data-testid={`run-attempt-started-${att.attemptNumber}`}>{att.startedAt}</span>
                            ) : (
                              <span data-testid={`run-attempt-started-pending-${att.attemptNumber}`} style={{ color: 'var(--color-text-muted)' }}>
                                (대기 중)
                              </span>
                            )}
                          </td>
                          <td style={{ padding: '8px', fontWeight: 600 }}>
                            {att.exitCode !== null ? (
                              <span
                                data-testid={`run-attempt-exit-${att.attemptNumber}`}
                                style={{ color: att.exitCode === 0 ? 'var(--color-status-online)' : 'var(--color-status-offline)' }}
                              >
                                {att.exitCode}
                              </span>
                            ) : (
                              <span style={{ color: 'var(--color-text-muted)' }}>-</span>
                            )}
                          </td>
                          <td style={{ padding: '8px' }}>{att.reason === 'timeout' && runResult && !runResult.longRun ? '시간 제한 (timeout)' : att.reason ?? '-'}</td>
                          <td style={{ padding: '8px', fontFamily: 'monospace', fontSize: '0.75rem' }}>{att.commandId ?? '-'}</td>
                          <td style={{ padding: '8px', fontFamily: 'monospace', fontSize: '0.75rem' }}>{att.stopReceiptId ?? '-'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Tab 7: Seal Record */}
      {activeTab === 'seal' && (
        <SealRecordPanel projectId={run.projectId} runId={run.id} />
      )}
    </div>
  );
};
