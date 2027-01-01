import React, { useState, useEffect, useRef, useCallback } from 'react';
import type { NodeItem, ContainmentInput, ContainmentView, ContainmentResult } from '@/contracts/types';
import { Button } from '@/shared/ui/Button';
import { useModalA11y } from '@/shared/ui/useModalA11y';
import { apiClient } from '@/shared/api/client';
import { nodeReportText, shownNodeStatus } from '@/shared/api/nodeObservation';
import {
  approvalMismatchReason, fetchContainmentApproval, CONTAINMENT_SUCCESS_STATUS, controlPath, isValidContainmentResult, isValidContainmentView,
  isValidUuid, serverReason,
  type ContainmentApproval, type ContainmentOperation, type ControlResult, type ControlView,
} from '@/shared/api/containment';
import { ContainmentApprovalPanel, type ContainmentPreset } from './ContainmentApprovalPanel';
import { ApprovalModePanel } from './ApprovalModePanel';
import { ContainmentProgress } from './ContainmentProgress';
import { LongRunGatePanel } from './LongRunGatePanel';

export {
  RFC4122_UUID_REGEX, NODE_ID_REGEX, MAX_SAFE_CONTRACT_INTEGER,
  isValidUuid, isValidNodeId, isValidContainmentView, isValidContainmentResult,
} from '@/shared/api/containment';

function generateIdempotencyKey(prefix: string): string {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}

/** The emergency stop is read again at this pace; a reading older than the limit no longer describes the present. */
const KILL_SWITCH_READ_MS = 10_000;
const KILL_SWITCH_MAX_AGE_MS = 30_000;

export interface AdminSecurityConsoleProps {
  nodes: NodeItem[];
  /** False when the Node list could not be read recently, so it must not be shown as the present. */
  nodesCurrent?: boolean;
  onRefreshNodes?: () => void;
  currentUser?: { id: string; name: string; role: string; tenantId?: string } | null;
}

export const AdminSecurityConsole: React.FC<AdminSecurityConsoleProps> = ({ nodes, nodesCurrent = true, onRefreshNodes, currentUser }) => {
  const [activeSubTab, setActiveSubTab] = useState<'approval' | 'drain'>('approval');
  const [preset, setPreset] = useState<ContainmentPreset | null>(null);
  const [lastResult, setLastResult] = useState<ControlResult | null>(null);
  // Approvals this screen has read: a mismatched target, reason or version is refused before sending.
  const [knownApprovals, setKnownApprovals] = useState(() => new Map<string, ContainmentApproval>());
  const [drainError, setDrainError] = useState<string | null>(null);
  const [drainReasonCode, setDrainReasonCode] = useState<'maintenance' | 'incident' | 'operator_request'>('maintenance');
  const [drainApprovalId, setDrainApprovalId] = useState<string>('');
  type BackendKillSwitchState =
    | { status: 'loading' }
    | { status: 'active'; version: number }
    | { status: 'inactive'; version: number }
    | { status: 'error'; message: string };

  const [killSwitchRead, setKillSwitchRead] = useState<{ state: BackendKillSwitchState; at: number | null }>({ state: { status: 'loading' }, at: null });
  const [clock, setClock] = useState(Date.now);
  // A slow answer never replaces a newer one, nor the result of a command sent after it was asked.
  const killSwitchAsked = useRef(0);
  const killSwitchApplied = useRef(0);
  const setBackendKillSwitch = useCallback((state: BackendKillSwitchState, asked = ++killSwitchAsked.current) => {
    if (asked < killSwitchApplied.current) return;
    killSwitchApplied.current = asked;
    setClock(Date.now());
    // A failed read keeps the time of the last answer.
    setKillSwitchRead((prev) => ({ state, at: state.status === 'error' ? prev.at : Date.now() }));
  }, []);
  const killSwitchStale = killSwitchRead.at !== null && clock - killSwitchRead.at > KILL_SWITCH_MAX_AGE_MS;
  const backendKillSwitch: BackendKillSwitchState = killSwitchStale && killSwitchRead.state.status !== 'error'
    ? { status: 'error', message: '최근 상태를 읽지 못함' } : killSwitchRead.state;
  const [manualReason, setManualReason] = useState<ContainmentInput['reasonCode'] | ''>('');
  const [killSwitchApprovalId, setKillSwitchApprovalId] = useState<string>('');
  const [killSwitchError, setKillSwitchError] = useState<string | null>(null);
  const [killSwitchLoading, setKillSwitchLoading] = useState(false);
  const [killSwitchIdempotencyKey, setKillSwitchIdempotencyKey] = useState<string>(() => generateIdempotencyKey('killswitch'));
  interface CachedOperation {
    idempotencyKey: string;
    payload: ContainmentInput;
    targetAction: 'drain' | 'resume';
  }
  const cachedOperationsRef = useRef<Map<string, CachedOperation>>(new Map());
  const [nodeControlStatuses, setNodeControlStatuses] = useState<Record<string, { nodeStatus: string | null; version: number; settled: boolean }>>({});

  const actor = currentUser?.id?.trim() || null;

  const fetchBackendKillSwitch = useCallback(async () => {
    const asked = ++killSwitchAsked.current;
    try {
      const res = await apiClient<ContainmentView>('/v1/operations/kill-switch', {
        method: 'GET',
        expectedStatus: 200,
      });
      if (isValidContainmentView(res) && res.nodeId === null) {
        setBackendKillSwitch({
          status: res.killSwitchActive ? 'active' : 'inactive',
          version: res.version,
        }, asked);
      } else {
        setBackendKillSwitch({
          status: 'error',
          message: '조회 실패 [응답 형식 불일치]',
        }, asked);
      }
    } catch (err: any) {
      const code =
        err?.problem?.code ||
        (err?.problem?.status ? `HTTP ${err.problem.status}` : err?.status ? `HTTP ${err.status}` : 'UNKNOWN');
      setBackendKillSwitch({
        status: 'error',
        message: `조회 실패 [${code}]`,
      }, asked);
    }
  }, [setBackendKillSwitch]);

  useEffect(() => {
    void fetchBackendKillSwitch();
    const timer = setInterval(() => {
      setClock(Date.now());
      void fetchBackendKillSwitch();
    }, KILL_SWITCH_READ_MS);
    return () => clearInterval(timer);
  }, [fetchBackendKillSwitch]);

  const isDrainedNode = (node: NodeItem) => {
    const controlStatus = nodeControlStatuses[node.id]?.nodeStatus;
    return controlStatus
      ? controlStatus === 'draining' || controlStatus === 'quarantined'
      : node.status === 'draining' || node.status === 'quarantined' || node.isDraining === true;
  };

  const knownMismatch = (approvalId: string, operation: ContainmentOperation, nodeId: string | null,
    expectedVersion: number, reasonCode: ContainmentInput['reasonCode']) => {
    const known = knownApprovals.get(approvalId.toLowerCase());
    return known ? approvalMismatchReason(known, { operation, nodeId, expectedVersion, reasonCode }) : null;
  };

  const rememberApproval = useCallback((approval: ContainmentApproval) => {
    setKnownApprovals((previous) => new Map(previous).set(approval.approvalId.toLowerCase(), approval));
  }, []);

  const knownStop = knownApprovals.get(killSwitchApprovalId.toLowerCase());
  const approvedReason = knownStop?.nodeId === null ? knownStop.reasonCode : undefined;
  const displayedReason = manualReason || approvedReason || '';
  // An explicit operator request remains available even if the approval read is unavailable.
  const killSwitchReasonCode = displayedReason || 'operator_request';
  useEffect(() => {
    // A pasted ID may come from another console. Manual execution never waits for this read.
    if (knownStop || !isValidUuid(killSwitchApprovalId)) return;
    let active = true;
    fetchContainmentApproval(killSwitchApprovalId).then((approval) => {
      if (active) rememberApproval(approval);
    }).catch(() => { /* The operator can still enter the approved reason. */ });
    return () => { active = false; };
  }, [killSwitchApprovalId, knownStop, rememberApproval]);

  const applyControl = (control: ControlView) => {
    if (control.nodeId === null) {
      setBackendKillSwitch({ status: control.killSwitchActive ? 'active' : 'inactive', version: control.version });
    } else {
      const id = control.nodeId;
      setNodeControlStatuses((prev) => ({
        ...prev, [id]: { nodeStatus: control.nodeStatus, version: control.version, settled: control.settled },
      }));
    }
  };

  const applyResult = (result: ControlResult) => {
    setLastResult(result);
    applyControl(result.control);
    onRefreshNodes?.();
  };

  const requestApproval = (operation: ContainmentOperation, nodeId: string | null) => {
    setPreset((prev) => ({ operation, nodeId, serial: (prev?.serial ?? 0) + 1 }));
    setActiveSubTab('approval');
  };

  const handleReadControl = async (nodeId: string) => {
    setDrainError(null);
    try {
      const control = await apiClient<unknown>(controlPath(nodeId), { expectedStatus: 200 });
      if (!isValidContainmentView(control) || control.nodeId !== nodeId) {
        setDrainError('기기 제어 상태 응답 형식이 계약과 다릅니다.');
        return;
      }
      setNodeControlStatuses((prev) => ({
        ...prev, [nodeId]: { nodeStatus: control.nodeStatus, version: control.version, settled: control.settled },
      }));
    } catch (err) {
      setDrainError(`기기 제어 상태를 읽지 못했습니다: ${serverReason(err)}`);
    }
  };

  const handleToggleDrain = async (nodeId: string, currentlyDrained?: boolean) => {
    if (!actor) {
      setDrainError('인증된 관리자 세션이 없습니다. 노드 비우기(Drain) 명령은 로그인된 관리자 식별자(actor)가 필수입니다.');
      return;
    }
    if (!isValidUuid(drainApprovalId)) {
      setDrainError('유효한 Containment 승인 UUID(approvalId)가 필요합니다. 합성 UUID는 거부됩니다.');
      return;
    }
    setDrainError(null);

    // 1. Determine targetAction strictly from UI's displayed intent
    const isNodeCurrentlyDrained = currentlyDrained !== undefined
      ? currentlyDrained
      : (nodeControlStatuses[nodeId]?.nodeStatus === 'draining' || nodeControlStatuses[nodeId]?.nodeStatus === 'quarantined');
    const targetAction: 'drain' | 'resume' = isNodeCurrentlyDrained ? 'resume' : 'drain';

    const opKey = `${nodeId}:${targetAction}:${drainReasonCode}:${drainApprovalId}`;
    let idempotencyKey: string;
    let payload: ContainmentInput;

    const cachedOp = cachedOperationsRef.current.get(opKey);
    if (cachedOp) {
      // Retry attempt: exactly reuse the same Idempotency-Key and first payload (including original expectedVersion)
      idempotencyKey = cachedOp.idempotencyKey;
      payload = cachedOp.payload;
    } else {
      // First attempt: check control version and server status
      let expectedVersion: number;
      let serverNodeStatus: string | null;
      let serverSettled: boolean;
      try {
        const ctrl = await apiClient<ContainmentView>(`/v1/nodes/${encodeURIComponent(nodeId)}/control`, {
          expectedStatus: 200,
        });
        if (isValidContainmentView(ctrl) && ctrl.nodeId === nodeId) {
          expectedVersion = ctrl.version;
          serverNodeStatus = ctrl.nodeStatus;
          serverSettled = ctrl.settled;
        } else {
          setDrainError('노드 제어 버전(expectedVersion) 응답 형식 또는 nodeId 불일치로 작업을 중단했습니다 (fail-closed).');
          return;
        }

        // Update local cache of server control status
        setNodeControlStatuses((prev) => ({
          ...prev,
          [nodeId]: { nodeStatus: serverNodeStatus, version: expectedVersion, settled: serverSettled },
        }));

        // Invariant: Server status must match user's displayed intention
        // If user wants 'drain', server must NOT already be draining/quarantined.
        // If user wants 'resume', server MUST be draining/quarantined.
        const isServerDrained = serverNodeStatus === 'draining' || serverNodeStatus === 'quarantined';
        const serverDiffers = targetAction === 'drain' ? isServerDrained : !isServerDrained;
        if (serverDiffers) {
          setDrainError('상태 변경됨·새로고침: 서버의 노드 제어 상태가 화면에 표시된 의도와 달라 작업을 중단했습니다. 새로고침 후 다시 시도하십시오.');
          return;
        }
      } catch (err: any) {
        console.error('Failed to fetch node control version:', err);
        const codeStr = err?.problem?.code ? `[${err.problem.code} (${err.problem.status})]` : err?.problem?.status ? `[${err.problem.status}]` : '';
        setDrainError(`노드 제어 버전(expectedVersion) 사전 조회 실패: ${codeStr} ${err?.problem?.title || err?.message || '조회 실패'}`);
        return;
      }

      const mismatch = knownMismatch(drainApprovalId, targetAction, nodeId, expectedVersion, drainReasonCode);
      if (mismatch) {
        setDrainError(`이 승인은 쓸 수 없습니다: ${mismatch} 새로 요청하세요.`);
        return;
      }

      idempotencyKey = generateIdempotencyKey(`containment_${nodeId}_${targetAction}`);
      payload = {
        expectedVersion,
        reasonCode: drainReasonCode,
        approvalId: drainApprovalId,
      };

      // Cache for retry idempotency
      cachedOperationsRef.current.set(opKey, {
        idempotencyKey,
        payload,
        targetAction,
      });
    }

    const endpoint = `/v1/nodes/${encodeURIComponent(nodeId)}/${targetAction}`;

    try {
      const result = await apiClient<ContainmentResult>(endpoint, {
        method: 'POST',
        idempotencyKey,
        body: JSON.stringify(payload),
        expectedStatus: CONTAINMENT_SUCCESS_STATUS[targetAction],
      });

      // Invariant: Successful response MUST be validated by strict isValidContainmentResult. Do NOT trust blindly or synthesize!
      if (!isValidContainmentResult(result, targetAction, drainApprovalId, nodeId)) {
        setDrainError('응답 오류: 서버 응답에 canonical control 필드가 누락되었거나 ContainmentResult 규격 불일치(requestId/approvalId/operation/nodeId/control 불일치 또는 위장)로 작업을 중단했습니다 (fail-closed).');
        return;
      }

      // Success: clear cached retry operation
      cachedOperationsRef.current.delete(opKey);

      applyResult(result);
      return;
    } catch (err: any) {
      console.error(`Failed to execute node ${targetAction} on control plane:`, err);
      // Invariant: Non-retryable final failures (e.g. 409 GRAPH-0003, 403, 422, or retryable === false)
      // MUST clear the cache so subsequent user clicks re-query canonical /control and get fresh expectedVersion.
      // Cache is maintained ONLY for network errors or transient/retryable failures (5xx, 408, 429, retryable === true).
      const isProblem = !!err?.problem;
      const status = err?.problem?.status;
      const retryableFlag = err?.problem?.retryable;

      const isTransientStatus = status === 408
        || status === 429
        || (typeof status === 'number' && status >= 500);
      const shouldKeepCache = !isProblem
        || (retryableFlag !== false && (
          isTransientStatus
          || (retryableFlag === true && status !== 409 && status !== 403 && status !== 422)
        ));

      if (!shouldKeepCache) {
        cachedOperationsRef.current.delete(opKey);
      }

      if (err?.problem) {
        const p = err.problem;
        const codeStr = p.code ? `[${p.code} (${p.status})]` : `[${p.status}]`;
        setDrainError(`${codeStr} ${p.title}: ${p.detail}`);
      } else {
        setDrainError(`노드 ${targetAction === 'drain' ? '비우기(Drain)' : '재개'} 동기화 실패: ${err?.message || '제어 평면 오류'}`);
      }
    }

    if (onRefreshNodes) {
      onRefreshNodes();
    }
  };

  const [showKillSwitchModal, setShowKillSwitchModal] = useState(false);
  const modalRef = useRef<HTMLDivElement>(null);
  const cancelBtnRef = useRef<HTMLButtonElement>(null);
  const previousActiveElementRef = useRef<HTMLElement | null>(null);

  const handleOpenKillSwitchModal = () => {
    previousActiveElementRef.current = (document.activeElement as HTMLElement) || null;
    setKillSwitchError(null);
    setShowKillSwitchModal(true);
  };

  const handleCloseKillSwitchModal = () => {
    setShowKillSwitchModal(false);
    setTimeout(() => {
      const toggleBtn = document.querySelector('[data-testid="emergency-kill-switch-toggle-btn"]') as HTMLElement | null;
      const prevEl = previousActiveElementRef.current;
      if (prevEl && document.body.contains(prevEl) && !prevEl.textContent?.includes('Kill Switch 해제')) {
        prevEl.focus();
      } else if (toggleBtn) {
        toggleBtn.focus();
      }
    }, 0);
  };

  useEffect(() => {
    if (!showKillSwitchModal) return;

    // Initial focus on cancel button
    const timer = setTimeout(() => {
      cancelBtnRef.current?.focus();
    }, 0);

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        handleCloseKillSwitchModal();
        return;
      }

      if (e.key === 'Tab') {
        if (!modalRef.current) return;
        const focusableEls = modalRef.current.querySelectorAll<HTMLElement>(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        );
        if (focusableEls.length === 0) return;
        const firstEl = focusableEls[0];
        const lastEl = focusableEls[focusableEls.length - 1];

        if (e.shiftKey) {
          if (document.activeElement === firstEl || !modalRef.current.contains(document.activeElement)) {
            e.preventDefault();
            lastEl.focus();
          }
        } else {
          if (document.activeElement === lastEl || !modalRef.current.contains(document.activeElement)) {
            e.preventDefault();
            firstEl.focus();
          }
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [showKillSwitchModal]);

  const { containerRef: killSwitchModalRef, handleKeyDown: handleKillSwitchKeyDown } = useModalA11y({
    isOpen: showKillSwitchModal,
    onClose: () => setShowKillSwitchModal(false),
  });

  const killSwitchActive = backendKillSwitch.status === 'active';

  const isKillSwitchReady =
    (backendKillSwitch.status === 'active' || backendKillSwitch.status === 'inactive') &&
    typeof backendKillSwitch.version === 'number';

  const canConfirmKillSwitch = Boolean(
    actor &&
    !killSwitchLoading &&
    isKillSwitchReady &&
    isValidUuid(killSwitchApprovalId)
  );

  // 5. Toggle Emergency Kill Switch via Real Backend API
  const handleConfirmKillSwitch = async () => {
    if (!actor) {
      setKillSwitchError('비상 정지(Kill Switch) 명령을 실행하려면 인증된 관리자 식별자(actor)가 필수입니다.');
      return;
    }
    if (backendKillSwitch.status !== 'active' && backendKillSwitch.status !== 'inactive') {
      setKillSwitchError('백엔드 제어 평면 상태가 정상이 아니어서 비상 정지 변경을 수행할 수 없습니다 (fail-closed).');
      return;
    }
    if (typeof backendKillSwitch.version !== 'number') {
      setKillSwitchError('백엔드 제어 평면 버전 정보가 유효하지 않아 비상 정지 변경을 수행할 수 없습니다.');
      return;
    }
    if (!isValidUuid(killSwitchApprovalId)) {
      setKillSwitchError('유효한 Containment 승인 UUID(approvalId)가 필요합니다. 표준 UUIDv4 형식을 입력하십시오 (공백 불가).');
      return;
    }

    const isCurrentlyActive = backendKillSwitch.status === 'active';
    const targetAction: 'kill' | 'clear' = isCurrentlyActive ? 'clear' : 'kill';
    const endpoint = isCurrentlyActive ? '/v1/operations/kill-switch/clear' : '/v1/operations/kill-switch';
    const expectedStatus = CONTAINMENT_SUCCESS_STATUS[targetAction];
    const currentVersion = backendKillSwitch.version;

    const mismatch = knownMismatch(killSwitchApprovalId, targetAction, null, currentVersion, killSwitchReasonCode);
    if (mismatch) {
      setKillSwitchError(`이 승인은 쓸 수 없습니다: ${mismatch} 새로 요청하세요.`);
      return;
    }

    const payload: ContainmentInput = {
      expectedVersion: currentVersion,
      reasonCode: killSwitchReasonCode,
      approvalId: killSwitchApprovalId,
    };

    setKillSwitchLoading(true);
    setKillSwitchError(null);

    try {
      const result = await apiClient<ContainmentResult>(endpoint, {
        method: 'POST',
        body: JSON.stringify(payload),
        headers: {
          'Idempotency-Key': killSwitchIdempotencyKey,
        },
        expectedStatus,
      });

      if (!isValidContainmentResult(result, targetAction, killSwitchApprovalId)) {
        setKillSwitchError('백엔드 제어 평면 응답 형식 또는 제어 상태 불일치 [CONTRACT-MISMATCH]');
        await fetchBackendKillSwitch();
        return;
      }

      applyResult(result);
      setKillSwitchIdempotencyKey(generateIdempotencyKey('killswitch'));
      handleCloseKillSwitchModal();
    } catch (err: any) {
      const problemCode =
        err?.problem?.code ||
        err?.code ||
        (err?.problem?.status ? `HTTP ${err.problem.status}` : err?.status ? `HTTP ${err.status}` : 'UNKNOWN');
      const problemDetail = err?.problem?.detail || err?.message || '비상 정지 API 요청 처리에 실패했습니다.';
      setKillSwitchError(`[${problemCode}] ${problemDetail}`);
    } finally {
      setKillSwitchLoading(false);
    }
  };

  return (
    <div style={{ padding: '24px', maxWidth: '1400px', margin: '0 auto', display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <LongRunGatePanel />

      {/* Emergency Kill Switch Banner if Active */}
      {killSwitchActive && (
        <div
          role="alert"
          data-testid="kill-switch-active-banner"
          style={{
            backgroundColor: 'var(--color-bg-subtle)',
            border: '2px solid var(--color-status-offline)',
            borderRadius: '8px',
            padding: '16px 20px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <div>
            <div style={{ color: 'var(--color-status-offline)', fontWeight: 'bold', fontSize: '16px' }}>
              🚨 비상 정지가 켜져 있습니다
            </div>
            <div style={{ color: 'var(--color-text-secondary)', fontSize: '13px', marginTop: '4px' }}>
              서버가 모든 기기의 새 작업 시작을 막고 있습니다. 해제하려면 비상 정지 해제 승인을 받으세요.
            </div>
          </div>
          <div style={{ display: 'flex', gap: '8px' }}>
            <Button variant="secondary" size="sm" disabled={!actor} onClick={() => requestApproval('clear', null)}>
              해제 승인 요청
            </Button>
            <Button variant="danger" size="sm" onClick={handleOpenKillSwitchModal}>
              Kill Switch 해제
            </Button>
          </div>
        </div>
      )}

      {/* Admin Session Actor Missing Notice */}
      {!actor && (
        <div
          role="alert"
          data-testid="admin-auth-required-notice"
          style={{
            padding: '12px 16px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-offline)',
            borderRadius: '6px',
            color: 'var(--color-status-offline)',
            fontSize: '13px',
          }}
        >
          ⚠️ <strong>인증된 관리자 세션 부재</strong>: 관리자 세션 식별자(actor)가 확인되지 않았습니다. 노드 비우기(Drain) 및 비상 정지(Kill Switch)와 같은 제어 평면 변경 작업이 차단됩니다.
        </div>
      )}

      {drainError && (
        <div
          role="alert"
          data-testid="admin-drain-error-banner"
          style={{
            padding: '12px 16px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-offline)',
            borderRadius: '6px',
            color: 'var(--color-status-offline)',
            fontSize: '13px',
          }}
        >
          ❌ {drainError}
        </div>
      )}

      {lastResult && (
        <ContainmentProgress
          key={lastResult.requestId}
          result={lastResult}
          onView={applyControl}
          targetName={lastResult.control.nodeId === null
            ? '전체 기기'
            : nodes.find((n) => n.id === lastResult.control.nodeId)?.hostname ?? lastResult.control.nodeId}
        />
      )}

      {/* Header Bar with Sub-tabs and Emergency Kill Switch Button */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          backgroundColor: 'var(--color-bg-surface)',
          border: '1px solid var(--color-border-subtle)',
          borderRadius: '8px',
          padding: '12px 20px',
        }}
      >
        <div style={{ display: 'flex', gap: '8px' }}>
          <Button
            size="sm"
            variant={activeSubTab === 'approval' ? 'primary' : 'secondary'}
            onClick={() => setActiveSubTab('approval')}
          >
            승인 요청·결정
          </Button>
          <Button
            size="sm"
            variant={activeSubTab === 'drain' ? 'primary' : 'secondary'}
            onClick={() => setActiveSubTab('drain')}
          >
            노드 Drain 통제 (ADR-054)
          </Button>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: '6px' }}>
          <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
            <label style={{ fontSize: '11px', color: 'var(--color-text-secondary)', display: 'flex', alignItems: 'center', gap: '4px' }}>
              사유:
              <select
                data-testid="kill-switch-reason-select"
                value={displayedReason}
                disabled={Boolean(approvedReason && !manualReason)}
                onChange={(e) => {
                  setManualReason(e.target.value as typeof manualReason);
                  setKillSwitchIdempotencyKey(generateIdempotencyKey('killswitch'));
                }}
                style={{
                  padding: '3px 6px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-border-subtle)',
                  borderRadius: '4px',
                  color: 'var(--color-text-primary)',
                  fontSize: '11px',
                }}
              >
                <option value="">승인 사유 선택</option>
                <option value="operator_request">operator_request</option>
                <option value="incident">incident</option>
                <option value="maintenance">maintenance</option>
              </select>
            </label>
            <label style={{ fontSize: '11px', color: 'var(--color-text-secondary)', display: 'flex', alignItems: 'center', gap: '4px' }}>
              승인ID:
              <input
                data-testid="input-kill-switch-approval-id"
                type="text"
                value={killSwitchApprovalId}
                onChange={(e) => {
                  if (isValidUuid(killSwitchApprovalId) || knownApprovals.has(e.target.value.toLowerCase())) setManualReason('');
                  setKillSwitchApprovalId(e.target.value);
                  setKillSwitchError(null);
                  setKillSwitchIdempotencyKey(generateIdempotencyKey('killswitch'));
                }}
                placeholder="UUIDv4"
                style={{
                  width: '180px',
                  padding: '3px 6px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-border-subtle)',
                  borderRadius: '4px',
                  color: 'var(--color-text-primary)',
                  fontSize: '11px',
                  fontFamily: 'monospace',
                }}
              />
            </label>
            <Button
              size="sm"
              variant={killSwitchActive ? 'secondary' : 'danger'}
              onClick={handleOpenKillSwitchModal}
              disabled={!actor}
              aria-disabled={!actor}
              title={!actor ? '관리자 세션 식별자(actor)가 필요합니다.' : undefined}
              data-testid="emergency-kill-switch-toggle-btn"
            >
              {killSwitchActive ? 'Kill Switch 해제' : '🚨 긴급 Kill Switch 발동'}
            </Button>
          </div>
          <div data-testid="backend-kill-switch-status" style={{ fontSize: '11px', color: 'var(--color-text-secondary)' }}>
            백엔드 제어 평면: {
              backendKillSwitch.status === 'loading'
                ? '확인 중...'
                : backendKillSwitch.status === 'active'
                ? (typeof backendKillSwitch.version === 'number' ? `🚨 ACTIVE (v${backendKillSwitch.version})` : '🚨 ACTIVE')
                : backendKillSwitch.status === 'inactive'
                ? (typeof backendKillSwitch.version === 'number' ? `✔ INACTIVE (v${backendKillSwitch.version})` : '✔ INACTIVE')
                : `⚠️ 알 수 없음 · ${backendKillSwitch.message}`
            } · 읽은 시각: {killSwitchRead.at === null ? '없음' : new Date(killSwitchRead.at).toLocaleTimeString('ko-KR')} (GET /v1/operations/kill-switch)
          </div>
        </div>
      </div>

      {/* Kept mounted so a request in progress survives a tab change. */}
      <div hidden={activeSubTab !== 'approval'}>
        <ContainmentApprovalPanel
          nodes={nodes}
          nodesCurrent={nodesCurrent}
          actor={actor}
          preset={preset}
          onApproval={rememberApproval}
          onResult={applyResult}
        />
        <ApprovalModePanel actor={actor} />
      </div>

      {/* Node drain, resume and quarantine (ADR-054) */}
      {activeSubTab === 'drain' && (
        <div
          style={{
            backgroundColor: 'var(--color-bg-surface)',
            border: '1px solid var(--color-border-subtle)',
            borderRadius: '8px',
            padding: '20px',
            display: 'flex',
            flexDirection: 'column',
            gap: '16px',
          }}
        >
          <div>
            <h3 style={{ margin: 0, fontSize: '16px', color: 'var(--color-text-primary)' }}>
              클러스터 노드 Drain 및 스케줄링 통제 (ADR-054)
            </h3>
            <p style={{ margin: '4px 0 0 0', fontSize: '12px', color: 'var(--color-text-secondary)' }}>
              비우기(Drain)는 점검할 기기에 새 작업을 배정하지 않는 조치입니다. 접수된 뒤 남은 작업이 모두 끝나야 비우기가 완료됩니다.
            </p>
            <p data-testid="quarantine-explanation" style={{ margin: '4px 0 0 0', fontSize: '12px', color: 'var(--color-text-secondary)' }}>
              격리는 믿을 수 없는 기기를 서버가 쓰지 못하게 막는 조치입니다. 실행 중인 작업을 강제로 멈추지는 않습니다. 풀려면 재개 승인을 새로 받아야 하고, 인증서를 폐기한 기기는 철수한 뒤 새로 등록해야 합니다.
            </p>
          </div>

          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              gap: '10px',
              padding: '14px',
              backgroundColor: 'var(--color-bg-subtle)',
              borderRadius: '6px',
              border: '1px solid var(--color-border-subtle)',
            }}
          >
            <div style={{ display: 'flex', gap: '16px', alignItems: 'center', flexWrap: 'wrap' }}>
              <label style={{ fontSize: '12px', color: 'var(--color-text-secondary)' }}>
                사유 코드 (Reason Code):
                <select
                  data-testid="drain-reason-code-select"
                  value={drainReasonCode}
                  onChange={(e) => setDrainReasonCode(e.target.value as any)}
                  style={{
                    marginLeft: '8px',
                    padding: '6px 10px',
                    backgroundColor: 'var(--color-bg-surface)',
                    border: '1px solid var(--color-border-subtle)',
                    borderRadius: '4px',
                    color: 'var(--color-text-primary)',
                    fontSize: '12px',
                  }}
                >
                  <option value="maintenance">maintenance (유지보수)</option>
                  <option value="incident">incident (장애 조치)</option>
                  <option value="operator_request">operator_request (운영자 요청)</option>
                </select>
              </label>

              <label style={{ fontSize: '12px', color: 'var(--color-text-secondary)', flex: 1, minWidth: '320px', display: 'flex', alignItems: 'center' }}>
                <span>승인 식별자 (Approval ID):</span>
                <input
                  type="text"
                  data-testid="drain-approval-id-input"
                  value={drainApprovalId}
                  onChange={(e) => setDrainApprovalId(e.target.value)}
                  placeholder="UUIDv4 (예: 550e8400-e29b-41d4-a716-446655440000)"
                  style={{
                    marginLeft: '8px',
                    flex: 1,
                    padding: '6px 10px',
                    backgroundColor: 'var(--color-bg-surface)',
                    border: `1px solid ${isValidUuid(drainApprovalId) ? 'var(--color-status-online)' : 'var(--color-status-offline)'}`,
                    borderRadius: '4px',
                    color: 'var(--color-text-primary)',
                    fontSize: '12px',
                    fontFamily: 'var(--font-mono, monospace)',
                  }}
                />
              </label>
            </div>

            {!isValidUuid(drainApprovalId) && (
              <div
                role="alert"
                data-testid="drain-approval-required-notice"
                style={{ fontSize: '12px', color: 'var(--color-status-offline)' }}
              >
                ⚠️ 유효한 Containment 승인 UUID(UUIDv4) 입력이 필수입니다. 합성 UUID는 거부되며, 입력되지 않으면 노드 Drain/Resume 실행이 비활성화됩니다.
              </div>
            )}
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            {nodes.map((n) => {
              const control = nodeControlStatuses[n.id];
              const isDrained = isDrainedNode(n);
              const isQuarantined = (control?.nodeStatus ?? n.status) === 'quarantined';
              // A control reading of `online` only says that the Node was neither drained nor quarantined then.
              const status = control?.nodeStatus && control.nodeStatus !== 'online' ? control.nodeStatus : n.status;
              // `active` only says the Node is registered, so it needs a fresh report just as `online` does.
              const shown = shownNodeStatus(
                { ...n, status: (status === 'active' ? 'online' : status) as NodeItem['status'] }, nodesCurrent);
              const isAvailable = shown === 'online';
              const stateLabel = isQuarantined
                ? '격리됨 (새 작업 차단)'
                : isDrained
                ? !control
                  ? '비우기 접수됨 (완료 여부 미확인)'
                  : control.settled ? '비우기 완료 (남은 작업 없음)' : '비우는 중 (남은 작업 있음)'
                : isAvailable
                ? '사용 가능'
                : shown === 'offline' ? '오프라인' : '상태 미확인';
              return (
                <div
                  key={n.id}
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    padding: '14px 18px',
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: `1px solid ${isDrained ? 'var(--color-status-offline)' : 'var(--color-border-subtle)'}`,
                    borderRadius: '6px',
                  }}
                >
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                      <span style={{ fontWeight: 600, color: 'var(--color-text-primary)', fontSize: '14px' }}>
                        {n.hostname}
                      </span>
                      <code style={{ fontSize: '11px', color: 'var(--color-brand-hover)' }}>{n.id}</code>
                      <span
                        data-testid={`node-control-state-${n.id}`}
                        style={{
                          fontSize: '11px',
                          padding: '2px 8px',
                          borderRadius: '12px',
                          backgroundColor: 'var(--color-bg-surface)',
                          border: `1px solid ${isAvailable ? 'var(--color-status-online)' : 'var(--color-status-offline)'}`,
                          color: isAvailable ? 'var(--color-status-online)' : 'var(--color-status-offline)',
                          fontWeight: 600,
                        }}
                      >
                        {stateLabel}
                      </span>
                      {n.observationOnly && (
                        <span style={{ fontSize: '11px', padding: '2px 8px', borderRadius: '12px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-status-degraded)', color: 'var(--color-status-degraded)' }}>
                          관측 전용
                        </span>
                      )}
                    </div>
                    <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)' }}>
                      {n.telemetryUnavailable ? '자원 정보 미관측' : `OS: ${n.os.toUpperCase()} • CPU: ${n.cpuCores}C (${n.cpuUsagePercent}%) • RAM: ${(n.memoryTotalBytes / 1024 ** 3).toFixed(0)} GiB`}
                      {n.gpuName && ` • GPU: ${n.gpuName}`}
                      <div data-testid={`node-report-${n.id}`}>{nodeReportText(n, nodesCurrent)}</div>
                    </div>
                  </div>

                  <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                    <Button size="sm" variant="ghost" disabled={!actor} onClick={() => handleReadControl(n.id)} data-testid={`read-control-btn-${n.id}`}>
                      제어 상태 조회
                    </Button>
                    <Button size="sm" variant="secondary" disabled={!actor} onClick={() => requestApproval(isDrained ? 'resume' : 'drain', n.id)} data-testid={`request-drain-btn-${n.id}`}>
                      {isDrained ? '재개 승인 요청' : '비우기 승인 요청'}
                    </Button>
                    {!isQuarantined && (
                      <Button size="sm" variant="secondary" disabled={!actor} onClick={() => requestApproval('quarantine', n.id)} data-testid={`request-quarantine-btn-${n.id}`}>
                        기기 격리 승인 요청
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant={isDrained ? 'primary' : 'danger'}
                      onClick={() => handleToggleDrain(n.id, isDrained)}
                      disabled={!actor || !isValidUuid(drainApprovalId)}
                      title={
                        !actor
                          ? '관리자 세션 식별자(actor)가 필요합니다.'
                          : !isValidUuid(drainApprovalId)
                          ? '유효한 승인 UUID(approvalId)가 필요합니다.'
                          : undefined
                      }
                      data-testid={`drain-node-btn-${n.id}`}
                    >
                      {isQuarantined ? '격리 해제 (재개)' : isDrained ? '✔ Drain 해제 (Schedulable)' : '🚨 Node Drain'}
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Emergency Kill Switch Confirmation Modal */}
      {showKillSwitchModal && (
        <div
          ref={killSwitchModalRef}
          role="dialog"
          aria-modal="true"
          aria-labelledby="kill-switch-modal-title"
          onKeyDown={handleKillSwitchKeyDown}
          tabIndex={-1}
          data-testid="kill-switch-modal"
          style={{
            position: 'fixed',
            inset: 0,
            backgroundColor: 'var(--color-bg-backdrop)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 1000,
            padding: '20px',
          }}
        >
          <div
            ref={modalRef}
            tabIndex={-1}
            style={{
              width: '100%',
              maxWidth: '520px',
              backgroundColor: 'var(--color-bg-surface)',
              border: '2px solid var(--color-status-offline)',
              borderRadius: '8px',
              padding: '24px',
              display: 'flex',
              flexDirection: 'column',
              gap: '16px',
            }}
          >
            <h3 id="kill-switch-modal-title" style={{ margin: 0, color: 'var(--color-status-offline)', fontSize: '18px' }}>
              {killSwitchActive
                ? 'Kill Switch 비활성화(해제) 확인'
                : '🚨 긴급 Kill Switch 발동 확인'}
            </h3>
            {killSwitchError && (
              <div
                role="alert"
                data-testid="kill-switch-error-banner"
                style={{
                  padding: '10px 14px',
                  borderRadius: '6px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-offline)',
                  color: 'var(--color-status-offline)',
                  fontSize: '12px',
                }}
              >
                🚨 {killSwitchError}
              </div>
            )}
            <div
              role="status"
              data-testid="kill-switch-scope-notice"
              style={{
                padding: '10px 14px',
                borderRadius: '6px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-degraded)',
                color: 'var(--color-status-degraded)',
                fontSize: '12px',
                lineHeight: '1.5',
              }}
            >
              이 확인은 서버에 바로 반영됩니다. 서버가 접수한 뒤에도 남은 작업이 정리될 때까지 시간이 걸리며, 진행 상태를 화면 위에 표시합니다. 비상 정지 중에도 기기 비우기와 격리는 할 수 있지만, 재개는 해제한 뒤에만 됩니다.
            </div>
            {!isValidUuid(killSwitchApprovalId.trim()) && (
              <div
                role="alert"
                data-testid="kill-switch-approval-required-notice"
                style={{
                  padding: '8px 12px',
                  borderRadius: '6px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-offline)',
                  color: 'var(--color-status-offline)',
                  fontSize: '12px',
                }}
              >
                ⚠️ 유효한 Containment 승인 UUID(UUIDv4) 입력이 필수입니다. 상단 제어바에서 승인 식별자를 입력해야 확정할 수 있습니다 (fail-closed).
              </div>
            )}
            {!isKillSwitchReady && (
              <div
                role="alert"
                data-testid="kill-switch-backend-unready-notice"
                style={{
                  padding: '8px 12px',
                  borderRadius: '6px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-offline)',
                  color: 'var(--color-status-offline)',
                  fontSize: '12px',
                }}
              >
                ⚠️ 백엔드 제어 평면 상태가 정상이 아니어서 비상 정지 변경이 비활성화되었습니다 ({backendKillSwitch.status === 'loading' ? '확인 중' : backendKillSwitch.status === 'error' ? backendKillSwitch.message : '버전 정보 부재'}).
              </div>
            )}
            <div
              data-testid="kill-switch-params-summary"
              style={{
                display: 'flex',
                flexDirection: 'column',
                gap: '8px',
                fontSize: '12px',
                color: 'var(--color-text-secondary)',
                backgroundColor: 'var(--color-bg-subtle)',
                padding: '12px 14px',
                borderRadius: '6px',
                border: '1px solid var(--color-border-subtle)',
              }}
            >
              <div>
                <span style={{ color: 'var(--color-text-secondary)' }}>비상 정지 사유 (reasonCode): </span>
                <span style={{ fontFamily: 'monospace', color: 'var(--color-brand-hover)' }}>{displayedReason || '승인 사유 미확인 · 운영자 요청(operator_request)으로 전송'}</span>
              </div>
              <div>
                <span style={{ color: 'var(--color-text-secondary)' }}>승인 식별자 (approvalId): </span>
                <span style={{ fontFamily: 'monospace', color: isValidUuid(killSwitchApprovalId.trim()) ? 'var(--color-status-online)' : 'var(--color-status-offline)' }}>
                  {killSwitchApprovalId.trim() || '(미입력 - 상단 제어바에서 설정)'}
                </span>
              </div>
              <div>
                <span style={{ color: 'var(--color-text-secondary)' }}>멱등키 (Idempotency-Key): </span>
                <span style={{ fontFamily: 'monospace', color: 'var(--color-text-secondary)', fontSize: '11px' }}>{killSwitchIdempotencyKey}</span>
              </div>
            </div>
            <p style={{ margin: 0, color: 'var(--color-text-secondary)', fontSize: '13px', lineHeight: '20px' }}>
              {killSwitchActive
                ? '해제하면 서버가 새 작업 시작을 다시 허용합니다. 남은 작업이 있으면 서버가 거절합니다.'
                : '발동하면 서버가 모든 기기의 새 작업 시작을 막고 끝나지 않은 작업에 취소를 요청합니다.'}
            </p>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px' }}>
              <Button
                ref={cancelBtnRef}
                size="sm"
                variant="secondary"
                onClick={handleCloseKillSwitchModal}
                data-testid="kill-switch-cancel-btn"
              >
                취소
              </Button>
              <Button
                size="sm"
                variant={killSwitchActive ? 'primary' : 'danger'}
                onClick={handleConfirmKillSwitch}
                disabled={!canConfirmKillSwitch}
                aria-disabled={!canConfirmKillSwitch}
                title={
                  !actor
                    ? '관리자 세션 식별자(actor)가 필요합니다.'
                    : !isKillSwitchReady
                    ? '백엔드 제어 평면 상태가 정상이 아니거나 확인 중입니다.'
                    : !isValidUuid(killSwitchApprovalId.trim())
                    ? '유효한 Containment 승인 UUID(approvalId)가 필요합니다.'
                    : undefined
                }
                data-testid="kill-switch-confirm-btn"
              >
                {killSwitchLoading
                  ? '처리 중...'
                  : `${displayedReason ? '' : '운영자 요청으로 '}${killSwitchActive ? '해제 실행' : '긴급 발동 확정'}`}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
