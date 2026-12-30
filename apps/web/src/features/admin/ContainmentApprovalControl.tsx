import React, { useEffect, useState } from 'react';
import { Button } from '@/shared/ui/Button';
import {
  decideContainmentApproval,
  executeContainmentApproval,
  fetchContainmentApproval,
  fetchContainmentControl,
  proposeContainmentApproval,
} from '@/shared/api/containmentApprovals';
import type {
  ContainmentApprovalView,
  ContainmentResult,
  OperatorQuarantineEvidence,
} from '../../../../../packages/contracts-ts/src';

type Operation = ContainmentApprovalView['operation'];
type Reason = ContainmentApprovalView['reasonCode'];

export const ContainmentApprovalControl: React.FC<{
  operation: Operation;
  nodeId: string | null;
  expectedVersion?: number;
  reasonCode: Reason;
  autoExecute?: boolean;
  onApproval?: (approval: ContainmentApprovalView | null) => void;
  onExecuted?: (result: ContainmentResult) => void;
}> = ({ operation, nodeId, expectedVersion, reasonCode, autoExecute = false, onApproval, onExecuted }) => {
  const [version, setVersion] = useState(expectedVersion);
  const [approval, setApproval] = useState<ContainmentApprovalView | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [mode, setMode] = useState<OperatorQuarantineEvidence['mode']>('quarantine-before-revoke');
  const [certificate, setCertificate] = useState('');
  const [channelVersion, setChannelVersion] = useState('');
  const [stoppedInterval, setStoppedInterval] = useState<OperatorQuarantineEvidence['stoppedInterval']>('after-container-stop-without-floor');
  const [revokedAt, setRevokedAt] = useState('');
  const scope = `${operation}:${nodeId ?? 'global'}`;

  const updateApproval = (value: ContainmentApprovalView | null) => {
    setApproval(value);
    onApproval?.(value);
  };

  useEffect(() => {
    let active = true;
    setVersion(expectedVersion);
    updateApproval(null);
    setError(null);
    setNotice(null);
    if (expectedVersion === undefined) {
      fetchContainmentControl(nodeId ?? undefined)
        .then((control) => { if (active) setVersion(control.version); })
        .catch((reason) => { if (active) setError(reason?.problem?.detail || reason?.message || '제어 version을 확인하지 못했습니다.'); });
    }
    return () => { active = false; };
  }, [operation, nodeId, expectedVersion, reasonCode]);

  const evidence = (): OperatorQuarantineEvidence | undefined => {
    if (operation !== 'quarantine') return undefined;
    const parsed = Number(channelVersion);
    if (!/^[0-9a-f]{64}$/.test(certificate) || !Number.isSafeInteger(parsed) || parsed < 1) {
      throw new Error('현재 channel의 64자 인증서 SHA-256과 version을 입력해 주세요.');
    }
    if (mode === 'already-revoked' && !revokedAt.trim()) throw new Error('실제 revokedAt 시각을 입력해 주세요.');
    return {
      mode, certificate, channelVersion: parsed, stoppedInterval,
      ...(mode === 'already-revoked' ? { revokedAt: revokedAt.trim() } : {}),
    };
  };

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try { await action(); }
    catch (reason: any) { setError(reason?.problem?.detail || reason?.message || '운영 통제 요청이 실패했습니다.'); }
    finally { setBusy(false); }
  };

  const propose = () => run(async () => {
    if (!Number.isSafeInteger(version)) throw new Error('현재 제어 version을 먼저 확인해 주세요.');
    const result = await proposeContainmentApproval({
      operation, nodeId, expectedVersion: version!, reasonCode,
      ...(operation === 'quarantine' ? { quarantine: evidence() } : {}),
    }, `containment-propose:${crypto.randomUUID()}`);
    updateApproval(result);
    setNotice('승인 요청을 생성했습니다. 요청자가 아닌 두 사람이 5분 안에 승인해야 합니다.');
  });

  const decide = (decision: 'approve' | 'reject') => run(async () => {
    if (!approval) return;
    const result = await decideContainmentApproval(approval.approvalId, decision, `containment-vote:${crypto.randomUUID()}`);
    updateApproval(result);
    setNotice(result.status === 'approved' ? '두 사람의 승인이 완료됐습니다.' : '승인자 결정을 기록했습니다. 다른 승인자의 결정을 확인하세요.');
  });

  const refresh = () => run(async () => {
    if (!approval) return;
    updateApproval(await fetchContainmentApproval(approval.approvalId));
  });

  const execute = () => run(async () => {
    if (!approval) return;
    const result = await executeContainmentApproval(
      approval, `containment-execute:${crypto.randomUUID()}`, approval.quarantine,
    );
    onExecuted?.(result);
    setNotice(`서버가 ${operation} 요청을 접수했습니다. 실제 정지·복구는 관측과 영수증으로 확인합니다.`);
  });

  return (
    <section aria-label={`${operation} 두 사람 승인`} data-testid={`containment-approval-${scope}`}>
      <strong>{operation} · 대상 {nodeId ?? '전체'} · control version {version ?? '확인 중'}</strong>
      {operation === 'quarantine' && (
        <div>
          <label>증거 모드<select value={mode} onChange={(event) => setMode(event.target.value as OperatorQuarantineEvidence['mode'])}>
            <option value="quarantine-before-revoke">quarantine-before-revoke</option>
            <option value="already-revoked">already-revoked</option>
          </select></label>
          <label>현재 인증서 SHA-256<input value={certificate} onChange={(event) => setCertificate(event.target.value)} /></label>
          <label>현재 channel version<input type="number" min={1} value={channelVersion} onChange={(event) => setChannelVersion(event.target.value)} /></label>
          <label>정지 구간<select value={stoppedInterval} onChange={(event) => setStoppedInterval(event.target.value as OperatorQuarantineEvidence['stoppedInterval'])}>
            <option value="after-container-stop-without-floor">after-container-stop-without-floor</option>
            <option value="after-policy-replacement-without-floor">after-policy-replacement-without-floor</option>
          </select></label>
          {mode === 'already-revoked' && <label>실제 revokedAt<input value={revokedAt} onChange={(event) => setRevokedAt(event.target.value)} /></label>}
        </div>
      )}
      {!approval && <Button size="sm" disabled={busy || version === undefined} onClick={propose} data-testid={`containment-propose-${scope}`}>두 사람 승인 요청 생성</Button>}
      {approval && (
        <div>
          <span>승인 ID <code>{approval.approvalId}</code> · 상태 {approval.status} · 필수 {approval.requiredApprovals}명</span>
          <Button size="sm" disabled={busy} onClick={refresh}>승인 상태 조회</Button>
          {approval.status === 'pending' && (
            <>
              <Button size="sm" disabled={busy} onClick={() => decide('approve')} data-testid={`containment-approve-${scope}`}>승인자 전용 승인</Button>
              <Button size="sm" variant="secondary" disabled={busy} onClick={() => decide('reject')}>승인자 전용 거절</Button>
            </>
          )}
          {approval.status === 'approved' && autoExecute && (
            <Button size="sm" variant="danger" disabled={busy} onClick={execute} data-testid={`containment-execute-${scope}`}>요청자 전용 {operation} 실행</Button>
          )}
        </div>
      )}
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
    </section>
  );
};
