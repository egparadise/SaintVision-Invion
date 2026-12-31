import type { VersionConditions } from './releaseConditions';

export function ConditionNotice({ conditions, missing, done = '', action, testId, id }: {
  conditions: VersionConditions; missing: string[]; done?: string; action: string; testId: string; id: string;
}) {
  if (conditions.state === 'idle') return null;
  if (done) return <p id={id} role="status" data-testid={`${testId}-done`}>{done}</p>;
  return (
    <div id={id} role="status">
      {conditions.state === 'checking' && <p>{action}에 필요한 조건을 확인하는 중입니다.</p>}
      {missing.length > 0 && (
        <div data-testid={testId}>
          <strong>아직 {action}할 수 없습니다. 빠진 조건:</strong>
          <ul>{missing.map((item) => <li key={item}>{item}</li>)}</ul>
        </div>
      )}
      {conditions.state === 'unread' && (
        <p data-testid={`${testId}-unread`}>
          조건을 확인하지 못했습니다. {conditions.releaseUnknown.join(' ')} 누르면 서버가 다시 확인하고 모자라면 거절합니다.
        </p>
      )}
      {conditions.state === 'read' && missing.length === 0 && (
        <p data-testid={`${testId}-none`}>확인한 조건 가운데 빠진 것이 없습니다. 최종 판단은 서버가 합니다.</p>
      )}
      {conditions.state === 'read' && conditions.releaseUnknown.length > 0 && conditions.stage !== 'released' && (
        <p data-testid={`${testId}-unknown`}>{conditions.releaseUnknown.join(' ')}</p>
      )}
    </div>
  );
}
