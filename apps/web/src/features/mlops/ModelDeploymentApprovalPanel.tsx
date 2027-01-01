import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ApprovalModeHold } from '@/features/approvals/ApprovalModeNotice';
import { approvalModeUnread, useApprovalModeUnread, useSingleOperatorMode } from '@/shared/api/approvalMode';
import { Button } from '@/shared/ui/Button';
import {
  formatDeploymentApprovalError,
  generateIdempotencyKey,
  modelRegistryObservation,
  type ModelDeploymentApprovalResponse,
  type ModelDeploymentEnvironment,
  type ModelDeploymentRecordResponse,
} from '@/shared/api/modelRegistryObservation';

import { ConditionNotice } from './ConditionNotice';
import type { VersionConditions } from './releaseConditions';

const HEX_64_REGEX = /^[0-9a-f]{64}$/;

export interface ModelDeploymentApprovalPanelProps {
  projectId: string;
  modelId: string;
  version: string;
  currentUserId?: string;
  canRequest: boolean;
  canApprove: boolean;
  suggestedContentSha256?: string;
  /** What the server records about this version; a deployment record needs a released one. */
  conditions: VersionConditions;
  onRecorded: (record: ModelDeploymentRecordResponse) => void;
  onAnnounce?: (message: string) => void;
}

function formatRemainingTime(approval: ModelDeploymentApprovalResponse, elapsedMs: number): {
  expired: boolean;
  remainingSeconds: number;
  label: string;
} {
  const { expiresAt: expiresAtIso, serverTime, remainingMs } = approval;
  const windowMs = Math.min(remainingMs, Date.parse(expiresAtIso) - Date.parse(serverTime));
  const diffSec = Math.max(0, Math.ceil((windowMs - elapsedMs) / 1000));
  if (diffSec <= 0) {
    return {
      expired: true,
      remainingSeconds: 0,
      label: '예상 남은 시간 0초 · 서버에서 유효 여부를 확인하세요',
    };
  }
  const mins = Math.floor(diffSec / 60);
  const secs = String(diffSec % 60).padStart(2, '0');
  return {
    expired: false,
    remainingSeconds: diffSec,
    label: `${mins}분 ${secs}초 남음 (유효 5분 · 만료 시각: ${expiresAtIso})`,
  };
}

export const ModelDeploymentApprovalPanel: React.FC<ModelDeploymentApprovalPanelProps> = ({
  projectId,
  modelId,
  version,
  currentUserId,
  canRequest,
  canApprove,
  suggestedContentSha256,
  conditions,
  onRecorded,
  onAnnounce,
}) => {
  const singleMode = useSingleOperatorMode();
  const modeUnread = useApprovalModeUnread();
  const [environment, setEnvironment] = useState<ModelDeploymentEnvironment>('lab');
  const [contentSha256, setContentSha256] = useState('');
  const [approvalIdInput, setApprovalIdInput] = useState('');

  const [activeApproval, setActiveApproval] = useState<ModelDeploymentApprovalResponse | null>(null);

  const [requestLoading, setRequestLoading] = useState(false);
  const [loadLoading, setLoadLoading] = useState(false);
  const [voteLoading, setVoteLoading] = useState(false);
  const [recordLoading, setRecordLoading] = useState(false);

  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [elapsedMs, setElapsedMs] = useState(0);

  const [requestKey, setRequestKey] = useState<string>(() => generateIdempotencyKey('dpa'));
  const [voteKey, setVoteKey] = useState<string>(() => generateIdempotencyKey('dpv'));
  const [recordKey, setRecordKey] = useState<string>(() => generateIdempotencyKey('dpl'));

  const abortRef = useRef<AbortController | null>(null);
  const generationRef = useRef(0);

  const trimmedProject = projectId.trim();
  const trimmedModel = modelId.trim();
  const trimmedVersion = version.trim();
  const hasTarget = Boolean(trimmedProject && trimmedModel && trimmedVersion);

  // Reset in-flight requests and target-bound approval state when target or user changes
  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    generationRef.current += 1;
    setActiveApproval(null);
    setErrorMessage(null);
    setStatusMessage(null);
    setRequestLoading(false);
    setLoadLoading(false);
    setVoteLoading(false);
    setRecordLoading(false);
    setRequestKey(generateIdempotencyKey('dpa'));
    setVoteKey(generateIdempotencyKey('dpv'));
    setRecordKey(generateIdempotencyKey('dpl'));
  }, [trimmedProject, trimmedModel, trimmedVersion, currentUserId]);

  useEffect(() => {
    if (!activeApproval) return;
    const start = performance.now();
    const timer = setInterval(() => setElapsedMs(performance.now() - start), 1000);
    return () => clearInterval(timer);
  }, [activeApproval]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const remaining = useMemo(() => {
    if (!activeApproval) return null;
    return formatRemainingTime(activeApproval, elapsedMs);
  }, [activeApproval, elapsedMs]);

  const isCurrentUserRequester = activeApproval?.isRequester === true;
  const hasCurrentUserVoted = activeApproval?.hasVoted === true;

  const targetMatchesApproval = Boolean(
    activeApproval &&
      activeApproval.projectId === trimmedProject &&
      activeApproval.modelId === trimmedModel &&
      activeApproval.version === trimmedVersion
  );

  // Requester NEVER sees the approve button; non-approvers NEVER see it either.
  const showVoteButton = Boolean(
    activeApproval &&
      targetMatchesApproval &&
      canApprove &&
      !isCurrentUserRequester &&
      !hasCurrentUserVoted &&
      activeApproval.voteCount < 2
  );

  const deployMissing = conditions.state === 'read' && conditions.stage !== 'released'
    ? ['아직 릴리스되지 않은 버전입니다. 모델 릴리스 탭에서 먼저 릴리스하세요.', ...conditions.releaseMissing] : [];
  const versionReady = deployMissing.length === 0 && conditions.state !== 'checking';

  const canRecordDeployment = Boolean(
    activeApproval &&
      versionReady &&
      targetMatchesApproval &&
      canApprove &&
      activeApproval.voteCount >= 2 &&
      !recordLoading
  );

  const handleEnvironmentChange = (nextEnv: ModelDeploymentEnvironment) => {
    setEnvironment(nextEnv);
    setErrorMessage(null);
    setRequestKey(generateIdempotencyKey('dpa'));
    setRecordKey(generateIdempotencyKey('dpl'));
  };

  const handleContentShaChange = (val: string) => {
    setContentSha256(val);
    setErrorMessage(null);
    setRequestKey(generateIdempotencyKey('dpa'));
  };

  const handleApprovalIdInputChange = (val: string) => {
    setApprovalIdInput(val);
    setErrorMessage(null);
    setVoteKey(generateIdempotencyKey('dpv'));
    setRecordKey(generateIdempotencyKey('dpl'));
  };

  const handleRequestApproval = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    if (!canRequest) {
      setErrorMessage('배포 승인 요청 권한(canRequest)이 없는 계정입니다.');
      return;
    }
    if (!hasTarget) {
      setErrorMessage('프로젝트 ID, 모델 ID, 버전을 먼저 입력하세요.');
      return;
    }
    const normalizedSha = contentSha256.trim().toLowerCase();
    if (!HEX_64_REGEX.test(normalizedSha)) {
      setErrorMessage('모델 내용 다이제스트(contentSha256)는 64자리 소문자 16진수 SHA-256이어야 합니다.');
      return;
    }

    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const gen = ++generationRef.current;

    setRequestLoading(true);
    try {
      const res = await modelRegistryObservation.requestModelDeploymentApproval(
        trimmedProject,
        trimmedModel,
        trimmedVersion,
        { environment, contentSha256: normalizedSha },
        { idempotencyKey: requestKey, signal: ctrl.signal }
      );
      if (generationRef.current !== gen || ctrl.signal.aborted) return;
      setActiveApproval(res);
      setApprovalIdInput(res.approvalId);
      setElapsedMs(0);
      setRequestKey(generateIdempotencyKey('dpa'));
      const msg = `배포 승인 요청 생성 완료 (${res.approvalId}). ${approvalModeUnread() ? '누가 승인하는지는 승인 방식을 확인한 뒤에 나옵니다.' : '요청자는 직접 승인할 수 없으며 다른 승인자 2명에게 승인 번호를 전달하세요.'}`;
      setStatusMessage(msg);
      onAnnounce?.(msg);
    } catch (err: unknown) {
      if (generationRef.current !== gen || ctrl.signal.aborted) return;
      // Preserve requestKey so retrying after a lost response replays the same request safely.
      setErrorMessage(formatDeploymentApprovalError(err, 'request'));
    } finally {
      if (generationRef.current === gen || abortRef.current === ctrl) {
        setRequestLoading(false);
      }
    }
  };

  const handleLoadApproval = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    if (!canApprove) {
      setErrorMessage('승인 요청을 열어 검토하려면 프로젝트 승인 권한(canApprove)이 필요합니다.');
      return;
    }
    if (!hasTarget) {
      setErrorMessage('프로젝트 ID, 모델 ID, 버전을 먼저 입력하세요.');
      return;
    }
    const aid = approvalIdInput.trim();
    if (aid.length < 1 || aid.length > 30) {
      setErrorMessage('승인 번호(approvalId)는 1~30자여야 합니다.');
      return;
    }

    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const gen = ++generationRef.current;

    setLoadLoading(true);
    try {
      const res = await modelRegistryObservation.fetchModelDeploymentApproval(
        trimmedProject,
        trimmedModel,
        trimmedVersion,
        aid,
        { signal: ctrl.signal }
      );
      if (generationRef.current !== gen || ctrl.signal.aborted) return;
      setActiveApproval(res);
      setEnvironment(res.environment);
      setElapsedMs(0);
      setVoteKey(generateIdempotencyKey('dpv'));
      setRecordKey(generateIdempotencyKey('dpl'));
      const msg = `승인 요청 [${res.approvalId}] 조회 완료 — 현재 모인 표 ${res.voteCount}${approvalModeUnread() ? '' : ' / 2'}.`;
      setStatusMessage(msg);
      onAnnounce?.(msg);
    } catch (err: unknown) {
      if (generationRef.current !== gen || ctrl.signal.aborted) return;
      setActiveApproval(null);
      setErrorMessage(formatDeploymentApprovalError(err, 'load'));
    } finally {
      if (generationRef.current === gen || abortRef.current === ctrl) {
        setLoadLoading(false);
      }
    }
  };

  const handleVoteApproval = async () => {
    setErrorMessage(null);
    setStatusMessage(null);
    if (!activeApproval || !targetMatchesApproval) {
      setErrorMessage('먼저 승인 번호로 요청을 열어 검토하세요.');
      return;
    }
    if (!canApprove || isCurrentUserRequester || hasCurrentUserVoted) {
      setErrorMessage('요청자 본인이거나 승인 권한(canApprove)이 없어 투표할 수 없습니다.');
      return;
    }

    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const gen = ++generationRef.current;

    setVoteLoading(true);
    try {
      const res = await modelRegistryObservation.voteModelDeploymentApproval(
        trimmedProject,
        trimmedModel,
        trimmedVersion,
        activeApproval.approvalId,
        activeApproval.approvalDigest,
        { idempotencyKey: voteKey, signal: ctrl.signal }
      );
      if (generationRef.current !== gen || ctrl.signal.aborted) return;
      setActiveApproval(res);
      setElapsedMs(0);
      setVoteKey(generateIdempotencyKey('dpv'));
      const msg =
        res.voteCount >= 2
          ? `2인 승인 완료 (${res.voteCount} / 2). 만료 전에 모델 배포 기록을 진행할 수 있습니다.`
          : `승인 1표 기록 완료 (${res.voteCount} / 2). 다른 승인자 1명의 추가 승인이 필요합니다.`;
      setStatusMessage(msg);
      onAnnounce?.(msg);
    } catch (err: unknown) {
      if (generationRef.current !== gen || ctrl.signal.aborted) return;
      // Preserve voteKey for safe idempotent retry on lost response.
      setErrorMessage(formatDeploymentApprovalError(err, 'vote'));
    } finally {
      if (generationRef.current === gen || abortRef.current === ctrl) {
        setVoteLoading(false);
      }
    }
  };

  const handleRecordDeployment = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    if (!canApprove) {
      setErrorMessage('승인 권한(canApprove)이 없는 계정은 모델 배포를 기록할 수 없습니다.');
      return;
    }
    if (!activeApproval || !targetMatchesApproval) {
      setErrorMessage(`먼저 승인 번호로 요청을 열어 ${modeUnread ? '' : '2인 '}승인 완료 상태를 확인하세요.`);
      return;
    }
    if (activeApproval.voteCount < 2) {
      setErrorMessage(modeUnread ? `승인이 아직 끝나지 않았습니다. (현재 모인 표: ${activeApproval.voteCount})`
        : `서로 다른 승인자 2명의 표가 필요합니다. (현재 모인 표: ${activeApproval.voteCount} / 2)`);
      return;
    }

    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const gen = ++generationRef.current;

    setRecordLoading(true);
    try {
      const res = await modelRegistryObservation.recordModelDeployment(
        trimmedProject,
        trimmedModel,
        trimmedVersion,
        {
          environment: activeApproval.environment,
          approvalId: activeApproval.approvalId,
        },
        { idempotencyKey: recordKey, signal: ctrl.signal }
      );
      if (generationRef.current !== gen || ctrl.signal.aborted) return;
      setRecordKey(generateIdempotencyKey('dpl'));
      onRecorded(res);
      const msg = `모델 배포 기록 완료 (${res.deploymentId}, ${res.environment}). 실제 장비 설치는 별도 운영 절차입니다.`;
      setStatusMessage(msg);
      onAnnounce?.(msg);
    } catch (err: unknown) {
      if (generationRef.current !== gen || ctrl.signal.aborted) return;
      // Preserve recordKey so retrying after a lost HTTP response sends the exact same Idempotency-Key.
      setErrorMessage(formatDeploymentApprovalError(err, 'record'));
    } finally {
      if (generationRef.current === gen || abortRef.current === ctrl) {
        setRecordLoading(false);
      }
    }
  };

  if (singleMode) return (
    <p role="status" data-testid="deployment-single-mode">
      지금은 한 사람 승인 방식이라 모델 배포 기록을 남길 수 없습니다. 배포 기록에는 요청한 사람이 아닌 두 사람의 확인이 필요하기 때문입니다.
      모델 실행은 할 수 있습니다.
    </p>
  );

  return (
    <div data-testid="deployment-approval-workflow" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div style={{ fontSize: '12px', color: 'var(--color-text-muted)', lineHeight: 1.5 }}>
        ℹ️ 모델 배포 기록은 <strong>1) 배포 승인 요청 → 2) 번호로 요청 열기 → 3) {modeUnread ? '승인' : '요청자와 다른 승인자 2명의 승인'} → 4) 배포 기록</strong> 순서로 진행하며, 요청 시점부터 <strong>5분</strong> 안에 완료해야 합니다. 실행 승인 ID는 사용할 수 없습니다.
      </div>

      <ConditionNotice id="deploy-conditions" testId="deploy-missing-conditions" action="배포를 기록"
        conditions={conditions} missing={deployMissing} />

      {/* Step 1: Request Deployment Approval */}
      <form
        noValidate
        onSubmit={handleRequestApproval}
        data-testid="deploy-step1-request-form"
        style={{
          padding: '12px',
          borderRadius: '6px',
          backgroundColor: 'var(--color-bg-subtle)',
          border: '1px solid var(--color-border-strong)',
          display: 'flex',
          flexDirection: 'column',
          gap: '10px',
        }}
      >
        <div style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text-primary)' }}>
          1단계 · 배포 승인 요청 (POST /deployment-approvals)
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '10px' }}>
          <div>
            <label htmlFor="select-deploy-environment" style={{ display: 'block', fontSize: '11px', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
              배포 환경 (environment) *
            </label>
            <select
              id="select-deploy-environment"
              data-testid="select-deploy-environment"
              value={environment}
              onChange={(e) => handleEnvironmentChange(e.target.value as ModelDeploymentEnvironment)}
              style={{
                width: '100%',
                padding: '6px 10px',
                backgroundColor: 'var(--color-bg-surface)',
                border: '1px solid var(--color-border-strong)',
                borderRadius: '4px',
                color: 'var(--color-text-primary)',
                fontSize: '12px',
                boxSizing: 'border-box',
              }}
            >
              <option value="lab">lab</option>
              <option value="staging">staging</option>
              <option value="pilot">pilot</option>
            </select>
          </div>
          <div>
            <label htmlFor="input-deploy-content-sha256" style={{ display: 'block', fontSize: '11px', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
              모델 버전 다이제스트 (contentSha256, 64자리 SHA-256) *
            </label>
            <div style={{ display: 'flex', gap: '6px' }}>
              <input
                id="input-deploy-content-sha256"
                data-testid="input-deploy-content-sha256"
                type="text"
                maxLength={64}
                placeholder="64자리 소문자 SHA-256"
                value={contentSha256}
                onChange={(e) => handleContentShaChange(e.target.value)}
                style={{
                  flex: 1,
                  padding: '6px 10px',
                  backgroundColor: 'var(--color-bg-surface)',
                  border: '1px solid var(--color-border-strong)',
                  borderRadius: '4px',
                  color: 'var(--color-text-primary)',
                  fontSize: '12px',
                  fontFamily: 'var(--font-mono, monospace)',
                  boxSizing: 'border-box',
                }}
              />
              {suggestedContentSha256 && HEX_64_REGEX.test(suggestedContentSha256) && (
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  data-testid="btn-fill-trace-digest"
                  onClick={() => handleContentShaChange(suggestedContentSha256)}
                >
                  계보 해시 채우기
                </Button>
              )}
            </div>
          </div>
        </div>
        <div style={{ display: 'flex', gap: '10px', alignItems: 'center', flexWrap: 'wrap' }}>
          <Button
            size="sm"
            variant="primary"
            type="submit"
            data-testid="btn-request-deployment-approval"
            disabled={requestLoading || !canRequest || !hasTarget || !HEX_64_REGEX.test(contentSha256.trim().toLowerCase())}
          >
            {requestLoading ? '요청 생성 중...' : '배포 승인 요청 (POST /deployment-approvals)'}
          </Button>
          {!canRequest && (
            <span data-testid="deploy-request-permission-note" style={{ fontSize: '11px', color: 'var(--color-status-degraded)' }}>
              ⚠️ 요청 권한(canRequest)이 필요한 작업입니다.
            </span>
          )}
        </div>
      </form>

      {/* Step 2: Open Approval Request by ID */}
      <form
        noValidate
        onSubmit={handleLoadApproval}
        data-testid="deploy-step2-load-form"
        style={{
          padding: '12px',
          borderRadius: '6px',
          backgroundColor: 'var(--color-bg-subtle)',
          border: '1px solid var(--color-border-strong)',
          display: 'flex',
          flexDirection: 'column',
          gap: '10px',
        }}
      >
        <div style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text-primary)' }}>
          2단계 · 승인 번호로 요청 열기 (GET /deployment-approvals/:approvalId)
        </div>
        <div style={{ display: 'flex', gap: '8px', alignItems: 'flex-end', flexWrap: 'wrap' }}>
          <div style={{ flex: 1, minWidth: '240px' }}>
            <label htmlFor="input-deploy-approval-id" style={{ display: 'block', fontSize: '11px', color: 'var(--color-text-muted)', marginBottom: '4px' }}>
              승인 번호 (approvalId, 1~30자) *
            </label>
            <input
              id="input-deploy-approval-id"
              data-testid="input-deploy-approval-id"
              type="text"
              maxLength={30}
              placeholder="apv_..."
              value={approvalIdInput}
              onChange={(e) => handleApprovalIdInputChange(e.target.value)}
              style={{
                width: '100%',
                padding: '6px 10px',
                backgroundColor: 'var(--color-bg-surface)',
                border: '1px solid var(--color-border-strong)',
                borderRadius: '4px',
                color: 'var(--color-text-primary)',
                fontSize: '12px',
                fontFamily: 'var(--font-mono, monospace)',
                boxSizing: 'border-box',
              }}
            />
          </div>
          <Button
            size="sm"
            variant="secondary"
            type="submit"
            data-testid="btn-load-deployment-approval"
            disabled={loadLoading || !canApprove || !hasTarget || !approvalIdInput.trim()}
          >
            {loadLoading ? '조회 중...' : '요청 열기 (GET)'}
          </Button>
        </div>
        {!canApprove && (
          <span data-testid="deploy-load-permission-note" style={{ fontSize: '11px', color: 'var(--color-status-degraded)' }}>
            ⚠️ 승인 권한(canApprove)이 필요한 작업입니다.
          </span>
        )}
      </form>

      {/* Active Server Approval Review Card (Step 3 Vote + Step 4 Record) */}
      {activeApproval && targetMatchesApproval && (
        <div
          data-testid="deploy-approval-review-card"
          style={{
            padding: '14px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-surface)',
            border: '1px solid var(--color-border-strong)',
            display: 'flex',
            flexDirection: 'column',
            gap: '10px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
            <strong style={{ fontSize: '13px', color: 'var(--color-text-primary)' }}>
              검토 중인 배포 승인 요청: <code data-testid="deploy-approval-id-value">{activeApproval.approvalId}</code>
            </strong>
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
              <span
                data-testid="deploy-approval-vote-count"
                style={{
                  padding: '2px 8px',
                  borderRadius: '4px',
                  fontSize: '12px',
                  fontWeight: 700,
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: activeApproval.voteCount >= 2 ? '1px solid var(--color-status-online)' : '1px solid var(--color-status-degraded)',
                  color: activeApproval.voteCount >= 2 ? 'var(--color-status-online)' : 'var(--color-status-degraded)',
                }}
              >
                모인 표: {activeApproval.voteCount}{!modeUnread && ' / 2'}
              </span>
              {remaining && (
                <span
                  data-testid="deploy-approval-remaining-time"
                  style={{
                    padding: '2px 8px',
                    borderRadius: '4px',
                    fontSize: '11px',
                    fontWeight: 600,
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: remaining.expired ? '1px solid var(--color-status-offline)' : '1px solid var(--color-border-strong)',
                    color: remaining.expired ? 'var(--color-status-offline)' : 'var(--color-text-secondary)',
                  }}
                >
                  남은 시간: {remaining.label}
                </span>
              )}
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '6px', fontSize: '12px', color: 'var(--color-text-secondary)' }}>
            <div>목적 (purpose): <code>{activeApproval.purpose}</code></div>
            <div>환경 (environment): <strong data-testid="deploy-approval-env">{activeApproval.environment}</strong></div>
            <div>모델 / 버전: <code>{activeApproval.modelId}</code> / <strong>{activeApproval.version}</strong></div>
            <div>버전 ID: <code>{activeApproval.modelVersionId}</code></div>
            <div>세대 (recoveryEpoch): <code>{activeApproval.recoveryEpoch}</code></div>
            <div>만료 시각 (expiresAt): <code data-testid="deploy-approval-expires-at">{activeApproval.expiresAt}</code></div>
            <div style={{ gridColumn: '1 / -1' }}>
              내용 해시 (contentSha256): <code style={{ wordBreak: 'break-all' }}>{activeApproval.contentSha256}</code>
            </div>
            <div style={{ gridColumn: '1 / -1' }}>
              승인 다이제스트 (approvalDigest): <code data-testid="deploy-approval-digest" style={{ wordBreak: 'break-all' }}>{activeApproval.approvalDigest}</code>
            </div>
          </div>

          {/* Step 3: Distinct Approver Vote */}
          <div style={{ paddingTop: '8px', borderTop: '1px solid var(--color-border-strong)', display: 'flex', flexDirection: 'column', gap: '8px' }}>
            <div style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text-primary)' }}>
              3단계 · {modeUnread ? '승인' : '다른 승인자의 승인'} (POST /deployment-approvals/:approvalId/votes)
            </div>
            {isCurrentUserRequester && (
              <div
                role="status"
                data-testid="deploy-approval-requester-self-notice"
                style={{ fontSize: '12px', color: 'var(--color-status-degraded)' }}
              >
                ℹ️ 본인이 요청한 배포 승인입니다. {modeUnread ? '누가 승인하는지는 승인 방식을 확인한 뒤에 나옵니다.'
                  : <>요청자에게는 승인 버튼을 표시하지 않으며, 요청자와 다른 승인자 2명이 승인 번호(<code>{activeApproval.approvalId}</code>)를 열어 승인해야 합니다.</>}
              </div>
            )}
            {!isCurrentUserRequester && hasCurrentUserVoted && (
              <div
                role="status"
                data-testid="deploy-approval-voted-notice"
                style={{ fontSize: '12px', color: 'var(--color-status-online)' }}
              >
                ✔ 현재 계정의 승인 표가 서버에 기록되었습니다. ({activeApproval.voteCount}{modeUnread ? '표' : ' / 2'})
              </div>
            )}
            {showVoteButton && (
              <div style={{ display: 'flex', gap: '10px', alignItems: 'center', flexWrap: 'wrap' }}>
                <Button
                  type="button"
                  size="sm"
                  variant="primary"
                  data-testid="btn-vote-deployment-approval"
                  disabled={voteLoading || modeUnread}
                  onClick={handleVoteApproval}
                >
                  {voteLoading ? '승인 기록 중...' : '이 배포 승인하기 (POST /votes)'}
                </Button>
                <ApprovalModeHold />
                <span style={{ fontSize: '11px', color: 'var(--color-text-muted)' }}>
                  위 검토 내용의 <code>approvalDigest</code>에 대해 1표를 기록합니다.
                </span>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Step 4: Record Deployment */}
      <form
        noValidate
        onSubmit={handleRecordDeployment}
        data-testid="deploy-step4-record-form"
        style={{
          padding: '12px',
          borderRadius: '6px',
          backgroundColor: 'var(--color-bg-subtle)',
          border: '1px solid var(--color-border-strong)',
          display: 'flex',
          flexDirection: 'column',
          gap: '8px',
        }}
      >
        <div style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-text-primary)' }}>
          4단계 · 모델 배포 기록 (POST /deployments)
        </div>
        <div style={{ display: 'flex', gap: '10px', alignItems: 'center', flexWrap: 'wrap' }}>
          <Button
            size="sm"
            variant="primary"
            type="submit"
            data-testid="btn-record-deployment"
            disabled={!canRecordDeployment}
            aria-disabled={!canRecordDeployment}
            aria-describedby="deploy-conditions"
          >
            {recordLoading ? '기록 중...' : '모델 배포 기록 (POST /deployments)'}
          </Button>
          <span
            data-testid="deploy-record-only-notice"
            style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text-secondary)' }}
          >
            기록만 남기며 실제 장비에 모델을 설치하거나 실행 허가를 발행하지 않습니다.
          </span>
        </div>
        {!canApprove && (
          <span style={{ fontSize: '11px', color: 'var(--color-status-degraded)' }}>
            ⚠️ 승인 권한(canApprove)이 필요한 작업입니다.
          </span>
        )}
        {canApprove && (!activeApproval || !targetMatchesApproval) && (
          <span style={{ fontSize: '11px', color: 'var(--color-text-muted)' }}>
            2단계에서 승인 번호를 열어 {modeUnread ? '승인 완료를' : '2인 승인 완료(2 / 2)를'} 확인하면 배포 기록 버튼이 활성화됩니다.
          </span>
        )}
        {canApprove && activeApproval && targetMatchesApproval && activeApproval.voteCount < 2 && (
          <span style={{ fontSize: '11px', color: 'var(--color-status-degraded)' }}>
            {modeUnread ? `현재 모인 표는 ${activeApproval.voteCount}표입니다. 승인이 끝나야 기록할 수 있습니다.`
              : `현재 모인 표가 ${activeApproval.voteCount} / 2입니다. 요청자와 다른 2명의 승인이 모두 모여야 기록할 수 있습니다.`}
          </span>
        )}
      </form>

      {statusMessage && (
        <div
          role="status"
          data-testid="deploy-approval-status"
          style={{
            padding: '10px 14px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-online)',
            color: 'var(--color-status-online)',
            fontSize: '12px',
          }}
        >
          {statusMessage}
        </div>
      )}

      {errorMessage && (
        <div
          role="alert"
          data-testid="deploy-approval-error"
          style={{
            padding: '10px 14px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-offline)',
            color: 'var(--color-status-offline)',
            fontSize: '12px',
          }}
        >
          ❌ {errorMessage}
        </div>
      )}
    </div>
  );
};
