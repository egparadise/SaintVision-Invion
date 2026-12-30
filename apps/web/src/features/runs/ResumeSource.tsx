import { useEffect, useState } from 'react';
import { fetchAttemptSource } from '@/shared/api/workspaceResume';
import type { WorkspaceLiveCheckpoint } from '../../../../../packages/contracts-ts/src';

/** Only what the server measured; anything else is told as an ordinary failure. */
const MEASURED: Record<string, string> = {
  no_checkpoint: '서버가 확정한 저장점이 없어 이 실행은 이어서 실행할 수 없습니다.',
  checkpoint_unusable: '저장점은 있지만 서버가 내용을 확인하지 못해 이 실행은 이어서 실행할 수 없습니다.',
};

/** From which saved files a stopped Run can go on, or why it cannot. */
export function ResumeSource({ projectId, runId, state, attempt, version }: {
  projectId: string; runId: string; state: string; attempt?: number; version?: number;
}) {
  const [found, setFound] = useState<{ checkpoint?: WorkspaceLiveCheckpoint; reason?: string } | null>(null);
  const asked = state === 'recovering' || state === 'failed';
  useEffect(() => {
    setFound(null);
    if (!asked || !attempt || !version) return;
    let active = true;
    // Without an answer nothing is claimed: a Run that is not a workspace execution has no such record.
    fetchAttemptSource({ projectId, runId, runVersion: version, sourceAttempt: attempt })
      .then((source) => { if (active) setFound({ checkpoint: source.liveCheckpoint, reason: source.resumeUnavailable }); }, () => undefined);
    return () => { active = false; };
  }, [projectId, runId, asked, state, attempt, version]);
  if (!asked || !found) return null;
  if (state === 'failed') {
    return <p role="status" data-testid="resume-unavailable">
      {(found.reason && MEASURED[found.reason]) || '실패로 끝난 실행이라 이어서 실행할 수 없습니다.'} 새 실행을 시작하세요.
    </p>;
  }
  if (!found.checkpoint) return null;
  return <p role="status" data-testid="resume-live-checkpoint">
    서버가 마지막으로 확정한 {found.checkpoint.sequence}번 저장점부터 이어서 실행합니다.
    멈추기 직전에 서버가 가져오지 못한 저장은 포함되지 않습니다.
  </p>;
}
