import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from '@/shared/ui/Button';
import { cancelKernelRun, cancelProblem } from '@/shared/api/kernelMutations';
import { serverNow } from '@/shared/api/serverClock';
import type { ModelRunRecord } from '@/shared/api/startRequestIds';
import {
  enqueueModelRun, fetchModelRunStatus, modelRunRefusal, prepareAgainText, type ModelRunRefusal, type ModelRunStatus,
} from '@/shared/api/modelRuns';
import { SingleDecision } from '@/features/approvals/SingleOperatorApproval';
import { useApprovalModeUnread, useSingleOperatorMode } from '@/shared/api/approvalMode';
import { SINGLE_OPERATOR_LABEL, singleOperatorFacts } from '@/shared/api/singleOperator';
import { ModelRunRefusalNotice } from './ModelRunRefusalNotice';

const POLL_MS = 5000;
const ENDED = ['succeeded', 'failed', 'cancelled'];
const STATE: Record<string, string> = {
  planned: '준비됨', awaiting_approval: '승인을 기다리거나 시작을 누르기 전입니다', scheduled: '시작 요청이 접수됐습니다. 노드는 아직 시작을 알리지 않았습니다',
  running: '노드에서 실행 중입니다', verifying: '결과를 확인하고 있습니다', recovering: '중단된 실행을 확인하고 있습니다',
  succeeded: '성공으로 끝났습니다', failed: '실패로 끝났습니다', cancelled: '취소됐습니다',
};
const at = (instant: string) => new Date(instant).toLocaleTimeString('ko-KR');

interface Props {
  projectId: string;
  runId: string;
  /** What the preparation answered; absent for a run opened by its ID. */
  record?: ModelRunRecord;
  accountId: string | null;
  nodeName: (nodeId: string) => string;
  onNavigateApproval?: (runId: string) => void;
  onNavigateRun?: (runId: string) => void;
  onChanged?: () => void;
  onRepeat?: (runId: string) => void;
}

/** One prepared model run: its two approvals, the start by its requester, and how it ended. */
export const ModelRunProgress: React.FC<Props> = ({
  projectId, runId, record, accountId, nodeName, onNavigateApproval, onNavigateRun, onChanged, onRepeat,
}) => {
  const [status, setStatus] = useState<ModelRunStatus | null>(null);
  const [readError, setReadError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<ModelRunRefusal | null>(null);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [busy, setBusy] = useState<'start' | 'cancel' | null>(null);
  const reads = useRef(0);

  const read = useCallback(async () => {
    const request = ++reads.current;
    try {
      const value = await fetchModelRunStatus(projectId, runId);
      if (request !== reads.current) return;
      setStatus(value);
      setReadError(null);
    } catch (error) {
      if (request !== reads.current) return;
      setReadError(modelRunRefusal(error, 'enqueue').detail);
    }
  }, [projectId, runId]);

  const state = status?.run.state;
  const ended = !!state && ENDED.includes(state);
  useEffect(() => {
    void read();
    if (ended) return undefined;
    const timer = setInterval(() => void read(), POLL_MS);
    return () => { clearInterval(timer); };
  }, [read, ended]);
  useEffect(() => () => { reads.current += 1; }, []);

  const approval = status?.approval ?? null;
  const single = approval ? singleOperatorFacts(approval) : null;
  const singleMode = useSingleOperatorMode();
  const modeUnread = useApprovalModeUnread();
  const votes = approval?.approvedBy?.length ?? (approval?.status === 'approved' ? 2 : 0);
  const past = (instant?: string | null) => !!instant && Date.parse(instant) <= serverNow();
  const waiting = state === 'awaiting_approval';
  const reservationOver = waiting && past(record?.reservedUntil);
  const approvalOver = waiting && past(approval?.expiresAt);

  const retry = record ? record.parentRunId !== null : undefined;
  const again = prepareAgainText(retry, singleMode);

  const cannotStart = !approval ? '이 실행의 승인 요청을 찾지 못했습니다.'
    : approval.status === 'rejected' ? `승인이 거절됐습니다. ${again}`
      : approvalOver || approval.status === 'expired' ? `승인 시간이 지났습니다. ${again}`
        : reservationOver ? `예약 시간이 지났습니다. ${again}`
          : approval.status !== 'approved' ? single ? '운영자의 승인을 기다립니다.' : `두 사람의 승인을 기다립니다. 지금 ${votes}명이 승인했습니다.`
            : approval.requesterId !== accountId ? `${single ? '운영자가' : '두 사람이'} 승인했습니다. 시작은 준비한 사람만 누를 수 있습니다.` : null;

  const act = async (kind: 'start' | 'cancel') => {
    if (busy || !approval && kind === 'start') return;
    setBusy(kind);
    setRefusal(null);
    setCancelError(null);
    try {
      if (kind === 'start') await enqueueModelRun(projectId, runId, approval!.approvalId);
      else await cancelKernelRun(projectId, runId);
      onChanged?.();
    } catch (error) {
      if (kind === 'start') setRefusal(modelRunRefusal(error, 'enqueue', retry));
      else setCancelError(cancelProblem(error));
    } finally {
      setBusy(null);
      void read();
    }
  };

  return (
    <div className="model-run-progress" data-testid="model-run-progress" data-run-id={runId} data-state={state ?? ''}>
      <strong>준비한 실행 {runId}</strong>
      <ul>
        <li data-testid="model-run-state">상태: {state ? `${STATE[state] ?? state} (${state})` : '읽고 있습니다'}</li>
        {record && <li data-testid="model-run-node-placed">노드: {nodeName(record.nodeId)} ({record.nodeChosen ? '직접 고른 노드' : '서버가 배치한 노드'})</li>}
        {record && record.generation > 1 && <li>실패한 실행 {record.parentRunId}의 재시도 · 처음 실행을 포함해 {record.generation}번째</li>}
        {waiting && approval && <li data-testid="model-run-votes">승인: {single ? SINGLE_OPERATOR_LABEL : <>두 사람 중 {votes}명</>} · 승인 시간은 {at(approval.expiresAt)}까지</li>}
        {waiting && record?.reservedUntil && <li>자리 예약: {at(record.reservedUntil)}까지. 그 전에 승인과 시작을 마쳐야 합니다.</li>}
      </ul>
      {single && <SingleDecision facts={single} />}
      {readError && <p role="alert">실행 상태를 읽지 못했습니다. {readError}</p>}
      {waiting && cannotStart && <p role="status" data-testid="model-run-cannot-start">{cannotStart}</p>}
      {refusal && !ended && <ModelRunRefusalNotice refusal={refusal} />}
      {cancelError && <p role="alert">{cancelError}</p>}
      {state === 'failed' && <p>저절로 다시 실행되지 않습니다. 재시도하려면 새로 준비하고 {singleMode ? '운영자의 승인을' : modeUnread ? '승인을' : '두 사람의 승인을'} 다시 받아야 합니다.</p>}
      {state === 'cancelled' && retry && <p data-testid="model-run-cancelled-repeat">앞의 실패한 실행은 다시 재시도할 수 없습니다. 더 실행하려면 AI Model Studio의 ‘저장된 모델의 새 실행’으로 준비하세요.</p>}
      <div className="model-run-actions">
        {waiting && (
          <Button variant="primary" size="sm" data-testid="model-run-start" disabled={busy !== null || cannotStart !== null} onClick={() => void act('start')}>
            {busy === 'start' ? '시작 요청 중…' : '모델 실행 시작'}
          </Button>
        )}
        {waiting && onNavigateApproval && approval?.status === 'pending' && (
          <Button size="sm" data-testid="model-run-approvals" onClick={() => onNavigateApproval(runId)}>승인 화면 열기</Button>
        )}
        {waiting && (
          <Button size="sm" data-testid="model-run-cancel" disabled={busy !== null} onClick={() => void act('cancel')}>
            {busy === 'cancel' ? '취소 요청 중…' : '이 준비 취소'}
          </Button>
        )}
        {!ended && <Button size="sm" data-testid="model-run-refresh" onClick={() => void read()}>상태 다시 확인</Button>}
        {onNavigateRun && <Button size="sm" data-testid="model-run-open-detail" onClick={() => onNavigateRun(runId)}>실행 상세 보기</Button>}
        {state === 'failed' && onRepeat && (
          <Button size="sm" data-testid="model-run-repeat" onClick={() => onRepeat(runId)}>이 실행의 재시도 준비하기</Button>
        )}
      </div>
    </div>
  );
};
