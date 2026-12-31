import React from 'react';
import type { RunResultView } from '@/contracts/types';
import { OUTCOME_UNKNOWN_TEXT, stopConfirmation } from './stopReceipt';

const COLOR = {
  confirming: 'var(--color-status-degraded)',
  confirmed: 'var(--color-status-online)',
  unknown: 'var(--color-status-offline)',
};

/** Shown beside the state of a finished Run: "cancelled" is the server's record, not the Node's stop. */
export const StopConfirmationBadge: React.FC<{ result: RunResultView | null; testId: string }> = ({ result, testId }) => {
  const stop = result && stopConfirmation(result);
  // A success is recorded only from the receipt, so there is nothing to tell apart.
  if (!stop || result.state === 'succeeded') return null;
  return (
    <span role="status" data-testid={testId} data-state={stop.state} style={{
      fontSize: '0.75rem', padding: '2px 8px', borderRadius: '12px', fontWeight: 600,
      backgroundColor: 'var(--color-bg-subtle)', color: COLOR[stop.state], border: `1px solid ${COLOR[stop.state]}`,
    }}>
      {stop.text}
    </span>
  );
};

export const StopConfirmationNote: React.FC<{ result: RunResultView | null; testId: string }> = ({ result, testId }) => {
  const stop = result && stopConfirmation(result);
  if (!stop || stop.state === 'confirmed') return null;
  return (
    <p data-testid={testId} style={{ fontSize: '0.8125rem', margin: '4px 0' }}>
      {stop.state === 'unknown' ? OUTCOME_UNKNOWN_TEXT
        : '서버 기록은 끝났지만 기기가 실제로 멈췄는지는 아직 확인되지 않았습니다. 기기의 정지 영수증을 기다립니다.'}
    </p>
  );
};
