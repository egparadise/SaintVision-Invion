import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { NodeItem } from '@/contracts/types';
import { ApiError, apiClient } from '@/shared/api/client';
import { nodeReportText } from '@/shared/api/nodeObservation';
import { Button } from '@/shared/ui/Button';
import {
  approvalStaleReason, challengeContainment, controlPath, decideContainment, executeContainment,
  fetchContainmentApproval, fetchPendingApprovals, fetchQuarantineSource, isGlobalOperation, isSameApprovalContent, isUncertainFailure,
  isValidContainmentResult, isValidContainmentView, isValidUuid, newIdempotencyKey, proposeContainment, serverReason, STOPPED_INTERVALS,
  type ContainmentApproval, type ContainmentOperation, type ContainmentProposal, type ContainmentReason,
  type ControlResult, type ControlView, type PendingApprovals, type QuarantineSource, type StoppedInterval,
} from '@/shared/api/containment';
import { OPERATION_LABEL, STOP_LABEL } from './ContainmentProgress';

export const APPROVAL_POLL_MS = 5000;
const CHALLENGE_MS = 60_000;

const REASON_LABEL: Record<ContainmentReason, string> = {
  maintenance: '점검', incident: '장애·사고', operator_request: '운영자 요청',
};
const STATUS_LABEL: Record<ContainmentApproval['status'], string> = {
  pending: '승인 대기', approved: '승인 완료 (아직 실행 전)', rejected: '거절됨', consumed: '사용됨',
};
const IMPACT: Record<ContainmentOperation, string> = {
  kill: '모든 기기에서 새 작업 시작을 막고, 끝나지 않은 작업에 취소를 요청합니다. 해제하려면 승인을 새로 받아야 합니다.',
  clear: '새 작업 시작을 다시 허용합니다. 남은 작업이 모두 정리된 뒤에만 됩니다.',
  drain: '이 기기에 새 작업을 배정하지 않고, 아직 시작하지 않은 작업을 취소합니다. 다시 쓰려면 재개 승인이 필요합니다.',
  resume: '이 기기에 새 작업을 다시 배정합니다. 남은 작업이 없고, 기기가 방금 인증된 상태 보고를 보낸 경우에만 됩니다.',
  quarantine: '이 기기를 믿을 수 없는 상태로 표시하고 새 작업과 서버의 기기 사용을 막습니다. 실행 중인 작업을 강제로 멈추지는 않습니다.',
};

export interface ContainmentPreset { operation: ContainmentOperation; nodeId: string | null; serial: number }

interface Props {
  nodes: NodeItem[];
  nodesCurrent: boolean;
  actor: string | null;
  preset: ContainmentPreset | null;
  onApproval: (approval: ContainmentApproval) => void;
  onResult: (result: ControlResult) => void;
}

interface Loaded { approval: ContainmentApproval; control: ControlView | null; gateVersion: number | null }

async function readControl(nodeId: string | null): Promise<ControlView> {
  const view = await apiClient<unknown>(controlPath(nodeId), { expectedStatus: 200 });
  if (!isValidContainmentView(view) || view.nodeId !== nodeId) throw new Error('대상 상태 응답 형식이 계약과 다릅니다.');
  return view;
}

/** The same short form the portal shows each person as their own name. */
const personName = (id: string, actor: string | null) =>
  id === actor ? '나' : `사용자 (${id.replace(/^oidc:/, '').slice(0, 8)}…)`;

const field: React.CSSProperties = {
  padding: '6px 10px', borderRadius: '4px', fontSize: '13px',
  backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-text-primary)',
  border: '1px solid var(--color-border-subtle)',
};
const labelStyle: React.CSSProperties = {
  display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '12px', color: 'var(--color-text-secondary)',
};
const card: React.CSSProperties = {
  padding: '20px', borderRadius: '8px', display: 'flex', flexDirection: 'column', gap: '12px',
  backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)',
};
const note: React.CSSProperties = { margin: 0, fontSize: '13px', color: 'var(--color-text-secondary)' };
const alertStyle: React.CSSProperties = { margin: 0, fontSize: '13px', color: 'var(--color-status-offline)' };
const row: React.CSSProperties = { display: 'flex', gap: '12px', flexWrap: 'wrap', alignItems: 'flex-end' };

export const ContainmentApprovalPanel: React.FC<Props> = ({ nodes, nodesCurrent, actor, preset, onApproval, onResult }) => {
  const [operation, setOperation] = useState<ContainmentOperation>('kill');
  const [nodeId, setNodeId] = useState('');
  const [reasonCode, setReasonCode] = useState<ContainmentReason>('maintenance');
  const [stoppedInterval, setStoppedInterval] = useState<StoppedInterval | ''>('');
  const [source, setSource] = useState<QuarantineSource | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [sourceRead, setSourceRead] = useState(0);
  const [waiting, setWaiting] = useState<PendingApprovals | null>(null);
  const [waitingError, setWaitingError] = useState<string | null>(null);
  const [waitingRead, setWaitingRead] = useState(0);
  const [lookupId, setLookupId] = useState('');
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [nonce, setNonce] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [ownRequests, setOwnRequests] = useState<ReadonlySet<string>>(new Set());
  const [ownDecisions, setOwnDecisions] = useState<ReadonlyMap<string, 'approve' | 'reject'>>(new Map());
  const [unconfirmedUse, setUnconfirmedUse] = useState<string | null>(null);
  const proposalKey = useRef<{ fingerprint: string; key: string } | null>(null);
  const pendingVote = useRef<{ approvalId: string; decision: 'approve' | 'reject'; nonce: string; key: string } | null>(null);
  const shown = useRef<ContainmentApproval | null>(null);
  const busyRef = useRef(false);
  const mounted = useRef(true);
  const callbacks = useRef({ onApproval, onResult });
  callbacks.current = { onApproval, onResult };

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!preset) return;
    setOperation(preset.operation);
    setNodeId(preset.nodeId ?? '');
    setError(null);
  }, [preset]);

  // What was seen on one device says nothing about another, so a person chooses again each time.
  useEffect(() => { setStoppedInterval(''); }, [operation, nodeId]);

  // The server compares these values again when it records the request, so nobody copies them by hand.
  useEffect(() => {
    setSource(null);
    setSourceError(null);
    if (!actor || operation !== 'quarantine' || !nodeId) return;
    let active = true;
    fetchQuarantineSource(nodeId).then(
      (value) => { if (active) setSource(value); },
      (cause) => { if (active) setSourceError(serverReason(cause)); },
    );
    return () => { active = false; };
  }, [actor, operation, nodeId, sourceRead]);

  useEffect(() => {
    if (!actor) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      try {
        const value = await fetchPendingApprovals();
        if (!active) return;
        setWaiting(value);
        setWaitingError(null);
      } catch (cause) {
        if (!active) return;
        setWaiting(null);
        if (cause instanceof ApiError && cause.problem.status === 403) {
          setWaitingError('대기 중인 요청 목록은 운영 승인 권한이 있는 사람만 볼 수 있습니다.');
          return;
        }
        setWaitingError(serverReason(cause));
      }
      timer = setTimeout(load, APPROVAL_POLL_MS);
    };
    void load();
    return () => { active = false; clearTimeout(timer); };
  }, [actor, waitingRead]);

  const targetNode = nodes.find((node) => node.id === nodeId);
  const nodeName = (id: string | null) => id === null
    ? '전체 기기'
    : nodes.find((node) => node.id === id)?.hostname ?? id;

  const show = useCallback((next: Loaded | null) => {
    if (!mounted.current) return;
    shown.current = next?.approval ?? null;
    setLoaded(next);
    setNow(Date.now());
    if (next) callbacks.current.onApproval(next.approval);
  }, []);

  /** Reads the approval and its target together, and refuses content that differs from the screen. */
  const read = useCallback(async (approvalId: string): Promise<{ next: Loaded; controlError: string | null }> => {
    const approval = await fetchContainmentApproval(approvalId);
    if (shown.current?.approvalId === approval.approvalId && !isSameApprovalContent(shown.current, approval)) {
      throw new Error('승인 내용이 화면에 보이던 것과 달라졌습니다. 이 승인은 쓸 수 없습니다.');
    }
    try {
      const control = await readControl(approval.nodeId);
      const gate = approval.nodeId === null ? control : await readControl(null);
      return { next: { approval, control, gateVersion: gate.version }, controlError: null };
    } catch (cause) {
      return { next: { approval, control: null, gateVersion: null }, controlError: serverReason(cause) };
    }
  }, []);

  const run = async (work: () => Promise<void>) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (cause) {
      if (mounted.current) setError(serverReason(cause));
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  const approval = loaded?.approval ?? null;
  const approvalId = approval?.approvalId ?? null;
  const live = approval !== null && (approval.status === 'pending' || approval.status === 'approved') &&
    Date.parse(approval.expiresAt) > now;

  useEffect(() => {
    if (!live || !approvalId) return;
    let active = true;
    const clock = setInterval(() => setNow(Date.now()), 1000);
    const poll = setInterval(async () => {
      if (busyRef.current) return;
      try {
        const { next, controlError } = await read(approvalId);
        // A user action started meanwhile owns the screen; do not overwrite it with an older read.
        if (!active || busyRef.current || shown.current?.approvalId !== approvalId) return;
        show(next);
        if (controlError) setError(controlError);
      } catch (cause) {
        if (!active || busyRef.current || shown.current?.approvalId !== approvalId) return;
        setLoaded((current) => current && { ...current, control: null, gateVersion: null });
        setError(serverReason(cause));
      }
    }, APPROVAL_POLL_MS);
    return () => { active = false; clearInterval(clock); clearInterval(poll); };
  }, [live, approvalId, read, show]);

  useEffect(() => {
    setNonce(null);
  }, [approvalId]);

  useEffect(() => {
    if (!nonce) return;
    const timer = setTimeout(() => setNonce(null), CHALLENGE_MS);
    return () => clearTimeout(timer);
  }, [nonce]);

  const reload = async (id: string) => {
    const { next, controlError } = await read(id);
    show(next);
    if (controlError && mounted.current) setError(controlError);
  };

  const targetReady = isGlobalOperation(operation) || nodes.some((node) => node.id === nodeId);

  const propose = () => run(async () => {
    const target = isGlobalOperation(operation) ? null : nodeId;
    if (operation === 'quarantine' && (!source || !stoppedInterval)) return;
    const current = await readControl(target);
    const input: ContainmentProposal = {
      operation, nodeId: target, expectedVersion: current.version, reasonCode,
      ...(operation === 'quarantine' && source && stoppedInterval ? { quarantine: { ...source, stoppedInterval } } : {}),
    };
    const fingerprint = JSON.stringify(input);
    if (proposalKey.current?.fingerprint !== fingerprint) {
      proposalKey.current = { fingerprint, key: newIdempotencyKey('containment_request') };
    }
    const created = await proposeContainment(input, proposalKey.current.key).catch((cause) => {
      // A refusal may mean that the Node's connection record moved on; show what it is now.
      if (operation === 'quarantine' && mounted.current) setSourceRead((count) => count + 1);
      throw cause;
    });
    proposalKey.current = null;
    if (!mounted.current) return;
    setStoppedInterval('');
    setOwnRequests((current) => new Set(current).add(created.approvalId));
    show({ approval: { ...created, requestedBy: actor ?? undefined }, control: current, gateVersion: created.gateVersion });
    setWaitingRead((count) => count + 1);
  });

  const open = (id: string) => run(async () => {
    show(null);
    await reload(id);
  });

  const challenge = () => run(async () => {
    if (!approval) return;
    pendingVote.current = null;
    const value = await challengeContainment(approval);
    if (mounted.current && shown.current?.approvalId === approval.approvalId) setNonce(value);
  });

  const decide = (decision: 'approve' | 'reject') => run(async () => {
    if (!approval || !nonce) return;
    const previous = pendingVote.current;
    // A lost answer is retried with the same vote so the server replays it.
    const vote = previous?.approvalId === approval.approvalId && previous.nonce === nonce && previous.decision === decision
      ? previous
      : { approvalId: approval.approvalId, decision, nonce, key: newIdempotencyKey('containment_vote') };
    pendingVote.current = vote;
    try {
      const next = await decideContainment(approval, decision, nonce, vote.key);
      pendingVote.current = null;
      if (!mounted.current) return;
      setNonce(null);
      setOwnDecisions((current) => new Map(current).set(approval.approvalId, decision));
      show({ approval: { ...next, requestedBy: approval.requestedBy }, control: loaded?.control ?? null, gateVersion: loaded?.gateVersion ?? null });
      setWaitingRead((count) => count + 1);
    } catch (cause) {
      if (!isUncertainFailure(cause)) {
        pendingVote.current = null;
        if (mounted.current) setNonce(null);
      }
      throw cause;
    }
  });

  const execute = () => run(async () => {
    if (!approval) return;
    if (unconfirmedUse !== approval.approvalId) {
      const { next, controlError } = await read(approval.approvalId);
      show(next);
      if (controlError) throw new Error(controlError);
      const reason = next.approval.status !== 'approved'
        ? approvalStaleReason(next.approval, null, Date.now())
        : approvalStaleReason(next.approval, { control: next.control!.version, gate: next.gateVersion! }, Date.now());
      if (reason) throw new Error(reason);
    }
    try {
      const result = await executeContainment(approval);
      if (!isValidContainmentResult(result, approval.operation, approval.approvalId, approval.nodeId)) {
        throw new Error('실행 응답이 승인한 내용과 다르거나 계약 형식이 아닙니다.');
      }
      if (!mounted.current) return;
      setUnconfirmedUse(null);
      callbacks.current.onResult(result);
      // The server consumed the approval in the same transaction that produced this result.
      show({ approval: { ...approval, status: 'consumed' }, control: result.control, gateVersion: null });
    } catch (cause) {
      if (mounted.current) setUnconfirmedUse(isUncertainFailure(cause) ? approval.approvalId : null);
      throw cause;
    }
  });

  const versions = loaded?.control && loaded.gateVersion !== null
    ? { control: loaded.control.version, gate: loaded.gateVersion } : null;
  const stale = approval ? approvalStaleReason(approval, versions, now) : null;
  const mine = approvalId !== null && (ownRequests.has(approvalId) || approval?.requestedBy === actor);
  const myDecision = approvalId ? ownDecisions.get(approvalId) : undefined;
  const mustConfirmUse = approvalId !== null && unconfirmedUse === approvalId;
  const secondsLeft = approval ? Math.max(0, Math.floor((Date.parse(approval.expiresAt) - now) / 1000)) : 0;

  return (
    <section aria-label="운영 조작 승인" data-testid="containment-approval-panel" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div style={card} data-testid="containment-request-form">
        <h3 style={{ margin: 0, fontSize: '16px' }}>1. 승인 요청</h3>
        <p style={note}>요청한 사람을 뺀 두 명이 승인해야 실행할 수 있습니다. 승인은 5분 동안 한 번만 쓸 수 있습니다.</p>
        <div style={row}>
          <label style={labelStyle}>조작
            <select data-testid="containment-operation" value={operation} style={field}
              onChange={(event) => setOperation(event.target.value as ContainmentOperation)}>
              {(Object.keys(OPERATION_LABEL) as ContainmentOperation[]).map((value) =>
                <option key={value} value={value}>{OPERATION_LABEL[value]}</option>)}
            </select>
          </label>
          {!isGlobalOperation(operation) && (
            <label style={labelStyle}>대상 기기
              <select data-testid="containment-node" value={nodeId} style={field}
                onChange={(event) => setNodeId(event.target.value)}>
                <option value="">기기를 고르세요</option>
                {nodes.map((node) => <option key={node.id} value={node.id}>{node.hostname}</option>)}
              </select>
            </label>
          )}
          <label style={labelStyle}>사유
            <select data-testid="containment-reason" value={reasonCode} style={field}
              onChange={(event) => setReasonCode(event.target.value as ContainmentReason)}>
              {(Object.keys(REASON_LABEL) as ContainmentReason[]).map((value) =>
                <option key={value} value={value}>{REASON_LABEL[value]}</option>)}
            </select>
          </label>
        </div>
        {!isGlobalOperation(operation) && targetNode && (
          <p data-testid="containment-node-report" style={note}>기기 상태: {nodeReportText(targetNode, nodesCurrent)}</p>
        )}
        <p data-testid="containment-impact" style={note}>영향: {IMPACT[operation]}</p>
        {operation === 'quarantine' && (
          <div data-testid="quarantine-guide" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            <p style={note}>
              <strong>푸는 방법</strong>: 이 기기의 ‘재개’ 승인을 새로 받으세요. 남은 작업이 없고 기기가 인증된 새 상태 보고를 보내야 풀립니다.
              기기 인증서를 폐기했다면 재개로 풀 수 없으며, 기기를 완전히 철수한 뒤 새로 등록해야 합니다.
            </p>
            {source ? (
              <dl data-testid="quarantine-source" data-mode={source.mode}
                style={{ display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '6px 16px', margin: 0, fontSize: '13px' }}>
                <dt>기기 인증서 SHA-256</dt><dd style={{ margin: 0, overflowWrap: 'anywhere' }}><code data-testid="quarantine-certificate">{source.certificate}</code></dd>
                <dt>연결 버전</dt><dd data-testid="quarantine-channel-version" style={{ margin: 0 }}>{source.channelVersion}</dd>
                <dt>인증서 상태</dt><dd style={{ margin: 0 }}>{source.mode === 'already-revoked' ? '이미 폐기함 (연결 꺼짐)' : '아직 폐기 전'}</dd>
                {source.revokedAt && <><dt>폐기 시각</dt><dd data-testid="quarantine-revoked-at" style={{ margin: 0 }}>{new Date(source.revokedAt).toLocaleString('ko-KR')}</dd></>}
              </dl>
            ) : nodeId && (
              <p role={sourceError ? 'alert' : 'status'} data-testid="quarantine-source-state" style={sourceError ? alertStyle : note}>
                {sourceError ? `이 기기의 연결 기록을 읽지 못해 격리를 요청할 수 없습니다. ${sourceError}` : '서버에서 이 기기의 연결 기록을 읽는 중입니다.'}
              </p>
            )}
            <div style={row}>
              {nodeId && <Button size="sm" variant="secondary" data-testid="quarantine-source-reload" disabled={!actor || busy}
                onClick={() => setSourceRead((count) => count + 1)}>기록 다시 읽기</Button>}
              <label style={labelStyle}>멈춤 확인 (직접 고르기)
                <select data-testid="quarantine-interval" value={stoppedInterval} style={field}
                  onChange={(event) => setStoppedInterval(event.target.value as StoppedInterval | '')}>
                  <option value="">고르세요</option>
                  {STOPPED_INTERVALS.map((value) => <option key={value} value={value}>{STOP_LABEL[value]}</option>)}
                </select>
              </label>
            </div>
            <p data-testid="quarantine-interval-note" style={note}>
              멈춤을 확인하지 못했으면 기다리지 말고 '{STOP_LABEL['stop-not-confirmed']}'을 골라 바로 요청하세요. 격리는 똑같이 됩니다.
              이 값은 요청자가 적는 기록이며, 실제로 멈췄는지는 기기에서 따로 확인해야 합니다.
            </p>
          </div>
        )}
        <div>
          <Button size="sm" data-testid="containment-propose" onClick={propose}
            disabled={!actor || busy || !targetReady || (operation === 'quarantine' && (!source || !stoppedInterval))}>
            {OPERATION_LABEL[operation]} 승인 요청
          </Button>
        </div>
      </div>

      <div style={card}>
        <h3 style={{ margin: 0, fontSize: '16px' }}>2. 승인 요청 확인과 결정</h3>
        {waitingError && <p role="status" data-testid="containment-waiting-error" style={note}>{waitingError}</p>}
        {waiting && (waiting.items.length === 0
          ? <p data-testid="containment-waiting-empty" style={note}>대기 중인 승인 요청이 없습니다.</p>
          : <ul data-testid="containment-waiting" style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {waiting.items.map((item) => (
              <li key={item.approvalId} data-testid={`containment-waiting-${item.approvalId}`} style={{ ...row, alignItems: 'center' }}>
                <span style={note}>
                  {OPERATION_LABEL[item.operation]} · {nodeName(item.nodeId)} · 요청 {personName(item.requestedBy!, actor)} · 승인 {item.currentApprovals}/{item.requiredApprovals}명 · {new Date(item.expiresAt).toLocaleTimeString('ko-KR')} 만료
                </span>
                <Button size="sm" variant="secondary" data-testid={`containment-open-${item.approvalId}`} disabled={busy}
                  onClick={() => open(item.approvalId)}>내용 보기</Button>
              </li>
            ))}
          </ul>)}
        {waiting?.truncated && <p style={note}>먼저 만료되는 200건만 보입니다. 나머지는 승인 번호로 불러오세요.</p>}
        <div>
          <Button size="sm" variant="secondary" data-testid="containment-waiting-reload" disabled={!actor}
            onClick={() => setWaitingRead((count) => count + 1)}>목록 다시 읽기</Button>
        </div>
        <form style={row} onSubmit={(event) => { event.preventDefault(); void open(lookupId.trim()); }}>
          <label style={{ ...labelStyle, flex: 1, minWidth: '280px' }}>승인 번호로 불러오기
            <input data-testid="containment-lookup-id" value={lookupId} style={field} autoComplete="off" spellCheck={false}
              onChange={(event) => setLookupId(event.target.value)} />
          </label>
          <Button size="sm" variant="secondary" type="submit" data-testid="containment-lookup"
            disabled={!actor || busy || !isValidUuid(lookupId.trim())}>불러오기</Button>
        </form>

        {error && <p role="alert" data-testid="containment-error" style={alertStyle}>{error}</p>}

        {approval && (
          <div data-testid="containment-review" data-status={approval.status} style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            <dl style={{ display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '6px 16px', margin: 0, fontSize: '13px' }}>
              <dt>승인 번호</dt><dd style={{ margin: 0 }}><code data-testid="containment-approval-id">{approval.approvalId}</code></dd>
              {approval.requestedBy && <><dt>요청한 사람</dt><dd data-testid="containment-requester" title={approval.requestedBy} style={{ margin: 0 }}>{personName(approval.requestedBy, actor)}</dd></>}
              <dt>조작</dt><dd style={{ margin: 0 }}>{OPERATION_LABEL[approval.operation]}</dd>
              <dt>대상</dt><dd data-testid="containment-target" style={{ margin: 0 }}>{nodeName(approval.nodeId)}{approval.nodeId && <> <code>{approval.nodeId}</code></>}</dd>
              <dt>영향</dt><dd style={{ margin: 0 }}>{IMPACT[approval.operation]}</dd>
              <dt>사유</dt><dd style={{ margin: 0 }}>{REASON_LABEL[approval.reasonCode]}</dd>
              {loaded?.control && <><dt>대상의 남은 작업</dt><dd data-testid="containment-current-work" style={{ margin: 0 }}>
                자원 점유 {loaded.control.activeLeases}건 · 전달 대기 {loaded.control.pendingDeliveries}건 · 끝나지 않은 작업 {loaded.control.unsettledRuns}건
              </dd></>}
              {approval.quarantine && <><dt>격리 근거</dt><dd style={{ margin: 0, overflowWrap: 'anywhere' }}>
                인증서 <code>{approval.quarantine.certificate}</code> · 연결 v{approval.quarantine.channelVersion} · {approval.quarantine.mode === 'already-revoked' ? `이미 폐기함 (${approval.quarantine.revokedAt})` : '아직 폐기 전'}
              </dd>
              <dt>멈춤 확인</dt><dd data-testid="containment-stop" data-value={approval.quarantine.stoppedInterval} style={{ margin: 0 }}>
                요청자가 적은 값: {STOP_LABEL[approval.quarantine.stoppedInterval]}
              </dd></>}
              <dt>만료</dt><dd data-testid="containment-expiry" style={{ margin: 0 }}>
                {new Date(approval.expiresAt).toLocaleString('ko-KR')}{live && ` (${Math.floor(secondsLeft / 60)}분 ${secondsLeft % 60}초 남음)`}
              </dd>
              <dt>상태</dt><dd data-testid="containment-status" style={{ margin: 0 }}>{STATUS_LABEL[approval.status]} · {approval.currentApprovals === undefined ? `필요한 승인 ${approval.requiredApprovals}명` : `승인 ${approval.currentApprovals}/${approval.requiredApprovals}명`}</dd>
            </dl>

            {stale && <p role="alert" data-testid="containment-unusable" style={alertStyle}>{stale}</p>}

            {approval.status === 'pending' && !stale && mine && (
              <p data-testid="containment-own-request" style={note}>
                내가 요청한 승인이라 직접 승인할 수 없습니다. 승인 권한이 있는 사람의 이 화면에 요청이 나타납니다. 결정이 나면 이 화면이 바뀝니다.
              </p>
            )}
            {approval.status === 'pending' && !stale && myDecision && (
              <p data-testid="containment-decided" style={note}>내 승인을 보냈습니다. 다른 한 명의 승인이 더 필요합니다.</p>
            )}
            {approval.status === 'pending' && !stale && !mine && !myDecision && (nonce ? (
              <div style={row}>
                <p style={note}>위 내용이 맞는지 확인하고 60초 안에 결정하세요.</p>
                <Button size="sm" data-testid="containment-approve" disabled={!actor || busy} onClick={() => decide('approve')}>승인</Button>
                <Button size="sm" variant="danger" data-testid="containment-reject" disabled={!actor || busy} onClick={() => decide('reject')}>거절</Button>
              </div>
            ) : (
              <div>
                <Button size="sm" variant="secondary" data-testid="containment-challenge" disabled={!actor || busy} onClick={challenge}>
                  대상과 영향을 확인했습니다
                </Button>
              </div>
            ))}

            {((approval.status === 'approved' && !stale) || mustConfirmUse) && (
              <div style={row}>
                <Button size="sm" variant={isGlobalOperation(approval.operation) || approval.operation === 'quarantine' ? 'danger' : 'primary'}
                  data-testid="containment-execute" disabled={!actor || busy} onClick={execute}>
                  {mustConfirmUse ? '같은 요청의 결과 다시 확인' : `승인된 ${OPERATION_LABEL[approval.operation]} 실행`}
                </Button>
                <p style={note}>{mustConfirmUse
                  ? '응답을 받지 못했습니다. 이미 적용됐을 수 있으며, 다시 확인해도 두 번 적용되지 않습니다.'
                  : '요청한 사람만 실행할 수 있습니다.'}</p>
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
};
