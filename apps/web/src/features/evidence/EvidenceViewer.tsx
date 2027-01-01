import React, { useState, useEffect } from 'react';
import { Button } from '@/shared/ui/Button';
import { apiClient, ApiError } from '@/shared/api/client';
import type { RunResultView } from '@/contracts/types';
import { endedByTimeLimit, longRunStopNotice, LongRunNotice } from '../runs/longRunObservation';
import { beforeExecutionReason } from '../runs/beforeExecution';
import { awaitsReceipt, outcomeUnknown, OUTCOME_UNKNOWN_TEXT } from '../runs/stopReceipt';
import { StopConfirmationBadge } from '../runs/StopConfirmationBadge';

export interface EvidenceViewerProps {
  runId: string;
  projectId?: string;
  onBack: () => void;
}

/**
 * UI-derived projection of output verification state based strictly on canonical RunResultView fields
 * (output.verified, state). Not a wire contract enum.
 */
export const UI_INTEGRITY_PROJECTION_STATUSES = ['PASS', 'FAIL', 'RUN_FAILED', 'UNVERIFIED'] as const;
export type UiIntegrityProjectionStatus = (typeof UI_INTEGRITY_PROJECTION_STATUSES)[number];
export type IntegrityVerificationStatus = UiIntegrityProjectionStatus;
export const INTEGRITY_VERIFICATION_STATUSES = UI_INTEGRITY_PROJECTION_STATUSES;

export function deriveIntegrityStatus(res: {
  output?: { verified?: boolean } | null;
  state?: string | null;
  evidence?: { result?: string | null; action?: string | null } | null;
}): UiIntegrityProjectionStatus | string {
  const action = res.evidence?.action || '';
  const isBeforeExecution = action.startsWith('before-execution.');
  const isContainment =
    action === 'containment.kill-switch' || action === 'containment.node-drain';
  let integrityStatus: UiIntegrityProjectionStatus | string;
  if (res.output?.verified === true) {
    integrityStatus = 'PASS';
  } else if (res.output && (res.output.verified as unknown) === false) {
    // [계약 방어]: core.schema.json에서 ResultOutputMetadata.verified는 현재 "const": true 이므로
    // 정상 백엔드 응답에서 verified === false는 도달할 수 없습니다.
    // 다만 향후 계약이 boolean으로 확장되어 서버가 무결성 실패를 200 OK로 전달하거나,
    // 프록시/모의 환경에서 명시적 false가 주입될 경우를 대비한 선제적 방어 분기입니다.
    integrityStatus = 'FAIL';
  } else if ((isBeforeExecution || isContainment) && res.state === 'cancelled') {
    // [실행 전 종료 / 운영자 격리 중단]: 서버가 cancelled로 닫은 실행은 실행 실패로 오표기하지 않음
    integrityStatus = 'UNVERIFIED';
  } else if (
    res.state === 'failed' ||
    res.evidence?.result === 'failed' ||
    res.evidence?.result === 'denied'
  ) {
    // [실행 실패/거절 분리]: 실행 자체가 실패하거나 거절된 경우, 출력물이 손상된 것이 아니라
    // 검증할 출력 산출물 대상 자체가 생성되지 않은 상태입니다.
    // 이를 '출력 무결성 검증 실패(FAIL)'로 왜곡하지 않고 정직하게 '실행 실패(RUN_FAILED)'로 분리합니다.
    integrityStatus = 'RUN_FAILED';
  } else if (res.output && (res.output.verified as unknown) !== undefined && typeof (res.output.verified as unknown) !== 'boolean') {
    // [비정형/오염 방어]: verified 필드가 boolean이 아닌 오염된 값일 경우 fail-closed UNKNOWN으로 처리
    integrityStatus = `UNKNOWN (${String((res.output as any).verified)})`;
  } else {
    integrityStatus = 'UNVERIFIED';
  }
  return integrityStatus;
}

export type OutcomeRecordDigestKind =
  | 'decision_record'
  | 'stop_receipt'
  | 'failure_record'
  | 'refusal_record';

export interface ResolvedEvidenceDigests {
  /** Committed output artifact SHA-256. Strictly absent for non-output outcomes. */
  manifestDigest?: string;
  /** Non-output digest recorded in EvidenceEnvelope.outputSha256. */
  outcomeRecordDigest?: string;
  /** Classification of outcomeRecordDigest so users never confuse it with an output artifact hash. */
  outcomeRecordDigestKind?: OutcomeRecordDigestKind;
  /** Approved input spec SHA-256. Strictly absent when policyDecisionId === 'containment:v1'. */
  specDigest?: string;
  /** Closed-target identifier digest recorded in inputSha256 when policyDecisionId === 'containment:v1'. */
  closedTargetDigest?: string;
}

const ZERO_TRACE_ID_REGEX = /^0{32}$/;

export function resolveTraceId(traceId?: string | null): {
  traceId?: string;
  traceStatus?: '추적 없음';
} {
  if (!traceId || !traceId.trim()) {
    return {};
  }
  const trimmed = traceId.trim();
  if (ZERO_TRACE_ID_REGEX.test(trimmed)) {
    return { traceId: undefined, traceStatus: '추적 없음' };
  }
  return { traceId: trimmed };
}

export function resolveEvidenceDigests(res: {
  state?: string | null;
  output?: { sha256?: string | null } | null;
  stopReceipt?: object | null;
  evidence?: {
    result?: string | null;
    action?: string | null;
    policyDecisionId?: string | null;
    inputSha256?: string | null;
    outputSha256?: string | null;
  } | null;
}): ResolvedEvidenceDigests {
  const action = res.evidence?.action || '';
  const isBeforeExecution = action.startsWith('before-execution.');
  const isContainment =
    action === 'containment.kill-switch' || action === 'containment.node-drain';
  const evidenceResult = res.evidence?.result;
  const isDenied = evidenceResult === 'denied';
  const isFailed = res.state === 'failed' || evidenceResult === 'failed';

  const isContainmentTargetOnly = res.evidence?.policyDecisionId === 'containment:v1';
  const inputDigests: Pick<ResolvedEvidenceDigests, 'specDigest' | 'closedTargetDigest'> =
    isContainmentTargetOnly
      ? {
          specDigest: undefined,
          closedTargetDigest: res.evidence?.inputSha256 || undefined,
        }
      : {
          specDigest: res.evidence?.inputSha256 || undefined,
        };

  if (isBeforeExecution || isContainment) {
    const recordHash = res.evidence?.outputSha256 || undefined;
    return {
      ...inputDigests,
      manifestDigest: undefined,
      ...(recordHash
        ? {
            outcomeRecordDigest: recordHash,
            outcomeRecordDigestKind: 'decision_record' as const,
          }
        : {}),
    };
  }

  if (isDenied || isFailed) {
    const recordHash = res.evidence?.outputSha256 || undefined;
    if (!recordHash) {
      return { ...inputDigests };
    }
    const kind: OutcomeRecordDigestKind = isDenied
      ? 'refusal_record'
      : res.stopReceipt
        ? 'stop_receipt'
        : 'failure_record';
    return {
      ...inputDigests,
      manifestDigest: undefined,
      outcomeRecordDigest: recordHash,
      outcomeRecordDigestKind: kind,
    };
  }

  const outputHash =
    res.output?.sha256 ||
    (!evidenceResult || evidenceResult === 'succeeded' ? res.evidence?.outputSha256 || undefined : undefined);
  return {
    ...inputDigests,
    manifestDigest: outputHash,
  };
}

export interface RunFailureNoticeCopy {
  headline: string;
  summary: string;
  detailPrefix: string;
  fallbackDetail: string;
}

const duringExecutionReasons = new Map([
  ['during-execution.renewal-authority-lost', '작업을 계속 실행할 권한을 잃어 서버가 갱신을 중단했습니다.'],
  ['during-execution.start-unconfirmed', '장비가 실행 시작을 접수했는지 확인할 수 없어 서버가 작업을 종료했습니다.'],
  ['during-execution.renewal-expired', '실행 갱신 기한이 지났습니다. 갱신되지 않은 원인은 확인되지 않았습니다.'],
  ['during-execution.stop-cause-unknown', '작업의 종료 원인을 확인할 수 없습니다.'],
]);

export function describeRunFailureNotice(res: {
  evidence?: { result?: string | null; action?: string | null } | null;
  outcomeUnknownEvidence?: { action?: string | null } | null;
  state?: string | null;
  longRun?: { connectionState?: string; stopCause?: string | null } | null;
  stopReceipt?: { processStarted?: boolean; exitCode?: number; reason?: string } | null;
}): RunFailureNoticeCopy {
  const action = res.evidence?.action || '';
  if (!res.stopReceipt && outcomeUnknown(res)) {
    return {
      headline: '결과 모름 · 출력 부재 (OUTCOME_UNKNOWN):',
      summary: OUTCOME_UNKNOWN_TEXT,
      detailPrefix: '기기의 결과가 아니라 서버의 결정 기록이며',
      fallbackDetail: OUTCOME_UNKNOWN_TEXT,
    };
  }
  const summary = beforeExecutionReason(action);
  if (summary) {
    return {
      headline: '실행 전 종료 · 출력 부재 (PRE_EXECUTION):',
      summary,
      detailPrefix: '노드에 보내기 전에 종료된 결정 기록이며',
      fallbackDetail: summary,
    };
  }
  if (action === 'containment.kill-switch' || action === 'containment.node-drain') {
    const label = action === 'containment.kill-switch' ? '킬 스위치' : '노드 드레인';
    const summary = `운영자 격리 조치(${label})로 중단되었습니다. 중단 시점에 실행이 이미 시작되었을 수 있으며 봉인된 출력 산출물은 없습니다.`;
    return {
      headline: '운영자 격리 중단 · 출력 부재 (CONTAINMENT):',
      summary,
      detailPrefix: '운영자 격리 중단에 대한 결정 기록이며',
      fallbackDetail: summary,
    };
  }
  const during = duringExecutionReasons.get(action);
  if (during) {
    return {
      headline: '작업 중단 · 출력 미봉인 (RUN_FAILED)',
      summary: during,
      detailPrefix: '실행 중단 기록이며',
      fallbackDetail: during,
    };
  }
  const evidenceResult = res.evidence?.result;
  if (evidenceResult === 'denied') {
    return {
      headline: '실행 거절 · 출력 부재 (RUN_FAILED / DENIED):',
      summary: '승인 거절·만료 또는 권한 상실로 작업이 실행되지 않아 검증할 출력 산출물이 생성되지 않았습니다.',
      detailPrefix: '실행 전 거절로 출력이 생성되지 않았으며',
      fallbackDetail: '실행 전 거절로 종료되어 봉인된 출력 산출물이 없습니다. 승인 이력 및 정책 결정을 확인하십시오.',
    };
  }
  if (evidenceResult === 'failed') {
    if (endedByTimeLimit(res)) {
      return {
        headline: '작업 실행 실패 · 시간 제한 (RUN_FAILED):',
        summary: '허용된 실행 시간이 끝나 장비가 작업을 멈췄습니다. 봉인된 출력 산출물은 없습니다.',
        detailPrefix: '시간 제한으로 멈춘 기록이며',
        fallbackDetail: '허용된 실행 시간이 끝나 작업이 멈췄습니다. 작업을 더 짧게 나누거나 운영자에게 실행 시간을 문의하십시오.',
      };
    }
    const started = res.stopReceipt?.processStarted === true;
    const exitCode = res.stopReceipt?.exitCode;
    if (started && exitCode === 0) {
      return {
        headline: '작업 실행 실패 · 출력 미봉인 (RUN_FAILED):',
        summary: '프로세스는 종료 코드 0으로 끝났으나 출력 검증 또는 수집 단계에서 실패하여 봉인된 산출물이 확정되지 않았습니다.',
        detailPrefix: '출력 검증 실패로 산출물이 봉인되지 않았으므로 출력 바이트 불일치 가능성을 배제할 수 없으며',
        fallbackDetail: '프로세스는 종료 코드 0으로 끝났으나 출력 검증 또는 수집 단계에서 실패했습니다. 실행 로그와 종료 영수증을 확인하십시오.',
      };
    }
    if (started && typeof exitCode === 'number' && exitCode !== 0) {
      return {
        headline: '작업 실행 실패 (RUN_FAILED):',
        summary: `프로세스가 종료 코드 ${exitCode}로 종료되어 검증할 대상 산출물이 봉인되지 않았습니다.`,
        detailPrefix: `프로세스가 종료 코드 ${exitCode}로 끝난 기록이며`,
        fallbackDetail: `프로세스가 종료 코드 ${exitCode}로 종료되었습니다. 상세 원인은 실시간 SSE 로그 및 종료 영수증을 확인하십시오.`,
      };
    }
    if (action === 'aggregate-verified-shards') {
      return {
        headline: '작업 실행 실패 · 출력 부재 (RUN_FAILED):',
        summary: '샤드 집계 단계에서 실패하여 봉인된 출력 산출물이 생성되지 않았습니다.',
        detailPrefix: '별도 실행 프로세스 없이 샤드 집계 실패로 종료된 기록이며',
        fallbackDetail: '샤드 집계 실패로 봉인된 출력 산출물이 생성되지 않았습니다. 하위 샤드 실행 상태를 확인하십시오.',
      };
    }
    return {
      headline: '작업 실행 실패 · 출력 부재 (RUN_FAILED):',
      summary: '실패 증거가 기록되었으나 실행 프로세스 종료 기록이 없거나 시작되지 않아 봉인된 출력 산출물이 생성되지 않았습니다.',
      detailPrefix: '실행 실패로 봉인된 출력이 없으며',
      fallbackDetail: '실패 증거가 기록되었으나 프로세스 종료 기록이 없습니다. 실행 이력과 로그를 확인하십시오.',
    };
  }
  return {
    headline: '작업 실행 실패 · 출력 부재 (RUN_FAILED):',
    summary: '실패한 실행으로 봉인된 출력 산출물이 없습니다.',
    detailPrefix: '실패 증거가 기록되지 않아 원인을 여기서 확인할 수 없으며',
    fallbackDetail: '실패 증거가 기록되지 않아 원인을 여기서 확인할 수 없습니다. 승인 이력, 실시간 SSE 로그 및 종료 영수증을 별도로 확인하십시오.',
  };
}

export interface EvidenceIntegrityConfigItem {
  label: string;
  icon: string;
  colorVar: string;
  bgVar: string;
  borderVar: string;
  description: string;
}

export const EVIDENCE_INTEGRITY_CONFIG = {
  PASS: {
    label: '출력 무결성 검증 통과 (PASS)',
    icon: '✓',
    colorVar: 'var(--color-brand-success)',
    bgVar: 'var(--color-bg-subtle)',
    borderVar: 'var(--color-brand-success)',
    description: '출력 산출물의 암호학적 영수증 및 체크섬 검증 통과',
  },
  FAIL: {
    label: '출력 무결성 검증 실패 (FAIL)',
    icon: '✗',
    colorVar: 'var(--color-brand-danger)',
    bgVar: 'var(--color-bg-subtle)',
    borderVar: 'var(--color-brand-danger)',
    description: '산출물 메타데이터가 존재하나 암호학적 영수증/체크섬 검증 실패',
  },
  RUN_FAILED: {
    label: '실행 실패 · 출력 부재 (RUN_FAILED)',
    icon: '✗',
    colorVar: 'var(--color-brand-danger)',
    bgVar: 'var(--color-bg-subtle)',
    borderVar: 'var(--color-brand-danger)',
    description: '실행이 성공하지 못해 결과가 없습니다',
  },
  UNVERIFIED: {
    label: '출력 무결성 미검증 (UNVERIFIED)',
    icon: '⚠️',
    colorVar: 'var(--color-status-unknown)',
    bgVar: 'var(--color-bg-subtle)',
    borderVar: 'var(--color-status-unknown)',
    description: '독립적 암호학적 대조가 수행되지 않았거나 검증 정보 부재',
  },
} as const satisfies Record<UiIntegrityProjectionStatus, EvidenceIntegrityConfigItem>;

export function getEvidenceIntegrityConfig(status: unknown): EvidenceIntegrityConfigItem {
  if (typeof status === 'string' && Object.hasOwn(EVIDENCE_INTEGRITY_CONFIG, status)) {
    return EVIDENCE_INTEGRITY_CONFIG[status as UiIntegrityProjectionStatus];
  }
  const raw = status === null || status === undefined ? '' : String(status).trim();
  return {
    label: raw ? `미확인 무결성 상태 (UNKNOWN: ${raw})` : '미확인 무결성 상태 (UNKNOWN)',
    icon: '❓',
    colorVar: 'var(--color-status-unknown)',
    bgVar: 'var(--color-bg-subtle)',
    borderVar: 'var(--color-status-unknown)',
    description: '정의되지 않은 무결성 판정 상태 (Fail-closed)',
  };
}

export interface EvidenceData {
  evidenceId: string;
  runId: string;
  projectId?: string;
  timestamp?: string;
  generatedAt?: string;
  manifestDigest?: string;
  outcomeRecordDigest?: string;
  outcomeRecordDigestKind?: OutcomeRecordDigestKind;
  evidenceResult?: string;
  evidenceAction?: string;
  traceId?: string;
  traceStatus?: '추적 없음';
  specDigest?: string;
  closedTargetDigest?: string;
  policyVersion?: string;
  integrityVerification: IntegrityVerificationStatus | string;
  policySpecifications?: {
    retention: string;
    tamperProtection: string;
  };
  retentionPolicy?: string;
  tamperCheck?: string;
  state?: string;
  allPhysicallyStopped?: boolean;
  allSucceeded?: boolean;
  immutable?: boolean;
  outputAbsentReason?: string | null;
}

export const EvidenceViewer: React.FC<EvidenceViewerProps> = ({ runId, projectId, onBack }) => {
  const [evidenceData, setEvidenceData] = useState<EvidenceData | null>(null);
  const [failureNotice, setFailureNotice] = useState<RunFailureNoticeCopy | null>(null);
  const [longRunNotice, setLongRunNotice] = useState<LongRunNotice | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [copySuccess, setCopySuccess] = useState(false);
  const [runResult, setRunResult] = useState<RunResultView | null>(null);
  const latestRead = React.useRef(0);

  // `again`: the page is open and reads once more, so what it shows stays until the answer is there.
  const fetchEvidence = React.useCallback(async (again = false) => {
    const read = ++latestRead.current;
    if (!again) setRunResult(null);
    if (!projectId || !projectId.trim()) {
      setIsLoading(false);
      setErrorMessage('프로젝트 식별자(projectId)가 제공되지 않아 증적을 조회할 수 없습니다. (위조 식별자 합성 차단)');
      return;
    }
    if (!again) {
      setIsLoading(true);
      setErrorMessage(null);
      setLongRunNotice(null);
    }
    try {
      const prjId = projectId.trim();
      const res = await apiClient<RunResultView>(`/v1/projects/${prjId}/runs/${runId}/result`);
      if (read !== latestRead.current) return;
      setRunResult(res);
      setErrorMessage(null);
      setLongRunNotice(longRunStopNotice(res));
      const integrityStatus = deriveIntegrityStatus(res);
      const digests = resolveEvidenceDigests(res);
      const trace = resolveTraceId(res.evidence?.traceId);
      const action = res.evidence?.action || '';
      const hasPreOrContainmentNotice =
        action.startsWith('before-execution.') ||
        action === 'containment.kill-switch' ||
        action === 'containment.node-drain';
      setFailureNotice(
        integrityStatus === 'RUN_FAILED' || hasPreOrContainmentNotice || (!res.stopReceipt && outcomeUnknown(res))
          ? describeRunFailureNotice(res)
          : null
      );

      const data: EvidenceData = {
        evidenceId: res.evidence?.evidenceId || '미발급 (출력 미봉인)',
        runId,
        projectId: prjId,
        manifestDigest: digests.manifestDigest,
        outcomeRecordDigest: digests.outcomeRecordDigest,
        outcomeRecordDigestKind: digests.outcomeRecordDigestKind,
        evidenceResult: res.evidence?.result || undefined,
        evidenceAction: res.evidence?.action || undefined,
        traceId: trace.traceId,
        traceStatus: trace.traceStatus,
        specDigest: digests.specDigest,
        closedTargetDigest: digests.closedTargetDigest,
        policyVersion: res.evidence ? 'immutable-envelope:v1alpha1' : undefined,
        state: res.state,
        allPhysicallyStopped: res.stopReceipt ? Boolean(res.stopReceipt.processStarted && res.stopReceipt.exitCode !== undefined) : undefined,
        allSucceeded: res.state === 'succeeded',
        generatedAt: res.completedAt || res.stopReceipt?.finishedAt || res.evidence?.timestamp || undefined,
        immutable: res.sealed,
        integrityVerification: integrityStatus,
        outputAbsentReason: res.outputAbsentReason || null,
        policySpecifications: {
          retention: '1_YEAR_PINNED (ADR-012)',
          tamperProtection: 'IMMUTABLE_STORAGE_APPEND_ONLY',
        },
        retentionPolicy: '1_YEAR_PINNED (ADR-012)',
        tamperCheck: 'IMMUTABLE_STORAGE_APPEND_ONLY',
      };
      setEvidenceData(data);
    } catch (err: any) {
      if (read !== latestRead.current) return;
      console.warn('Evidence load failed:', err);
      if (again && !(err instanceof ApiError && [401, 403, 404].includes(err.problem.status))) {
        setErrorMessage('마지막으로 읽은 값이며 지금은 확인하지 못했습니다. 잠시 후 다시 확인합니다.');
        return;
      }
      setRunResult(null);
      // Surface actual backend error; never synthesize fake PASS or mock data on failure
      setEvidenceData(null);
      setFailureNotice(null);
      setErrorMessage(`증거 패키지 로드 실패: ${err?.message || '백엔드 응답을 불러올 수 없습니다.'}`);
    } finally {
      if (read === latestRead.current) setIsLoading(false);
    }
  }, [runId, projectId]);

  useEffect(() => {
    fetchEvidence();
    return () => { latestRead.current += 1; };
  }, [fetchEvidence]);

  // The Node's stop receipt follows the end of the Run, so the page reads again until nothing more can arrive.
  const resultOpen = !!runResult && awaitsReceipt(runResult);
  useEffect(() => {
    if (!resultOpen) return;
    let reading = false;
    const interval = setInterval(async () => {
      if (reading) return;
      reading = true;
      await fetchEvidence(true);
      reading = false;
    }, 5000);
    return () => clearInterval(interval);
  }, [resultOpen, fetchEvidence]);

  const displayId = evidenceData?.evidenceId || '미발급 (미봉인)';

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: '16px', marginBottom: '24px' }}>
        <Button variant="ghost" size="sm" onClick={onBack}>
          ← 이전으로 돌아가기
        </Button>
        <h2 style={{ fontSize: '1.25rem', fontWeight: 600 }}>
          불변 증거 (Evidence) 패키지: <code>{displayId}</code>
        </h2>
        {isLoading && (
          <span style={{ fontSize: '0.8125rem', color: 'var(--color-text-secondary)' }}>
            증거 패키지 동기화 중...
          </span>
        )}
      </div>

      {errorMessage && (
        <div
          role="alert"
          data-testid="evidence-error-alert"
          style={{
            padding: '16px 20px',
            marginBottom: '20px',
            backgroundColor: 'var(--color-risk-l3-bg)',
            border: '1px solid var(--color-risk-l3-border)',
            borderRadius: 'var(--radius-md)',
            color: 'var(--color-risk-l3-text)',
            fontSize: '0.875rem',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <div>
            <strong>증거 패키지 동기화 오류</strong>
            <p style={{ marginTop: '4px', marginBottom: 0, opacity: 0.9 }}>{errorMessage}</p>
          </div>
          <Button variant="secondary" size="sm" onClick={() => fetchEvidence()}>
            재시도
          </Button>
        </div>
      )}

      {evidenceData && (
        <div
          style={{
            padding: '24px',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: 'var(--radius-lg)',
            border: '1px solid var(--color-border-subtle)',
            boxShadow: 'var(--shadow-sm)',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
              <span style={{ fontSize: '0.75rem', fontWeight: 600, color: 'var(--color-text-secondary)', marginRight: '4px' }}>
                동적 무결성 판정:
              </span>
              {/* Dynamic Per-Run Verification Result */}
              {(() => {
                const config = getEvidenceIntegrityConfig(evidenceData.integrityVerification);
                const testIdMap: Record<IntegrityVerificationStatus, string> = {
                  PASS: 'evidence-status-pass',
                  FAIL: 'evidence-status-fail',
                  RUN_FAILED: 'evidence-status-run-failed',
                  UNVERIFIED: 'evidence-status-unverified',
                };
                const testId = (typeof evidenceData.integrityVerification === 'string' && Object.hasOwn(testIdMap, evidenceData.integrityVerification))
                  ? testIdMap[evidenceData.integrityVerification as IntegrityVerificationStatus]
                  : 'evidence-status-unknown';
                const badgeLabel =
                  evidenceData.evidenceAction?.startsWith('before-execution.')
                    ? '실행 전 종료 · 출력 부재 (PRE_EXECUTION)'
                    : evidenceData.evidenceAction === 'containment.kill-switch' ||
                        evidenceData.evidenceAction === 'containment.node-drain'
                      ? '운영자 격리 중단 · 출력 부재 (CONTAINMENT)'
                      : config.label;
                return (
                  <span
                    data-testid={testId}
                    style={{
                      padding: '4px 10px',
                      borderRadius: 'var(--radius-sm)',
                      fontSize: '0.75rem',
                      fontWeight: 700,
                      backgroundColor: config.bgVar,
                      color: config.colorVar,
                      border: `1px solid ${config.borderVar}`,
                    }}
                  >
                    {config.icon} {badgeLabel}
                  </span>
                );
              })()}
              {evidenceData.immutable && (
                <span
                  data-testid="evidence-status-sealed"
                  style={{
                    padding: '4px 10px',
                    borderRadius: 'var(--radius-sm)',
                    fontSize: '0.75rem',
                    fontWeight: 600,
                    backgroundColor: 'var(--color-bg-subtle)',
                    color: 'var(--color-brand-primary)',
                    border: '1px solid var(--color-brand-primary)',
                  }}
                >
                  🔒 불변 봉인 (SEALED)
                </span>
              )}
              <StopConfirmationBadge result={runResult} testId="evidence-stop-confirmation" />
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              {copySuccess && (
                <span role="status" data-testid="copy-evidence-success" style={{ fontSize: '0.75rem', color: 'var(--color-brand-success)' }}>
                  ✓ 클립보드에 복사되었습니다
                </span>
              )}
              <Button
                variant="secondary"
                size="sm"
                data-testid="copy-evidence-json-btn"
                onClick={() => {
                  navigator.clipboard.writeText(JSON.stringify(evidenceData, null, 2));
                  setCopySuccess(true);
                  setTimeout(() => setCopySuccess(false), 2500);
                }}
              >
                Evidence JSON 복사
              </Button>
            </div>
          </div>

          {longRunNotice && (
            <div
              role={longRunNotice.kind === 'error' ? 'alert' : 'status'}
              data-testid="evidence-long-run-notice"
            >
              {longRunNotice.text}
            </div>
          )}

          {/* Run Failed / Denied explanation banner: Grounded strictly in server-reported evidence and stopReceipt */}
          {evidenceData.integrityVerification === 'RUN_FAILED' && (
            <div
              role="status"
              data-testid="evidence-run-failed-notice"
              style={{
                marginBottom: '16px',
                padding: '10px 14px',
                backgroundColor: 'var(--color-risk-l3-bg)',
                borderRadius: 'var(--radius-sm)',
                border: '1px solid var(--color-risk-l3-border)',
                fontSize: '0.8125rem',
                color: 'var(--color-risk-l3-text)',
              }}
            >
              <div>
                <p style={{ margin: '0 0 6px 0' }}>
                  ℹ️ <strong>{failureNotice?.headline || '작업 실행 실패 · 출력 부재 (RUN_FAILED):'}</strong>{' '}
                  {failureNotice?.summary || '실패한 실행으로 봉인된 출력 산출물이 없습니다.'}
                </p>
                <p style={{ margin: 0, fontSize: '0.75rem', opacity: 0.9 }}>
                  {evidenceData.outcomeRecordDigest ? (
                    <>
                      👉 <strong>기록 해시 안내 (출력 해시 아님):</strong>{' '}
                      {failureNotice?.detailPrefix || '실패 증거가 기록되지 않아 원인을 여기서 확인할 수 없으며'}, 아래{' '}
                      <code>outcomeRecordDigest</code>는{' '}
                      <strong>
                        {evidenceData.outcomeRecordDigestKind === 'decision_record'
                          ? '결정 기록 해시'
                          : evidenceData.outcomeRecordDigestKind === 'refusal_record'
                            ? '거절 결정 기록 해시'
                            : evidenceData.outcomeRecordDigestKind === 'stop_receipt'
                              ? '노드 정지 영수증 해시'
                              : '실패 기록 해시'}
                      </strong>
                      로서 <strong>출력 산출물 해시(manifestDigest)가 아닙니다</strong>:{' '}
                      <code data-testid="evidence-outcome-record-digest">{evidenceData.outcomeRecordDigest}</code>
                    </>
                  ) : (
                    <>
                      👉 <strong>상태 안내:</strong>{' '}
                      {failureNotice?.fallbackDetail ||
                        '실패 증거가 기록되지 않아 원인을 여기서 확인할 수 없습니다. 승인 이력, 실시간 SSE 로그 및 종료 영수증을 별도로 확인하십시오.'}
                    </>
                  )}
                </p>
              </div>
            </div>
          )}

          {/* Cryptographic Tampering / Verification FAIL banner */}
          {evidenceData.integrityVerification === 'FAIL' && (
            <div
              role="alert"
              data-testid="evidence-failed-notice"
              style={{
                marginBottom: '16px',
                padding: '10px 14px',
                backgroundColor: 'var(--color-risk-l3-bg)',
                borderRadius: 'var(--radius-sm)',
                border: '1px solid var(--color-risk-l3-border)',
                fontSize: '0.8125rem',
                color: 'var(--color-risk-l3-text)',
              }}
            >
              <div>
                <p style={{ margin: '0 0 6px 0' }}>
                  🚨 <strong>출력 무결성 검증 실패 (FAIL):</strong> 산출물 메타데이터가 존재하나 암호학적 영수증 또는 체크섬 검증에 실패했습니다.
                </p>
                <p style={{ margin: 0, fontSize: '0.75rem', opacity: 0.9 }}>
                  👉 <strong>보안 경고:</strong> 저장된 산출물 바이트의 위조 또는 전송 중 변조 가능성이 있습니다. 해당 산출물의 다운로드 및 후속 사용을 즉각 중단하십시오.
                </p>
              </div>
            </div>
          )}

          {/* Unverified explanation banner when sealed & hash exist but verified is not true */}
          {evidenceData.integrityVerification === 'UNVERIFIED' && (
            <div
              data-testid="evidence-unverified-notice"
              style={{
                marginBottom: '16px',
                padding: '10px 14px',
                backgroundColor: 'var(--color-bg-subtle)',
                borderRadius: 'var(--radius-sm)',
                border: '1px solid var(--color-status-unknown)',
                fontSize: '0.8125rem',
                color: 'var(--color-status-unknown)',
              }}
            >
              {evidenceData.manifestDigest && evidenceData.immutable ? (
                <div>
                  <p style={{ margin: '0 0 6px 0' }}>
                    ℹ️ <strong>봉인 및 해시 계산 완료 (SEALED):</strong> 출력 해시(SHA-256)가 계산되고 실행이 봉인되었으나, 독립적 암호학적 대조(verified)가 수행되지 않아 <strong>미검증 (UNVERIFIED)</strong> 상태로 표기됩니다. (해시 존재 ≠ 무결성 검증 통과)
                  </p>
                  <p style={{ margin: 0, fontSize: '0.75rem', opacity: 0.9 }}>
                    👉 <strong>권장 조치:</strong> 산출물 원본의 무결성을 확인하려면 산출물 다운로드 시 WebCrypto 전송 대조를 수행하거나, 노드 완료 영수증(NodeStopReceipt)의 불변 다이제스트를 대조하십시오.
                  </p>
                </div>
              ) : (
                <div>
                  <p style={{ margin: '0 0 6px 0' }}>
                    {failureNotice ? (
                      <>
                        ℹ️ <strong>{failureNotice.headline}</strong> {failureNotice.summary}
                      </>
                    ) : evidenceData.state === 'cancelled' ? (
                      <>
                        ⚠️ <strong>실행 취소 · 출력 부재 (CANCELLED):</strong> {evidenceData.outputAbsentReason ? `${evidenceData.outputAbsentReason} · ` : ''}실행이 취소로 끝나 출력 산출물이 없습니다.
                      </>
                    ) : (
                      <>
                        ⚠️ <strong>출력 검증 정보 부재:</strong> {evidenceData.outputAbsentReason ? `${evidenceData.outputAbsentReason} · ` : ''}출력 검증 정보가 확인되지 않아 <strong>미검증 (UNVERIFIED)</strong> 상태로 유지됩니다.
                      </>
                    )}
                  </p>
                  <p style={{ margin: 0, fontSize: '0.75rem', opacity: 0.9 }}>
                    {failureNotice && evidenceData.outcomeRecordDigest ? (
                      <>
                        👉 <strong>기록 해시 안내 (출력·정지 영수증 해시 아님):</strong>{' '}
                        {failureNotice.detailPrefix}, 아래 <code>outcomeRecordDigest</code>는{' '}
                        <strong>결정 기록 해시</strong>로서{' '}
                        <strong>출력 산출물 해시(manifestDigest)나 정지 영수증 해시가 아닙니다</strong>:{' '}
                        <code data-testid="evidence-outcome-record-digest">{evidenceData.outcomeRecordDigest}</code>
                      </>
                    ) : failureNotice ? (
                      <>
                        👉 <strong>상태 안내:</strong> {failureNotice.fallbackDetail}
                      </>
                    ) : evidenceData.state === 'cancelled' ? (
                      <>
                        👉 <strong>상태 안내:</strong> 취소로 종료된 실행이므로 출력 산출물이나 완료 증거가 생성되지 않았습니다.
                      </>
                    ) : (
                      <>
                        👉 <strong>권장 조치:</strong> 실행이 진행 중이거나 산출물 커밋 전일 수 있습니다. 실행 완료 후 다시 조회하거나 결과 뷰(/result) 동기화 상태를 확인하십시오.
                      </>
                    )}
                  </p>
                </div>
              )}
            </div>
          )}


          {/* Static System Architecture Policy Specifications (Design Requirements, Not Per-Run Dynamic Tests) */}
          <div
            style={{
              marginBottom: '20px',
              padding: '10px 14px',
              backgroundColor: 'var(--color-bg-canvas)',
              borderRadius: 'var(--radius-sm)',
              border: '1px dashed var(--color-border-subtle)',
              display: 'flex',
              gap: '16px',
              flexWrap: 'wrap',
              alignItems: 'center',
              fontSize: '0.75rem',
              color: 'var(--color-text-secondary)',
            }}
          >
            <span style={{ fontWeight: 600, color: 'var(--color-text-muted)' }}>
              [시스템 정책 사양]
            </span>
            <span title="시스템에 사전 구성된 정적 보존 정책 규격입니다">
              정책 규격: 1년 보존 Pin (ADR-012)
            </span>
            <span title="시스템에 사전 구성된 정적 불변 저장 설계 규격입니다">
              설계 규격: 불변 단일 봉인
            </span>
          </div>

          <pre
            style={{
              padding: '16px',
              backgroundColor: 'var(--color-bg-canvas)',
              color: 'var(--color-text-primary)',
              borderRadius: 'var(--radius-md)',
              fontFamily: 'monospace',
              fontSize: '0.8125rem',
              lineHeight: 1.5,
              border: '1px solid var(--color-border-strong)',
              overflowX: 'auto',
            }}
          >
            {JSON.stringify(evidenceData, null, 2)}
          </pre>
        </div>
      )}
    </div>
  );
};
