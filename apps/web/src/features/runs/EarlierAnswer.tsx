import React from 'react';

/** What stays on screen after a failed read is an earlier answer, and says so. */
export const EarlierAnswer: React.FC<{ testId: string; what: string; readAt: Date | null }> = ({ testId, what, readAt }) => (
  <p role="status" data-testid={testId} style={{ margin: '0 0 12px', color: 'var(--color-status-degraded)' }}>
    아래 {what} 내용은 이전에 읽은 값이며 지금 값과 다를 수 있습니다. 읽은 시각: {readAt ? readAt.toLocaleString('ko-KR') : '미확인'}
  </p>
);
