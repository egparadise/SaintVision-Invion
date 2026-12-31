import { useEffect, useRef, useState } from 'react';
import type { ModelCommitObservation } from '@/contracts/types';
import type { ModelLineageTraceResponse } from '@/contracts/model-lineage-trace-response';
import { ApiError } from '@/shared/api/client';
import { fetchModelCommitment } from '@/shared/api/modelCommitmentObservation';
import { fetchModelLineage } from '@/shared/api/modelRegistryObservation';
import { readProblem } from './useProjectList';

export interface VersionConditions {
  /** checking: the button waits. unread: the server still decides, and the screen says it does not know. */
  state: 'idle' | 'checking' | 'read' | 'unread';
  stage: string;
  contentSha256: string;
  releaseMissing: string[];
  releaseUnknown: string[];
  declared: { licensePolicy: string; classification: string } | null;
}

const EVIDENCE: Record<string, string> = {
  dataset_version: '학습에 쓴 데이터 버전이 연결되어 있지 않습니다. 버전을 등록할 때만 연결할 수 있습니다.',
  code_commit: '완료된 Git 게시 기록이 연결되어 있지 않습니다. 버전을 등록할 때만 연결할 수 있습니다.',
  eval_run: '통과한 평가가 연결되어 있지 않습니다. 버전을 등록할 때만 연결할 수 있습니다.',
  approval: '이 버전을 만든 실행의 승인과 확정된 결과가 없습니다.',
};
const NO_COMMITMENT = '저장 모델이 확정되지 않았습니다. 데이터셋 · 저장 모델 확정 탭에서 확정하세요.';
const NO_PIN = '보존 고정이 없습니다. 보존 고정 탭에서 기한을 정하세요.';

const IDLE: VersionConditions = { state: 'idle', stage: '', contentSha256: '', releaseMissing: [], releaseUnknown: [], declared: null };

function judge(trace: ModelLineageTraceResponse, commitment: ModelCommitObservation | null | string): VersionConditions {
  // Older servers do not send the pin; absent is not the same as "no pin".
  const pin = (trace as { retentionPinnedUntil?: string | null }).retentionPinnedUntil;
  return {
    state: 'read',
    stage: trace.stage,
    contentSha256: trace.contentSha256,
    releaseMissing: [
      ...trace.missing.map((kind: string) => EVIDENCE[kind] ?? `서버가 요구하는 근거(${kind})가 없습니다.`),
      ...(commitment === null ? [NO_COMMITMENT] : []),
      ...(pin === null ? [NO_PIN] : []),
    ],
    releaseUnknown: [
      ...(typeof commitment === 'string' ? [`저장 모델 확정 여부를 확인하지 못했습니다. ${commitment}`] : []),
      ...(pin === undefined ? ['보존 고정이 되었는지는 여기서 확인할 수 없습니다.'] : []),
    ],
    declared: commitment && typeof commitment === 'object'
      ? { licensePolicy: commitment.licensePolicy, classification: commitment.classification } : null,
  };
}

/** Reads what the server records about one version, so a refusal is shown before the button instead of after it. */
export function useVersionConditions(
  projectId: string, modelId: string, version: string, view: string, revision: unknown,
): VersionConditions {
  const target = view && projectId && modelId && version ? JSON.stringify([projectId, modelId, version]) : '';
  const [read, setRead] = useState<{ target: string; value: VersionConditions } | null>(null);
  const lastTarget = useRef('');
  useEffect(() => {
    // Identifiers can be typed, so only a changed target waits; opening a tab reads at once.
    const wait = !!lastTarget.current && lastTarget.current !== target;
    lastTarget.current = target;
    if (!target) return;
    const control = new AbortController();
    const load = async () => {
      const [trace, commitment] = await Promise.allSettled([
        fetchModelLineage(projectId, modelId, version, control.signal),
        fetchModelCommitment(projectId, modelId, version, control.signal),
      ]);
      if (control.signal.aborted) return;
      if (trace.status === 'rejected') {
        setRead({ target, value: { ...IDLE, state: 'unread', releaseUnknown: [readProblem(trace.reason)] } });
        return;
      }
      const absent = commitment.status === 'rejected' && commitment.reason instanceof ApiError &&
        commitment.reason.problem.status === 404;
      setRead({
        target,
        value: judge(trace.value, commitment.status === 'fulfilled'
          ? commitment.value : absent ? null : readProblem(commitment.reason)),
      });
    };
    const timer = wait ? setTimeout(() => void load(), 300) : undefined;
    if (!wait) void load();
    return () => {
      clearTimeout(timer);
      control.abort();
    };
  }, [target, projectId, modelId, version, view, revision]);
  if (!target) return IDLE;
  return read?.target === target ? read.value : { ...IDLE, state: 'checking' };
}

/** What differs from the values fixed when the stored model was committed; the server compares them exactly. */
export function declarationMismatch(
  conditions: VersionConditions, licensePolicy: string, classification: string,
): string[] {
  const { declared } = conditions;
  if (!declared) return [];
  return [
    ...(declared.licensePolicy !== licensePolicy.trim()
      ? [`라이선스 정책이 확정할 때 적은 값(${declared.licensePolicy})과 다릅니다.`] : []),
    ...(declared.classification !== classification
      ? [`배포 분류가 확정할 때 적은 값(${declared.classification})과 다릅니다.`] : []),
  ];
}
