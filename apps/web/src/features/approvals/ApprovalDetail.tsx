import type { ReviewedAction } from '@/shared/api/approvalReview';
import React, { useState, useEffect, useReducer, useRef } from 'react';
import { ApprovalItem } from '@/contracts/types';
import { RiskBadge } from '@/shared/ui/RiskBadge';
import { Button } from '@/shared/ui/Button';
import { useModalA11y } from '@/shared/ui/useModalA11y';
import { useApprovalModeUnread } from '@/shared/api/approvalMode';
import { checkServerClock, doubtServerClock, serverNow } from '@/shared/api/serverClock';
import { useServerClock } from './useServerClock';
import { getApprovalStatusConfig } from './ApprovalCenter';
import { SINGLE_OPERATOR_LABEL, singleOperatorFacts } from '@/shared/api/singleOperator';
import { runTarget } from '@/features/auth/approvalLogin';
import { ApprovalModeHold } from './ApprovalModeNotice';
import { SingleDecision, SingleOperatorApproval } from './SingleOperatorApproval';

/** A timer this late means that the page or the PC stood still. */
const MAX_LATE_MS = 3000;

/** Approvals that have flashed: each does it once, also when it is opened again. */
const flashed = new Set<string>();

export interface ApprovalDetailProps {
  approval: ApprovalItem;
  currentUserId: string;
  reviewedAction?: ReviewedAction;
  /** The compared files of a resume are already on the screen. */
  changesShownAbove?: boolean;
  onApprove: (approvalId: string, nonce: string, shown?: ReviewedAction) => Promise<void>;
  onReject: (approvalId: string, reason: string) => Promise<void>;
}

export const ApprovalDetail: React.FC<ApprovalDetailProps> = ({
  approval,
  currentUserId,
  reviewedAction,
  changesShownAbove,
  onApprove,
  onReject,
}) => {
  // Always worked out again, never counted down: a hidden window's timers run late or not at all.
  const { trusted, failed, retry } = useServerClock(approval.projectId);
  const [, refresh] = useReducer((n: number) => n + 1, 0);
  const expiresAtMs = Date.parse(approval.expiresAt) || 0;
  const secondsRemaining = Math.max(0, Math.floor((expiresAtMs - serverNow()) / 1000));
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [showRejectModal, setShowRejectModal] = useState(false);

  const { containerRef: rejectModalRef, handleKeyDown: handleRejectKeyDown } = useModalA11y({
    isOpen: showRejectModal,
    onClose: () => setShowRejectModal(false),
  });

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    let due = performance.now();
    const update = () => {
      if (checkServerClock() && performance.now() - due > MAX_LATE_MS) doubtServerClock();
      refresh();
      const left = expiresAtMs - serverNow();
      const wait = left > 0 ? (left % 1000) + 5 : 1000; // Just after the digits change.
      due = performance.now() + wait;
      timer = setTimeout(update, wait);
    };
    update();
    return () => clearTimeout(timer);
  }, [expiresAtMs]);

  const isExpired = approval.status === 'expired' || (trusted && secondsRemaining === 0);
  const isEnding = trusted && !isExpired && secondsRemaining <= 60;
  // Changing the reduced-motion setting would otherwise start the five flashes again.
  const timeRef = useRef<HTMLSpanElement>(null);
  const [isFlashing, setIsFlashing] = useState(false);
  useEffect(() => {
    const element = timeRef.current;
    if (!element) return;
    const started = () => { flashed.add(approval.id); setIsFlashing(true); };
    const stopped = () => setIsFlashing(false);
    element.addEventListener('animationstart', started);
    element.addEventListener('animationend', stopped);
    element.addEventListener('animationcancel', stopped);
    return () => {
      element.removeEventListener('animationstart', started);
      element.removeEventListener('animationend', stopped);
      element.removeEventListener('animationcancel', stopped);
    };
  }, [approval.id]);
  const mayFlash = isEnding && (isFlashing || !flashed.has(approval.id));
  const hasDiff = Boolean(approval.unifiedDiff && approval.unifiedDiff.trim().length > 0);
  const diffRequired = approval.riskLevel === 'L3';
  const isDiffLoadFailed = diffRequired && !hasDiff;

  const single = singleOperatorFacts(approval);

  // Two-Person Rule constraint
  const isRequester = !single && Boolean(approval.requestedBy && approval.requestedBy === currentUserId);
  const isFirstApprover = Boolean(currentUserId) && approval.firstApprovedBy === currentUserId;
  const isWaitingSecondApproval = approval.requiredApprovals !== 1 &&
    approval.status === 'pending' && Boolean(approval.firstApprovedBy && !approval.secondApprovedBy);
  const isSelfApprovalBlocked = (isWaitingSecondApproval && isFirstApprover) || isRequester;

  const reviewed = Boolean(currentUserId && reviewedAction && reviewedAction.actionDigest === approval.actionDigest && approval.riskLevel && approval.command);
  const modeUnread = useApprovalModeUnread();
  const canApprove =
    !modeUnread &&
    !single &&
    trusted &&
    !isExpired &&
    reviewed &&
    !isSubmitting &&
    (!diffRequired || hasDiff) &&
    !isSelfApprovalBlocked &&
    approval.status === 'pending';

  const formatTimer = (totalSec: number) => {
    const min = Math.floor(totalSec / 60);
    const sec = totalSec % 60;
    return `${min.toString().padStart(2, '0')}:${sec.toString().padStart(2, '0')}`;
  };

  const handleConfirmApprove = async () => {
    if (!canApprove || !checkServerClock()) return;
    setIsSubmitting(true);
    try {
      await onApprove(approval.id, approval.nonce ?? '', reviewedAction);
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleConfirmReject = async () => {
    if (isExpired || isSubmitting || !approval.actionDigest || approval.status !== 'pending') return;
    setIsSubmitting(true);
    try {
      await onReject(approval.id, '');
      setShowRejectModal(false);
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div
      style={{
        maxWidth: '900px',
        margin: '0 auto',
        backgroundColor: 'var(--color-bg-surface)',
        borderRadius: 'var(--radius-lg)',
        border: '1px solid var(--color-border-subtle)',
        boxShadow: 'var(--shadow-md)',
        overflow: 'hidden',
      }}
    >
      {/* Top Banner: ID, Risk Level, Countdown */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '16px 24px',
          backgroundColor: 'var(--color-bg-subtle)',
          borderBottom: '1px solid var(--color-border-subtle)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          {approval.riskLevel ? <RiskBadge level={approval.riskLevel} singleOperator={single !== null} /> : <span>위험도 미관측</span>}
          <h2 style={{ fontSize: '1.125rem', fontWeight: 600 }}>
            승인 요청: <code>{approval.id}</code>
          </h2>
          {/* Approval Status Badge */}
          {(() => {
            const statusCfg = getApprovalStatusConfig(approval.status);
            return (
              <span
                data-testid={`approval-detail-status-${approval.status}`}
                style={{
                  fontSize: '0.75rem',
                  padding: '2px 8px',
                  borderRadius: 'var(--radius-sm)',
                  fontWeight: 600,
                  backgroundColor: statusCfg.bg,
                  color: statusCfg.color,
                  border: `1px solid ${statusCfg.border}`,
                }}
              >
                {statusCfg.label}
              </span>
            );
          })()}
          {approval.boundRunVersion && (
            <span
              data-testid="bound-version-badge"
              style={{
                fontSize: '0.75rem',
                padding: '2px 8px',
                borderRadius: '12px',
                fontWeight: 600,
                backgroundColor: 'var(--color-bg-surface)',
                color: 'var(--color-brand-primary)',
                border: '1px solid var(--color-brand-primary)',
              }}
            >
              Bound Version: v{approval.boundRunVersion}
            </span>
          )}
        </div>

        <div className="approval-time-left" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <span style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)' }}>남은 시간:</span>
          <span
            ref={timeRef}
            style={{
              fontSize: '1rem',
              fontWeight: 700,
              fontFamily: 'monospace',
              color:
                isExpired || isEnding
                  ? 'var(--color-status-offline)'
                  : 'var(--color-text-primary)',
              animation: mayFlash ? 'pulse 1s 5' : 'none',
            }}
          >
            {isExpired ? '만료됨 (00:00)' : trusted ? formatTimer(secondsRemaining) : '시간을 다시 확인하는 중'}
          </span>
          {/* Always present, so a screen reader announces the words once when they appear. */}
          <strong role="status" data-testid="approval-expiry-warning">
            {isEnding ? '곧 만료됩니다' : failed ? '서버에서 시간을 확인하지 못해 승인을 막아 두었습니다.' : ''}
          </strong>
          {failed && <button type="button" onClick={retry}>시간 다시 확인</button>}
        </div>
      </div>

      <div style={{ padding: '24px' }}>
        {approval.status === 'pending' && (!approval.riskLevel || !approval.command) && <p role="status">승인할 작업 내용과 위험도를 확인하지 못해 승인이 보류됩니다.</p>}
        <p>작업 다이제스트: <code>{approval.actionDigest ?? '미관측'}</code> · {single ? SINGLE_OPERATOR_LABEL : <>필요 승인 수: {approval.requiredApprovals ?? '미관측'}</>}</p>
        {/* Key Execution Metadata Grid */}
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))',
            gap: '16px',
            marginBottom: '24px',
            padding: '16px',
            backgroundColor: 'var(--color-bg-canvas)',
            borderRadius: 'var(--radius-md)',
          }}
        >
          <div>
            <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>실행 대상:</span>
            <div style={{ fontSize: '0.875rem', fontWeight: 600, marginTop: '2px' }}>
              {approval.target ?? '미관측'} (Node: {approval.nodeId ?? '미관측'})
            </div>
          </div>

          <div>
            <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>명령 / 도구:</span>
            <div style={{ fontSize: '0.875rem', fontWeight: 600, fontFamily: 'monospace', marginTop: '2px' }}>
              {approval.command ?? '미관측'}
            </div>
          </div>

          <div>
            <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>비용 / 잔여 예산:</span>
            <div style={{ fontSize: '0.875rem', fontWeight: 600, marginTop: '2px' }}>
              {approval.estimatedCostKrw?.toLocaleString() ?? '미관측'} KRW 소모 예상 (잔여 {approval.remainingBudgetKrw?.toLocaleString() ?? '미관측'} KRW)
            </div>
          </div>

          <div>
            <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>영향 반경:</span>
            <div style={{ fontSize: '0.875rem', fontWeight: 600, marginTop: '2px' }}>
              {!approval.blastRadius ? '미관측' : approval.blastRadius === 'workspace_isolated' ? '🟢 워크스페이스 격리 유지' : '🔴 호스트 경계 / 외부 영향 가능'}
            </div>
          </div>
        </div>

        {/* Rollback Warning Badge */}
        {!approval.rollbackPlan && (
          <div
            data-testid="rollback-warning-banner"
            style={{
              padding: '12px 16px',
              // Ordinary approvals carry no rollback plan; only a high-risk one without it is a warning.
              backgroundColor: approval.riskLevel === 'L3' ? 'var(--color-risk-l3-bg)' : 'var(--color-bg-subtle)',
              border: `1px solid ${approval.riskLevel === 'L3' ? 'var(--color-risk-l3-border)' : 'var(--color-border-subtle)'}`,
              borderRadius: 'var(--radius-md)',
              color: approval.riskLevel === 'L3' ? 'var(--color-risk-l3-text)' : 'var(--color-text-secondary)',
              fontSize: '0.875rem',
              fontWeight: 500,
              marginBottom: '20px',
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
            }}
          >
            <span>{approval.riskLevel === 'L3' ? '⚠️' : 'ℹ️'}</span>
            <span>롤백 계획이 이 응답에 포함되어 있지 않습니다.</span>
          </div>
        )}

        {/* Unified Diff Section */}
        <div style={{ marginBottom: '24px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
            <h3 style={{ fontSize: '0.9375rem', fontWeight: 600 }}>변경 Unified Diff:</h3>
            {isDiffLoadFailed && (
              <span style={{ fontSize: '0.8125rem', color: 'var(--color-status-offline)', fontWeight: 600 }}>
                Diff 로드 실패로 인해 승인이 차단되었습니다
              </span>
            )}
          </div>

          <pre
            style={{
              padding: '14px',
              backgroundColor: 'var(--color-bg-canvas)',
              color: 'var(--color-text-primary)',
              borderRadius: 'var(--radius-md)',
              fontFamily: 'SFMono-Regular, Consolas, "Liberation Mono", Menlo, monospace',
              fontSize: '0.8125rem',
              overflowX: 'auto',
              maxHeight: '260px',
              lineHeight: 1.5,
              border: isDiffLoadFailed ? '1px solid var(--color-status-offline)' : '1px solid var(--color-border-strong)',
            }}
          >
            {hasDiff
              ? approval.unifiedDiff
              : isDiffLoadFailed
              ? '(L3 고위험 작업의 필수 Diff 데이터를 불러올 수 없습니다)'
              : changesShownAbove
              ? '재개할 때 바뀐 파일은 위의 비교 결과에서 확인하세요.'
              : '파일 변경 내역이 이 응답에 포함되어 있지 않습니다.'}
          </pre>
        </div>

        {/* Policy Reason & Two-Person Status */}
        <div
          style={{
            padding: '14px',
            backgroundColor: 'var(--color-bg-subtle)',
            borderRadius: 'var(--radius-md)',
            marginBottom: '24px',
            fontSize: '0.875rem',
          }}
        >
          <div style={{ marginBottom: '6px' }}>
            <strong>정책 버전:</strong> {approval.policyReason}
          </div>
          {approval.requiredApprovals === 2 && <p data-testid="approval-progress">
            서로 다른 검토자 2인의 승인이 필요합니다. {approval.votesObserved
              ? `현재 ${approval.secondApprovedBy ? 2 : approval.firstApprovedBy ? 1 : 0}/2 승인.`
              : '현재 투표 내역은 이 응답에 포함되지 않습니다.'}
          </p>}
          {single && (approval.status === 'pending' && !isExpired
            ? <SingleOperatorApproval key={single.requestId} target={runTarget(approval)} facts={single}
                digest={approval.actionDigest ?? ''} expiresAt={approval.expiresAt} reviewed={reviewed && (!diffRequired || hasDiff)} />
            : <SingleDecision facts={single} />)}
          {isRequester && approval.status === 'pending' && (
            <div style={{ marginTop: '8px', color: 'var(--color-status-offline)', fontWeight: 600 }}>
              요청자 승인 차단: 요청자 본인({currentUserId})은 2인 승인 원칙(Two-Person Rule)에 따라 자체 승인할 수 없습니다.
            </div>
          )}
          {isWaitingSecondApproval && isFirstApprover && !isRequester && (
            <div style={{ marginTop: '8px', color: 'var(--color-status-degraded)', fontWeight: 600 }}>
              자가 승인 차단: 1차 승인자는 동일 요청을 2차 승인할 수 없습니다 (상호 견제 원칙).
            </div>
          )}
        </div>

        {!single && approval.status === 'pending' && <ApprovalModeHold />}
        {/* Action Buttons */}
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '12px' }}>
          <Button
            data-testid="approval-reject-button"
            variant="secondary"
            size="md"
            disabled={isExpired || isSubmitting || approval.status !== 'pending' || !approval.actionDigest}
            onClick={() => setShowRejectModal(true)}
          >
            반려
          </Button>

          {!single && <Button
            variant="primary"
            size="md"
            disabled={!canApprove}
            isLoading={isSubmitting}
            onClick={handleConfirmApprove}
          >
            {isWaitingSecondApproval ? '2차 최종 승인 확정' : '승인 확정'}
          </Button>}
        </div>
      </div>

      {/* Reject Reason Modal */}
      {showRejectModal && (
        <div
          ref={rejectModalRef}
          role="dialog"
          aria-modal="true"
          aria-labelledby="reject-modal-title"
          onKeyDown={handleRejectKeyDown}
          tabIndex={-1}
          style={{
            position: 'fixed',
            inset: 0,
            backgroundColor: 'var(--color-bg-backdrop)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 100,
          }}
        >
          <div
            style={{
              width: '100%',
              maxWidth: '480px',
              backgroundColor: 'var(--color-bg-surface)',
              borderRadius: 'var(--radius-lg)',
              padding: '24px',
              boxShadow: 'var(--shadow-lg)',
            }}
          >
            <h3 id="reject-modal-title" style={{ fontSize: '1.125rem', fontWeight: 600, marginBottom: '12px' }}>
              승인 요청 반려 확인
            </h3>
            <p style={{ fontSize: '0.875rem', color: 'var(--color-text-muted)', marginBottom: '16px' }}>
              이 승인 요청을 반려하시겠습니까? 서버에서 처리 결과를 확인합니다.
            </p>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px' }}>
              <Button variant="ghost" size="sm" onClick={() => setShowRejectModal(false)}>
                취소
              </Button>
              <Button
                variant="danger"
                size="sm"
                disabled={isExpired || isSubmitting || !approval.actionDigest || approval.status !== 'pending'}
                isLoading={isSubmitting}
                onClick={handleConfirmReject}
              >
                반려 확인
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
