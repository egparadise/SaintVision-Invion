import type { NodeStopReceiptView, ResultStopReceipt, RunResultView } from '@/contracts/types';
import { apiClient, ApiError } from '@/shared/api/client';
import { problemText } from '@/shared/api/problemText';

const REASONS: Record<string, string> = {
  exited: '프로세스가 끝남',
  timeout: '시간 제한',
  cancelled: '취소',
  recovered: '복구 과정에서 정리됨 (종료 원인 미확인)',
  not_started: '시작하기 전에 끝남',
};

/** In a renewable run "timeout" can also mean that renewal expired, so it is not called the time limit. */
export function stopReasonText(reason: string, renewable = false): string {
  if (renewable && reason === 'timeout') return '시간 제한 또는 실행 갱신 만료';
  return Object.hasOwn(REASONS, reason) ? REASONS[reason]! : `알 수 없는 이유 (${reason})`;
}

export function stopReceiptText(receipt: ResultStopReceipt, renewable = false): string {
  return `프로세스 ${receipt.processStarted ? '시작됨' : '시작되지 않음'} · 멈춘 이유: ${stopReasonText(receipt.reason, renewable)}`;
}

/** One wording for every screen that shows how a finished Run ended. */
export function finishedRunText(result: RunResultView): string {
  const ended = result.stopReceipt
    ? `종료 코드 ${result.stopReceipt.exitCode} · ${stopReceiptText(result.stopReceipt, !!result.longRun)}`
    : result.commandId ? '종료 코드 미확인 · 정지 영수증 없음'
    : result.resourceReleasePending ? '아직 반환되지 않은 자원이 있음' : '기기로 보내기 전에 끝나 정지 영수증이 없음';
  return result.output ? ended : `${ended} · 결과 파일 없음`;
}

const FINISHED = ['succeeded', 'failed', 'cancelled'];

/** The Node was revoked while this work was open, so its receipt cannot come any more. */
export const OUTCOME_UNKNOWN = 'node-revoked.outcome-unknown.may-have-completed';
export const OUTCOME_UNKNOWN_TEXT = '기기의 인증서가 회수되어 결과를 알 수 없습니다. 실제로는 끝났을 수 있으며, 자동으로 다시 실행하지 않습니다.';

interface Recorded { action?: string | null }

/**
 * Only what the server recorded counts. A Run that was already closed keeps its first evidence; the server then
 * gives the later record apart, as `outcomeUnknownEvidence`.
 */
export function outcomeUnknown(result: { evidence?: Recorded | null; outcomeUnknownEvidence?: Recorded | null }): boolean {
  return result.evidence?.action === OUTCOME_UNKNOWN || result.outcomeUnknownEvidence?.action === OUTCOME_UNKNOWN;
}

export interface StopConfirmation {
  state: 'confirming' | 'confirmed' | 'unknown';
  text: string;
}

/**
 * The server closes a Run in its records first; the Node's receipt that the process stopped comes later.
 * Null: the Run is still open, or nothing was sent to a Node.
 */
export function stopConfirmation(result: RunResultView): StopConfirmation | null {
  if (!FINISHED.includes(result.state)) return null;
  if (result.stopReceipt) {
    return { state: 'confirmed', text: result.stopReceipt.processStarted ? '정지 확인됨' : '시작되지 않음 확인됨' };
  }
  if (outcomeUnknown(result)) return { state: 'unknown', text: '정지 확인 못 함' };
  // A parent of shards has no command of its own; the resources its shards hold are what is left to stop.
  if (result.commandId || result.resourceReleasePending) return { state: 'confirming', text: '정지 확인 중' };
  return null;
}

/** Whether a later read can still say something new about this Run. */
export function awaitsReceipt(result: RunResultView): boolean {
  return !FINISHED.includes(result.state) || stopConfirmation(result)?.state === 'confirming';
}

/** The receipt window shows the Run's receipt together with what the same result says about that Run. */
export function receiptOfResult(result: RunResultView): NodeStopReceiptView | null {
  const receipt = result.stopReceipt;
  if (!receipt) return null;
  return {
    runId: result.runId,
    nodeId: result.nodeId ?? '',
    commandId: result.commandId ?? '',
    // A Node writes this receipt only after it saw the process stopped, or never started it.
    physicallyStopped: true,
    resourceReclaimed: result.resourceReleasePending === false,
    verified: result.output?.verified === true,
    stoppedAt: receipt.finishedAt,
    ...(result.output && { output: { sha256: result.output.sha256, sizeBytes: result.output.sizeBytes } }),
    ...receipt,
  };
}

/** "No receipt" is said only when the server answered so; a read that failed says why it failed. */
export async function readStopReceipt(
  projectId: string | null | undefined, runId: string,
): Promise<{ receipt: NodeStopReceiptView | null; error?: undefined } | { receipt?: undefined; error: string; status?: number }> {
  if (!projectId) return { error: '실행의 프로젝트를 확인하지 못했습니다.' };
  try {
    const result = await apiClient<RunResultView>(
      `/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/result`);
    return { receipt: receiptOfResult(result) };
  } catch (error) {
    if (!(error instanceof ApiError)) return { error: '서버의 응답을 받지 못했습니다. 연결을 확인한 뒤 다시 시도하세요.' };
    return { error: problemText(error.problem), status: error.problem.status };
  }
}
