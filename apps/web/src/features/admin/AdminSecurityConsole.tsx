import React, { useState, useEffect, useRef, useCallback } from 'react';
import { NodeItem, SyntheticGpuResult, ContainmentInput, ContainmentView, ContainmentResult } from '@/contracts/types';
import { Button } from '@/shared/ui/Button';
import { useModalA11y } from '@/shared/ui/useModalA11y';
import { apiClient } from '@/shared/api/client';
import { SecurityControlManager } from './securityEngine';
import { LongRunGatePanel } from './LongRunGatePanel';
import { ContainmentApprovalControl } from './ContainmentApprovalControl';
import type { ContainmentApprovalView } from '../../../../../packages/contracts-ts/src';

export const RFC4122_UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function isValidUuid(id: unknown): id is string {
  return typeof id === 'string' && RFC4122_UUID_REGEX.test(id);
}

export const NODE_ID_REGEX = /^nod_[0-9A-HJKMNP-TV-Z]{26}$/;

export function isValidNodeId(id: unknown): id is string {
  return typeof id === 'string' && NODE_ID_REGEX.test(id);
}

export const MAX_SAFE_CONTRACT_INTEGER = 9007199254740991; // 2^53 - 1 (core.schema.json maximum)

function isValidContractInteger(n: unknown): n is number {
  return (
    typeof n === 'number' &&
    Number.isInteger(n) &&
    n >= 0 &&
    n <= MAX_SAFE_CONTRACT_INTEGER
  );
}

const ALLOWED_CONTAINMENT_VIEW_KEYS = new Set([
  'nodeId',
  'version',
  'killSwitchActive',
  'nodeStatus',
  'activeLeases',
  'pendingDeliveries',
  'unsettledRuns',
  'settled',
]);

export function isValidContainmentView(v: unknown): v is ContainmentView {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return false;
  const o = v as Record<string, unknown>;
  const keys = Object.keys(o);
  for (const k of keys) {
    if (!ALLOWED_CONTAINMENT_VIEW_KEYS.has(k)) return false;
  }
  const validNodeId = o.nodeId === null || isValidNodeId(o.nodeId);
  const validVersion = isValidContractInteger(o.version);
  const validKillSwitch = typeof o.killSwitchActive === 'boolean';
  const validNodeStatus =
    o.nodeStatus === null ||
    o.nodeStatus === 'online' ||
    o.nodeStatus === 'offline' ||
    o.nodeStatus === 'draining' ||
    o.nodeStatus === 'quarantined';
  const validActiveLeases = isValidContractInteger(o.activeLeases);
  const validPendingDeliveries = isValidContractInteger(o.pendingDeliveries);
  const validUnsettledRuns = isValidContractInteger(o.unsettledRuns);
  const validSettled = typeof o.settled === 'boolean';

  return (
    validNodeId &&
    validVersion &&
    validKillSwitch &&
    validNodeStatus &&
    validActiveLeases &&
    validPendingDeliveries &&
    validUnsettledRuns &&
    validSettled
  );
}

const ALLOWED_CONTAINMENT_RESULT_KEYS = new Set([
  'requestId',
  'operation',
  'approvalId',
  'control',
]);

export function isValidContainmentResult(
  r: unknown,
  expectedOperation: 'kill' | 'clear' | 'drain' | 'resume',
  expectedApprovalId: string,
  expectedNodeId?: string | null
): r is ContainmentResult {
  if (!r || typeof r !== 'object' || Array.isArray(r)) return false;
  const res = r as Record<string, unknown>;
  const keys = Object.keys(res);
  for (const k of keys) {
    if (!ALLOWED_CONTAINMENT_RESULT_KEYS.has(k)) return false;
  }

  if (!isValidUuid(res.requestId)) return false;
  if (res.operation !== expectedOperation) return false;
  if (!isValidUuid(res.approvalId)) return false;
  if (res.approvalId.toLowerCase() !== expectedApprovalId.toLowerCase()) return false;

  if (!isValidContainmentView(res.control)) return false;

  if (expectedOperation === 'kill' || expectedOperation === 'clear') {
    // Global kill-switch route는 nodeId === null 결속
    if (res.control.nodeId !== null) return false;
    const expectedKillSwitchActive = expectedOperation === 'kill';
    if (res.control.killSwitchActive !== expectedKillSwitchActive) return false;
  } else if (expectedOperation === 'drain') {
    // Node-scoped drain: nodeId 일치 & control.nodeStatus 정본 상태 전이 검증 (draining | drained)
    if (expectedNodeId !== undefined) {
      if (res.control.nodeId !== expectedNodeId) return false;
    } else {
      if (res.control.nodeId === null || !isValidNodeId(res.control.nodeId)) return false;
    }
    // operation 'drain'인데 nodeStatus 'online' 등 모순 응답 거부 (정본 enum: online, offline, draining, quarantined)
    if (res.control.nodeStatus !== 'draining') {
      return false;
    }
  } else if (expectedOperation === 'resume') {
    // Node-scoped resume: nodeId 일치 & control.nodeStatus 정본 상태 전이 검증 (online)
    if (expectedNodeId !== undefined) {
      if (res.control.nodeId !== expectedNodeId) return false;
    } else {
      if (res.control.nodeId === null || !isValidNodeId(res.control.nodeId)) return false;
    }
    // operation 'resume'인데 nodeStatus 'draining', 'drained' 등 모순 응답 거부
    if (res.control.nodeStatus !== 'online') {
      return false;
    }
  }

  return true;
}

function generateIdempotencyKey(prefix: string): string {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}

export interface AdminSecurityConsoleProps {
  nodes: NodeItem[];
  onRefreshNodes?: () => void;
  currentUser?: { id: string; name: string; role: string; tenantId?: string } | null;
}

export const AdminSecurityConsole: React.FC<AdminSecurityConsoleProps> = ({ nodes, onRefreshNodes, currentUser }) => {
  const [secManager] = useState<SecurityControlManager>(() => new SecurityControlManager());
  const [activeSubTab, setActiveSubTab] = useState<'audit' | 'isolation' | 'gpu' | 'backup' | 'drain'>('audit');
  const [status, setStatus] = useState(secManager.getStatus());
  const [auditLogs, setAuditLogs] = useState(secManager.getAuditLogs());
  const [drainError, setDrainError] = useState<string | null>(null);
  const [drainReasonCode, setDrainReasonCode] = useState<'maintenance' | 'incident' | 'operator_request'>('maintenance');
  const [drainApprovals, setDrainApprovals] = useState<Record<string, ContainmentApprovalView | null>>({});
  const [legacyDrainApprovalId, setLegacyDrainApprovalId] = useState('');
  const [showContainmentPanels, setShowContainmentPanels] = useState(false);
  type BackendKillSwitchState =
    | { status: 'loading' }
    | { status: 'active'; version: number }
    | { status: 'inactive'; version: number }
    | { status: 'error'; message: string };

  const [backendKillSwitch, setBackendKillSwitch] = useState<BackendKillSwitchState>({ status: 'loading' });
  const [killSwitchReasonCode, setKillSwitchReasonCode] = useState<'maintenance' | 'incident' | 'operator_request'>('operator_request');
  const [killSwitchApprovalId, setKillSwitchApprovalId] = useState<string>('');
  const [killSwitchError, setKillSwitchError] = useState<string | null>(null);
  const [killSwitchLoading, setKillSwitchLoading] = useState(false);
  const [killSwitchIdempotencyKey, setKillSwitchIdempotencyKey] = useState<string>(() => generateIdempotencyKey('killswitch'));
  const [gpuRunError, setGpuRunError] = useState<string | null>(null);
  interface CachedOperation {
    idempotencyKey: string;
    payload: ContainmentInput;
    targetAction: 'drain' | 'resume';
  }
  const cachedOperationsRef = useRef<Map<string, CachedOperation>>(new Map());
  const [nodeControlStatuses, setNodeControlStatuses] = useState<Record<string, { nodeStatus: string | null; version: number }>>({});

  const actor = currentUser?.id?.trim() || null;

  const fetchBackendKillSwitch = useCallback(async () => {
    try {
      const res = await apiClient<ContainmentView>('/v1/operations/kill-switch', {
        method: 'GET',
        expectedStatus: 200,
      });
      if (isValidContainmentView(res) && res.nodeId === null) {
        setBackendKillSwitch({
          status: res.killSwitchActive ? 'active' : 'inactive',
          version: res.version,
        });
      } else {
        setBackendKillSwitch({
          status: 'error',
          message: '조회 실패 [응답 형식 불일치]',
        });
      }
    } catch (err: any) {
      const code =
        err?.problem?.code ||
        (err?.problem?.status ? `HTTP ${err.problem.status}` : err?.status ? `HTTP ${err.status}` : 'UNKNOWN');
      setBackendKillSwitch({
        status: 'error',
        message: `조회 실패 [${code}]`,
      });
    }
  }, []);

  useEffect(() => {
    fetchBackendKillSwitch();
  }, [fetchBackendKillSwitch]);

  // Interactive states
  const [ledgerVerification, setLedgerVerification] = useState<{ isValid: boolean; checked: number } | null>(null);
  const [mountTestPath, setMountTestPath] = useState('/var/run/docker.sock');
  const [mountTestResult, setMountTestResult] = useState<string | null>(null);

  useEffect(() => {
    let changed = false;
    nodes.forEach((n) => {
      const isDrainingOnServer = n.status === 'draining' || (n as any).isDraining === true;
      if (isDrainingOnServer && !secManager.isNodeDrained(n.id)) {
        secManager.drainNode(n.id, 'system', 'Cluster control plane reported draining status');
        changed = true;
      }
    });
    if (changed) {
      refreshState();
    }
  }, [nodes]);

  const handleToggleDrain = async (nodeId: string, currentlyDrained?: boolean) => {
    if (!actor) {
      setDrainError('인증된 관리자 세션이 없습니다. 노드 격리(Drain) 명령은 로그인된 관리자 식별자(actor)가 필수입니다.');
      return;
    }
    const isNodeCurrentlyDrained = currentlyDrained !== undefined
      ? currentlyDrained
      : (nodeControlStatuses[nodeId]?.nodeStatus === 'draining' || nodeControlStatuses[nodeId]?.nodeStatus === 'quarantined' || secManager.isNodeDrained(nodeId));
    const targetAction: 'drain' | 'resume' = isNodeCurrentlyDrained ? 'resume' : 'drain';
    const approval = drainApprovals[nodeId];
    const drainApprovalId = approval?.status === 'approved' && approval.operation === targetAction &&
      approval.nodeId === nodeId && approval.reasonCode === drainReasonCode ? approval.approvalId : legacyDrainApprovalId;
    if (!isValidUuid(drainApprovalId)) {
      setDrainError('이 노드·작업·사유에 대한 두 사람 승인을 먼저 완료해 주세요.');
      return;
    }
    setDrainError(null);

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
      try {
        const ctrl = await apiClient<ContainmentView>(`/v1/nodes/${encodeURIComponent(nodeId)}/control`, {
          expectedStatus: 200,
        });
        if (isValidContainmentView(ctrl) && ctrl.nodeId === nodeId) {
          expectedVersion = ctrl.version;
          serverNodeStatus = ctrl.nodeStatus;
        } else {
          setDrainError('노드 제어 버전(expectedVersion) 응답 형식 또는 nodeId 불일치로 작업을 중단했습니다 (fail-closed).');
          return;
        }

        // Update local cache of server control status
        setNodeControlStatuses((prev) => ({
          ...prev,
          [nodeId]: { nodeStatus: serverNodeStatus, version: expectedVersion },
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
        expectedStatus: targetAction === 'drain' ? 202 : 200,
      });

      // Invariant: Successful response MUST be validated by strict isValidContainmentResult. Do NOT trust blindly or synthesize!
      if (!isValidContainmentResult(result, targetAction, drainApprovalId, nodeId)) {
        setDrainError('응답 오류: 서버 응답에 canonical control 필드가 누락되었거나 ContainmentResult 규격 불일치(requestId/approvalId/operation/nodeId/control 불일치 또는 위장)로 작업을 중단했습니다 (fail-closed).');
        return;
      }

      // Success: clear cached retry operation
      cachedOperationsRef.current.delete(opKey);

      const canonicalStatus = result.control.nodeStatus;
      const canonicalVersion = result.control.version;

      setNodeControlStatuses((prev) => ({
        ...prev,
        [nodeId]: { nodeStatus: canonicalStatus, version: canonicalVersion },
      }));

      if (canonicalStatus === 'draining' || canonicalStatus === 'quarantined') {
        secManager.drainNode(nodeId, actor, `[${drainReasonCode}] approval: ${drainApprovalId}`);
      } else {
        secManager.undrainNode(nodeId, actor);
      }
      refreshState();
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
        setDrainError(`노드 ${targetAction === 'drain' ? '격리(Drain)' : '재개'} 동기화 실패: ${err?.message || '제어 평면 오류'}`);
      }
    }

    if (onRefreshNodes) {
      onRefreshNodes();
    }
  };

  const gpuNodes = nodes.filter((n) => n.gpuName && n.gpuCount > 0);
  const [bypassRiskLevel, setBypassRiskLevel] = useState<'L1' | 'L2' | 'L3'>('L2');
  const [bypassTestResult, setBypassTestResult] = useState<string | null>(null);
  const [selectedGpuNodeId, setSelectedGpuNodeId] = useState<string>(() => gpuNodes[0]?.id || '');
  const [gpuResult, setGpuResult] = useState<SyntheticGpuResult | null>(null);
  const [isGpuRunning, setIsGpuRunning] = useState(false);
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
      if (prevEl && document.body.contains(prevEl) && !prevEl.textContent?.includes('Deactivate Kill Switch')) {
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

  const refreshState = () => {
    setStatus(secManager.getStatus());
    setAuditLogs(secManager.getAuditLogs());
  };

  // 1. Verify Ledger Cryptographic Hash Chaining
  const handleVerifyLedger = () => {
    const res = secManager.verifyLedgerIntegrity();
    setLedgerVerification({ isValid: res.isValid, checked: res.checkedRecords });
  };

  // 2. Test Docker Socket Mount
  const handleTestMount = (e: React.FormEvent) => {
    e.preventDefault();
    if (status.emergencyKillSwitchActive) {
      setMountTestResult('🛑 KILL SWITCH BLOCKED: 긴급 비상 정지(Kill Switch) 상태로 인해 마운트 검증 요청이 차단되었습니다.');
      return;
    }
    if (!actor) {
      setMountTestResult('🛑 ACCESS DENIED: 인증된 관리자 세션 식별자(actor)가 없어 마운트 경로 검증을 수행할 수 없습니다. (위조 식별자 합성 차단)');
      return;
    }
    const res = secManager.validateMountPath(mountTestPath, actor);
    refreshState();
    if (!res.allowed) {
      setMountTestResult(`🛑 ACCESS DENIED: ${res.reason}`);
    } else {
      setMountTestResult(`✔ MOUNT ALLOWED: Path ${mountTestPath} passed security checks.`);
    }
  };

  // 3. Test Approval Bypass
  const handleTestBypass = () => {
    if (status.emergencyKillSwitchActive) {
      setBypassTestResult('🛑 KILL SWITCH BLOCKED: 긴급 비상 정지(Kill Switch) 상태로 인해 승인 우회 검증 요청이 차단되었습니다.');
      return;
    }
    if (!actor) {
      setBypassTestResult('🛑 BYPASS BLOCKED: 인증된 관리자 세션 식별자(actor)가 없어 승인 우회 검증을 수행할 수 없습니다. (위조 식별자 합성 차단)');
      return;
    }
    const res = secManager.validateExecutionApproval(bypassRiskLevel, undefined, actor);
    refreshState();
    if (!res.allowed) {
      setBypassTestResult(`🛑 BYPASS BLOCKED: ${res.reason}`);
    } else {
      setBypassTestResult(`✔ TASK ALLOWED: ${bypassRiskLevel} does not require two-person rule.`);
    }
  };

  // 4. Run Synthetic GPU Benchmark
  const handleRunGpuBenchmark = () => {
    setGpuRunError(null);
    if (status.emergencyKillSwitchActive) {
      setGpuRunError('🛑 KILL SWITCH BLOCKED: 긴급 비상 정지(Kill Switch) 상태로 인해 합성 GPU 벤치마크 실행이 차단되었습니다.');
      return;
    }
    const targetNode = gpuNodes.find((n) => n.id === selectedGpuNodeId) || gpuNodes[0];
    if (!targetNode) return;
    setIsGpuRunning(true);
    setGpuResult(null);

    setTimeout(() => {
      const res = secManager.runSyntheticGpuBenchmark(targetNode.id, targetNode.gpuName || 'GPU');
      setGpuResult(res);
      setIsGpuRunning(false);
      refreshState();
    }, 600);
  };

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
    const expectedStatus = isCurrentlyActive ? 200 : 202;
    const currentVersion = backendKillSwitch.version;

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

      const nextActive = result.control.killSwitchActive;
      const nextVersion = result.control.version;

      setBackendKillSwitch({
        status: nextActive ? 'active' : 'inactive',
        version: nextVersion,
      });

      if (nextActive !== status.emergencyKillSwitchActive) {
        secManager.toggleEmergencyKillSwitch(
          actor,
          `Backend ${result.operation} via ${killSwitchApprovalId}`
        );
      }

      setKillSwitchIdempotencyKey(generateIdempotencyKey('killswitch'));
      handleCloseKillSwitchModal();
      refreshState();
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
      {(status.emergencyKillSwitchActive || backendKillSwitch.status === 'active') && (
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
              🚨 [모의 시뮬레이션] EMERGENCY KILL SWITCH ACTIVE — LOCAL SECURITY ENGINE ISOLATION
            </div>
            <div style={{ color: 'var(--color-text-secondary)', fontSize: '13px', marginTop: '4px' }}>
              로컬 보안 통제 엔진이 모의 격리 상태입니다. (백엔드 제어 평면 비상 정지 API(GET/POST /v1/operations/kill-switch)가 존재하며, 비상 정지 게이트와 실배선 연동되었습니다)
            </div>
          </div>
          <Button variant="danger" size="sm" onClick={handleOpenKillSwitchModal}>
            Deactivate Kill Switch
          </Button>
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
          ⚠️ <strong>인증된 관리자 세션 부재</strong>: 관리자 세션 식별자(actor)가 확인되지 않았습니다. 노드 격리(Drain) 및 비상 정지(Kill Switch)와 같은 제어 평면 변경 작업이 차단됩니다.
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

      {/* Top Security KPI Tiles */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))',
          gap: '16px',
        }}
      >
        <div style={{ backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', borderRadius: '8px', padding: '16px 20px' }}>
          <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', fontWeight: 600 }}>Docker Socket 노출 여부</div>
          <div style={{ fontSize: '20px', fontWeight: 700, color: 'var(--color-status-online)', marginTop: '4px' }}>
            {status.dockerSocketAttemptsBlocked} 건 차단 (모의 격리; 물리 컨테이너 UNMEASURED)
          </div>
          <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', marginTop: '4px' }}>AC-08 미노출 보증 (모의 통과)</div>
        </div>

        <div style={{ backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', borderRadius: '8px', padding: '16px 20px' }}>
          <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', fontWeight: 600 }}>승인 우회 시도 차단 수</div>
          <div style={{ fontSize: '20px', fontWeight: 700, color: 'var(--color-status-online)', marginTop: '4px' }}>
            {status.approvalBypassesBlocked} 건 차단 (모의 차단; 물리 승인은 UNMEASURED)
          </div>
          <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', marginTop: '4px' }}>L2/L3 위험 작업 Two-Person 강제</div>
        </div>

        <div style={{ backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', borderRadius: '8px', padding: '16px 20px' }}>
          <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', fontWeight: 600 }}>합성 GPU 실행 검증</div>
          <div style={{ fontSize: '20px', fontWeight: 700, color: 'var(--color-brand-hover)', marginTop: '4px' }}>
            {gpuResult
              ? (gpuResult.exitCode === 0 ? '성공 (Exit 0; 모의)' : `실패 (Exit ${gpuResult.exitCode})`)
              : (gpuNodes.length > 0 ? '대기 중 (모의 검증 준비; 물리 GPU UNMEASURED)' : 'UNMEASURED (GPU 노드 없음)')}
          </div>
          <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', marginTop: '4px' }}>RTX 4090 / A4000 합성 벤치마크 (물리 GPU 미측정)</div>
        </div>

        <div style={{ backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', borderRadius: '8px', padding: '16px 20px' }}>
          <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', fontWeight: 600 }}>WAL 백업 RPO 현황</div>
          <div style={{ fontSize: '20px', fontWeight: 700, color: 'var(--color-status-online)', marginTop: '4px' }}>
            {status.rpoMinutes} 분 전 (모의; 물리 S3 오프사이트 UNMEASURED)
          </div>
          <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)', marginTop: '4px' }}>RTO 12분 (모의; 물리 PITR UNMEASURED)</div>
        </div>
      </div>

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
            variant={activeSubTab === 'audit' ? 'primary' : 'secondary'}
            onClick={() => setActiveSubTab('audit')}
          >
            감사 로그 원장 (Audit Trail)
          </Button>
          <Button
            size="sm"
            variant={activeSubTab === 'isolation' ? 'primary' : 'secondary'}
            onClick={() => setActiveSubTab('isolation')}
          >
            소켓·승인 격리 검증 (AC-08)
          </Button>
          <Button
            size="sm"
            variant={activeSubTab === 'gpu' ? 'primary' : 'secondary'}
            onClick={() => setActiveSubTab('gpu')}
          >
            합성 GPU 성능 검증
          </Button>
          <Button
            size="sm"
            variant={activeSubTab === 'backup' ? 'primary' : 'secondary'}
            onClick={() => setActiveSubTab('backup')}
          >
            재해 복구 및 WAL 백업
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
                value={killSwitchReasonCode}
                onChange={(e) => {
                  setKillSwitchReasonCode(e.target.value as any);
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
                <option value="operator_request">operator_request</option>
                <option value="incident">incident</option>
                <option value="maintenance">maintenance</option>
              </select>
            </label>
            <label style={{ fontSize: '11px', color: 'var(--color-text-secondary)', display: 'flex', alignItems: 'center', gap: '4px' }}>
              기존 승인ID:
              <input
                data-testid="input-kill-switch-approval-id"
                type="text"
                value={killSwitchApprovalId}
                onChange={(event) => {
                  setKillSwitchApprovalId(event.target.value);
                  setKillSwitchError(null);
                  setKillSwitchIdempotencyKey(generateIdempotencyKey('killswitch'));
                }}
                placeholder="서버 발급 UUID"
                style={{
                  width: '180px', padding: '3px 6px', backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-border-subtle)', borderRadius: '4px',
                  color: 'var(--color-text-primary)', fontSize: '11px', fontFamily: 'monospace',
                }}
              />
            </label>
            <Button
              size="sm"
              variant={status.emergencyKillSwitchActive || backendKillSwitch.status === 'active' ? 'secondary' : 'danger'}
              onClick={handleOpenKillSwitchModal}
              disabled={!actor}
              aria-disabled={!actor}
              title={!actor ? '관리자 세션 식별자(actor)가 필요합니다.' : undefined}
              data-testid="emergency-kill-switch-toggle-btn"
            >
              {status.emergencyKillSwitchActive || backendKillSwitch.status === 'active' ? 'Kill Switch 해제' : '🚨 긴급 Kill Switch 발동'}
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
                : `⚠️ ${backendKillSwitch.message}`
            } (GET /v1/operations/kill-switch)
          </div>
          {(backendKillSwitch.status === 'active' || backendKillSwitch.status === 'inactive') && (
            <ContainmentApprovalControl
              key={`${backendKillSwitch.status}:${backendKillSwitch.version}:${killSwitchReasonCode}`}
              operation={backendKillSwitch.status === 'active' ? 'clear' : 'kill'}
              nodeId={null}
              expectedVersion={backendKillSwitch.version}
              reasonCode={killSwitchReasonCode}
              onApproval={(value) => {
                if (value?.status === 'approved') setKillSwitchApprovalId(value.approvalId);
                setKillSwitchError(null);
              }}
            />
          )}
        </div>
      </div>

      {/* Sub-Tab 1: Immutable Audit Trail */}
      {activeSubTab === 'audit' && (
        <div
          data-testid="admin-audit-subtab-container"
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
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div>
              <h3 style={{ margin: 0, fontSize: '16px', color: 'var(--color-text-primary)' }}>
                불변 감사 로그 원장 (로컬 합성 원장; 백엔드 감사 아님)
              </h3>
              <p style={{ margin: '4px 0 0 0', fontSize: '12px', color: 'var(--color-text-secondary)' }}>
                W3C Trace ID 기반 단방향 해시 체이닝 (Append-Only Cryptographic Ledger; 로컬 시뮬레이션)
              </p>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
              {ledgerVerification && (
                <span style={{ fontSize: '12px', color: ledgerVerification.isValid ? 'var(--color-status-online)' : 'var(--color-status-offline)', fontWeight: 600 }}>
                  {ledgerVerification.isValid ? `✔ ${ledgerVerification.checked}개 레코드 무결성 검증 완료` : '❌ 원장 변조 감지됨'}
                </span>
              )}
              <Button size="sm" variant="secondary" onClick={handleVerifyLedger}>
                원장 암호화 무결성 검사
              </Button>
            </div>
          </div>

          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '13px', color: 'var(--color-text-secondary)' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--color-border-subtle)', textAlign: 'left', color: 'var(--color-text-secondary)' }}>
                <th style={{ padding: '10px 8px' }}>Timestamp</th>
                <th style={{ padding: '10px 8px' }}>Actor</th>
                <th style={{ padding: '10px 8px' }}>Action</th>
                <th style={{ padding: '10px 8px' }}>Target</th>
                <th style={{ padding: '10px 8px' }}>Outcome</th>
                <th style={{ padding: '10px 8px' }}>Details</th>
                <th style={{ padding: '10px 8px' }}>Integrity Hash</th>
              </tr>
            </thead>
            <tbody>
              {auditLogs.map((log) => (
                <tr key={log.id} style={{ borderBottom: '1px solid var(--color-border-subtle)' }}>
                  <td style={{ padding: '10px 8px', color: 'var(--color-text-secondary)', whiteSpace: 'nowrap' }}>
                    {new Date(log.timestamp).toLocaleTimeString()}
                  </td>
                  <td style={{ padding: '10px 8px', fontFamily: 'var(--font-mono, monospace)', color: 'var(--color-brand-hover)' }}>
                    {log.actor}
                  </td>
                  <td style={{ padding: '10px 8px', fontWeight: 600 }}>{log.action}</td>
                  <td style={{ padding: '10px 8px' }}><code>{log.target}</code></td>
                  <td style={{ padding: '10px 8px' }}>
                    <span
                      style={{
                        padding: '2px 6px',
                        borderRadius: '4px',
                        fontSize: '11px',
                        fontWeight: 700,
                        backgroundColor: 'var(--color-bg-subtle)',
                        border: `1px solid ${log.outcome === 'allowed' ? 'var(--color-status-online)' : 'var(--color-status-offline)'}`,
                        color: log.outcome === 'allowed' ? 'var(--color-status-online)' : 'var(--color-status-offline)',
                      }}
                    >
                      {log.outcome.toUpperCase()}
                    </span>
                  </td>
                  <td style={{ padding: '10px 8px', color: 'var(--color-text-secondary)' }}>{log.details}</td>
                  <td style={{ padding: '10px 8px', fontFamily: 'var(--font-mono, monospace)', color: 'var(--color-text-secondary)', fontSize: '11px' }}>
                    {log.integrityHash.slice(0, 12)}...
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Sub-Tab 2: Socket & Approval Isolation */}
      {activeSubTab === 'isolation' && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '20px' }}>
          {/* Docker Socket Inspector */}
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
              <h4 style={{ margin: 0, fontSize: '15px', color: 'var(--color-text-primary)' }}>
                Docker Socket 미노출 검증 (AC-08)
              </h4>
              <p style={{ margin: '4px 0 0 0', fontSize: '12px', color: 'var(--color-text-secondary)' }}>
                컨테이너 호스트 제어권 탈취를 유발하는 `/var/run/docker.sock` 마운트 시도 원천 차단 검증
              </p>
            </div>

            <form onSubmit={handleTestMount} style={{ display: 'flex', gap: '8px' }}>
              <input
                type="text"
                value={mountTestPath}
                onChange={(e) => setMountTestPath(e.target.value)}
                style={{
                  flex: 1,
                  padding: '8px 12px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-border-subtle)',
                  borderRadius: '6px',
                  color: 'var(--color-text-primary)',
                  fontSize: '13px',
                  fontFamily: 'var(--font-mono, monospace)',
                }}
              />
              <Button size="sm" variant="secondary" type="submit">
                마운트 요청 시험
              </Button>
            </form>

            {mountTestResult && (
              <div
                data-testid="mount-test-result"
                style={{
                  padding: '10px 14px',
                  borderRadius: '6px',
                  fontSize: '12px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: `1px solid ${mountTestResult.includes('DENIED') ? 'var(--color-status-offline)' : 'var(--color-status-online)'}`,
                  color: mountTestResult.includes('DENIED') ? 'var(--color-status-offline)' : 'var(--color-status-online)',
                }}
              >
                {mountTestResult}
              </div>
            )}
          </div>

          {/* Approval Bypass Filter */}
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
              <h4 style={{ margin: 0, fontSize: '15px', color: 'var(--color-text-primary)' }}>
                승인 우회 방지 검증 (AC-08)
              </h4>
              <p style={{ margin: '4px 0 0 0', fontSize: '12px', color: 'var(--color-text-secondary)' }}>
                L2/L3 등급 고위험 명령이 거버넌스 승인 ID 없이 단독 실행되는 시도를 100% 차단
              </p>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
              <label style={{ fontSize: '13px', color: 'var(--color-text-secondary)' }}>시험할 위험 등급:</label>
              <select
                value={bypassRiskLevel}
                onChange={(e) => setBypassRiskLevel(e.target.value as any)}
                style={{
                  padding: '8px 12px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-border-subtle)',
                  borderRadius: '6px',
                  color: 'var(--color-text-primary)',
                  fontSize: '13px',
                }}
              >
                <option value="L1">L1 (저위험, 자가 승인 가능)</option>
                <option value="L2">L2 (중위험, 승인 ID 필수)</option>
                <option value="L3">L3 (고위험, 2인 승인 필수)</option>
              </select>
              <Button size="sm" variant="secondary" onClick={handleTestBypass} data-testid="test-bypass-btn">
                우회 실행 시험
              </Button>
            </div>

            {bypassTestResult && (
              <div
                data-testid="bypass-test-result"
                style={{
                  padding: '10px 14px',
                  borderRadius: '6px',
                  fontSize: '12px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: `1px solid ${bypassTestResult.includes('BLOCKED') ? 'var(--color-status-offline)' : 'var(--color-status-online)'}`,
                  color: bypassTestResult.includes('BLOCKED') ? 'var(--color-status-offline)' : 'var(--color-status-online)',
                }}
              >
                {bypassTestResult}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Sub-Tab 3: Synthetic GPU Capability */}
      {activeSubTab === 'gpu' && (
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
              합성 GPU 작업 실행 성능 검증 (AC-08)
            </h3>
            <p style={{ margin: '4px 0 0 0', fontSize: '12px', color: 'var(--color-text-secondary)' }}>
              FP16 GEMM 텐서 연산 벤치마크 및 VRAM 할당 격리 검증
            </p>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '16px' }}>
            <label style={{ fontSize: '13px', color: 'var(--color-text-secondary)' }}>대상 GPU 노드:</label>
            <select
              data-testid="gpu-node-select"
              value={selectedGpuNodeId}
              onChange={(e) => setSelectedGpuNodeId(e.target.value)}
              disabled={gpuNodes.length === 0}
              style={{
                padding: '8px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-border-subtle)',
                borderRadius: '6px',
                color: 'var(--color-text-primary)',
                fontSize: '13px',
              }}
            >
              {gpuNodes.length === 0 ? (
                <option value="">(클러스터 내 가용 GPU 노드 없음)</option>
              ) : (
                gpuNodes.map((n) => (
                  <option key={n.id} value={n.id}>
                    {n.hostname} — {n.gpuName} ({Math.round((n.gpuVramTotalBytes || 0) / 1024 ** 3)}GB VRAM)
                  </option>
                ))
              )}
            </select>

            <Button
              size="sm"
              variant="primary"
              data-testid="run-gpu-benchmark-btn"
              onClick={handleRunGpuBenchmark}
              disabled={isGpuRunning || gpuNodes.length === 0}
            >
              {isGpuRunning ? '합성 GPU 벤치마크 실행 중...' : '합성 GPU 벤치마크 실행'}
            </Button>
          </div>

          {gpuRunError && (
            <div
              role="alert"
              data-testid="gpu-benchmark-error"
              style={{
                padding: '10px 14px',
                borderRadius: '6px',
                fontSize: '12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-offline)',
                color: 'var(--color-status-offline)',
              }}
            >
              {gpuRunError}
            </div>
          )}

          {gpuNodes.length === 0 && (
            <div
              data-testid="no-gpu-nodes-notice"
              style={{
                padding: '8px 12px',
                borderRadius: '6px',
                fontSize: '12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-offline)',
                color: 'var(--color-status-offline)',
              }}
            >
              ⚠️ 클러스터 내에 가용한 GPU 노드가 없습니다. (위조 노드 합성 차단)
            </div>
          )}

          {gpuResult && (
            <div
              style={{
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-online)',
                borderRadius: '6px',
                padding: '16px',
                display: 'flex',
                flexDirection: 'column',
                gap: '10px',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span style={{ color: 'var(--color-status-online)', fontWeight: 600, fontSize: '14px' }}>
                  ✔ 합성 GPU 벤치마크 정상 완료 (Exit Code: {gpuResult.exitCode})
                </span>
                <span style={{ fontSize: '12px', color: 'var(--color-text-secondary)' }}>Evidence: <code>{gpuResult.evidenceId}</code></span>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '12px', fontSize: '13px' }}>
                <div>
                  <span style={{ color: 'var(--color-text-secondary)' }}>Target GPU:</span>
                  <div style={{ fontWeight: 600, color: 'var(--color-text-primary)' }}>{gpuResult.gpuName}</div>
                </div>
                <div>
                  <span style={{ color: 'var(--color-text-secondary)' }}>Allocated VRAM:</span>
                  <div style={{ fontWeight: 600, color: 'var(--color-text-primary)' }}>{Math.round(gpuResult.vramAllocatedBytes / 1024 ** 3)} GB</div>
                </div>
                <div>
                  <span style={{ color: 'var(--color-text-secondary)' }}>Compute Throughput:</span>
                  <div style={{ fontWeight: 600, color: 'var(--color-brand-hover)' }}>{gpuResult.computeThroughputTflops} TFLOPS</div>
                </div>
                <div>
                  <span style={{ color: 'var(--color-text-secondary)' }}>Completed:</span>
                  <div style={{ color: 'var(--color-text-secondary)' }}>{new Date(gpuResult.completedAt).toLocaleTimeString()}</div>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Sub-Tab 4: Backup & Disaster Recovery */}
      {activeSubTab === 'backup' && (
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
              재해 복구 및 WAL 백업 원장 (AC-08)
            </h3>
            <p style={{ margin: '4px 0 0 0', fontSize: '12px', color: 'var(--color-text-secondary)' }}>
              PostgreSQL WAL 기반 PITR 복원 및 Fencing Epoch 단조 전진 연계
            </p>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '16px' }}>
            <div style={{ backgroundColor: 'var(--color-bg-subtle)', padding: '14px', borderRadius: '6px', border: '1px solid var(--color-border-subtle)' }}>
              <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)' }}>Latest Snapshot WAL</div>
              <div style={{ fontSize: '18px', fontWeight: 600, color: 'var(--color-text-primary)', marginTop: '4px' }}>
                000000010000000A0000002F
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-status-online)', marginTop: '2px' }}>4분 전 기록 (모의 시뮬레이션; 물리 WAL UNMEASURED)</div>
            </div>

            <div style={{ backgroundColor: 'var(--color-bg-subtle)', padding: '14px', borderRadius: '6px', border: '1px solid var(--color-border-subtle)' }}>
              <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)' }}>RPO 달성도 (Target ≤ 15m)</div>
              <div style={{ fontSize: '18px', fontWeight: 600, color: 'var(--color-status-online)', marginTop: '4px' }}>
                4.2 분 (모의 PASS; 물리 S3 RPO UNMEASURED)
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-text-secondary)', marginTop: '2px' }}>S3 복제 (모의 시뮬레이션; 물리 오프사이트 UNMEASURED)</div>
            </div>

            <div style={{ backgroundColor: 'var(--color-bg-subtle)', padding: '14px', borderRadius: '6px', border: '1px solid var(--color-border-subtle)' }}>
              <div style={{ fontSize: '12px', color: 'var(--color-text-secondary)' }}>RTO 모의 추정치 (Target ≤ 60m; 물리 RTO UNMEASURED)</div>
              <div style={{ fontSize: '18px', fontWeight: 600, color: 'var(--color-brand-hover)', marginTop: '4px' }}>
                12.5 분 (모의 PASS; 물리 PITR 복원 UNMEASURED)
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-text-secondary)', marginTop: '2px' }}>Epoch 전진 포함 (물리 재해 복구 UNMEASURED)</div>
            </div>
          </div>
        </div>
      )}

      {/* Sub-Tab 5: Node Drain & Schedulable Control (ADR-054) */}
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
              점검 또는 장애 노드를 스케줄링에서 즉시 제외(Drain)하고 실행 중인 워크로드를 안전하게 격리합니다.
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
                <span>기존 승인 식별자 (Approval ID):</span>
                <input
                  type="text"
                  data-testid="drain-approval-id-input"
                  value={legacyDrainApprovalId}
                  onChange={(event) => setLegacyDrainApprovalId(event.target.value)}
                  placeholder="서버에서 발급된 UUID"
                  style={{
                    marginLeft: '8px', flex: 1, padding: '6px 10px', backgroundColor: 'var(--color-bg-surface)',
                    border: '1px solid var(--color-border-subtle)', borderRadius: '4px',
                    color: 'var(--color-text-primary)', fontSize: '12px', fontFamily: 'var(--font-mono, monospace)',
                  }}
                />
              </label>
              <span style={{ fontSize: '12px', color: 'var(--color-text-secondary)' }}>
                각 노드 아래에서 operation·node·version·사유에 고정된 두 사람 승인을 만듭니다.
              </span>
            </div>
            <p role="status" data-testid="drain-approval-required-notice" style={{ fontSize: '12px', color: 'var(--color-text-secondary)' }}>
              유효한 Containment 승인 UUID(UUIDv4) 입력이 필수입니다. 기존 UUID를 입력하거나 각 노드의 두 사람 승인 panel을 사용합니다.
            </p>
            <Button size="sm" variant="secondary" onClick={() => setShowContainmentPanels((value) => !value)} data-testid="toggle-containment-panels">
              {showContainmentPanels ? '두 사람 승인 panel 닫기' : '두 사람 승인 panel 열기'}
            </Button>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            {nodes.map((n) => {
              const serverStatus = nodeControlStatuses[n.id]?.nodeStatus;
              const isDrained = serverStatus
                ? (serverStatus === 'draining' || serverStatus === 'quarantined')
                : (n.status === 'draining' || secManager.isNodeDrained(n.id));
              const targetAction: 'drain' | 'resume' = isDrained ? 'resume' : 'drain';
              const approval = drainApprovals[n.id];
              const approved = (approval?.status === 'approved' && approval.operation === targetAction &&
                approval.nodeId === n.id && approval.reasonCode === drainReasonCode) || isValidUuid(legacyDrainApprovalId);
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
                        style={{
                          fontSize: '11px',
                          padding: '2px 8px',
                          borderRadius: '12px',
                          backgroundColor: 'var(--color-bg-surface)',
                          border: `1px solid ${isDrained ? 'var(--color-status-offline)' : 'var(--color-status-online)'}`,
                          color: isDrained ? 'var(--color-status-offline)' : 'var(--color-status-online)',
                          fontWeight: 600,
                        }}
                      >
                        {isDrained ? '🚨 DRAINED (스케줄링 제외)' : '✔ SCHEDULABLE (가용)'}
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
                    </div>
                  </div>

                  <div>
                    {showContainmentPanels && (
                      <>
                        <ContainmentApprovalControl
                          key={`${targetAction}:${drainReasonCode}:${nodeControlStatuses[n.id]?.version ?? 'loading'}`}
                          operation={targetAction}
                          nodeId={n.id}
                          expectedVersion={nodeControlStatuses[n.id]?.version}
                          reasonCode={drainReasonCode}
                          onApproval={(value) => setDrainApprovals((previous) => ({ ...previous, [n.id]: value }))}
                        />
                        <ContainmentApprovalControl
                          operation="quarantine"
                          nodeId={n.id}
                          expectedVersion={nodeControlStatuses[n.id]?.version}
                          reasonCode={drainReasonCode}
                          autoExecute
                          onExecuted={(result) => {
                            if (actor && result.control.nodeId && result.control.nodeStatus) {
                              setNodeControlStatuses((previous) => ({
                                ...previous,
                                [n.id]: { nodeStatus: result.control.nodeStatus!, version: result.control.version },
                              }));
                              secManager.drainNode(n.id, actor, `quarantine approval: ${result.approvalId}`);
                              refreshState();
                              onRefreshNodes?.();
                            }
                          }}
                        />
                      </>
                    )}
                    <Button
                      size="sm"
                      variant={isDrained ? 'primary' : 'danger'}
                      onClick={() => handleToggleDrain(n.id, isDrained)}
                      disabled={!actor || !approved}
                      title={!approved ? '이 노드·작업·사유에 대한 두 사람 승인이 필요합니다.' : undefined}
                      data-testid={`drain-node-btn-${n.id}`}
                    >
                      {isDrained ? '✔ Drain 해제 (Schedulable)' : '🚨 Node Drain'}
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
              {status.emergencyKillSwitchActive || backendKillSwitch.status === 'active'
                ? 'Kill Switch 비활성화(해제) 확인'
                : '🚨 [모의 시뮬레이션] 긴급 Kill Switch 발동 확인'}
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
              data-testid="kill-switch-mock-notice"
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
              ⚠️ <strong>[모의 시뮬레이션 고지 및 백엔드 실배선 안내]</strong>: 백엔드 제어 평면에 비상 정지 API(GET/POST /v1/operations/kill-switch)가 존재합니다. 본 비상 정지 버튼은 백엔드 제어 평면의 비상 정지 엔드포인트(POST /v1/operations/kill-switch 및 /clear)와 실배선 연결되어 멱등키와 승인 UUID를 전달하며, 로컬 보안 통제 엔진과 제어 평면 실행 장벽을 동기화합니다. 백엔드 계약 불변식에 따라 노드 격리(Drain/Resume) 제어는 비상 정지 상태에서도 안전한 장애 격리를 위해 계속 허용됩니다.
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
                <span style={{ fontFamily: 'monospace', color: 'var(--color-brand-hover)' }}>{killSwitchReasonCode}</span>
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
              {status.emergencyKillSwitchActive || backendKillSwitch.status === 'active'
                ? 'Kill Switch를 해제(재개)하면 백엔드 제어 평면 및 클러스터 보안 엔진의 작업 디스패치가 정상 재개됩니다.'
                : 'Kill Switch를 발동하면 백엔드 제어 평면 및 프론트엔드 보안 통제 계층에서 모든 신규 작업 생성이 즉각 차단됩니다.'}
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
                variant={status.emergencyKillSwitchActive || backendKillSwitch.status === 'active' ? 'primary' : 'danger'}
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
                  : status.emergencyKillSwitchActive || backendKillSwitch.status === 'active'
                  ? '해제 실행'
                  : '긴급 발동 확정'}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
