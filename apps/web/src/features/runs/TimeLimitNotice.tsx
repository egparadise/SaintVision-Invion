import React from 'react';

/** For a Run that the server reports as ended by its time limit (see endedByTimeLimit). */
export const TimeLimitNotice: React.FC<{ testId: string }> = ({ testId }) => (
  <p role="alert" data-testid={testId} style={{ margin: '6px 0 0', color: 'var(--color-status-offline)' }}>
    실패 이유: 시간 제한. 허용된 실행 시간이 끝나 장비가 작업을 멈췄습니다.
  </p>
);
