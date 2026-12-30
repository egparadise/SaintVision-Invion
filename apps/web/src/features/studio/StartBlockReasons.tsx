import React from 'react';

/** Why the server refuses start/prepare now. The code stays visible so an operator can look it up. */
const REASONS: Record<string, string> = {
  execution_stopped: '운영자가 새 실행을 멈춰 두었습니다.',
  workspace_not_ready: '작업 공간이 아직 준비되지 않았습니다.',
  node_not_in_project: '실행할 장비가 이 프로젝트에 배정되지 않았습니다.',
  node_unavailable: '실행할 장비가 지금 응답하지 않습니다.',
  node_draining: '운영자가 실행할 장비를 비우고 있습니다.',
  result_storage_unavailable: '결과를 저장할 곳을 쓸 수 없습니다.',
  resource_ceiling_reached: '프로젝트에 허용된 자원을 모두 쓰고 있습니다.',
  long_runs_unsupported: '실행할 장비가 긴 작업을 지원하지 않습니다.',
  long_runs_closed: '운영자가 새 긴 작업 시작을 차단했습니다.',
  short_profile_timeout_exceeded:
    '실행 설정의 작업 시간이 짧은 작업에 허용된 최대 시간보다 깁니다. 운영자가 실행 설정을 고쳐야 합니다.',
};

function describeStartBlock(code: string): string {
  const known = Object.prototype.hasOwnProperty.call(REASONS, code) ? REASONS[code] : undefined;
  return `${known ?? '서버가 알린 이유를 이 화면이 설명하지 못합니다. 운영자에게 아래 값을 알려 주세요.'} (${code})`;
}

export const StartBlockReasons: React.FC<{ codes: string[] }> = ({ codes }) => (codes.length === 0
  ? <> 서버가 이유를 알리지 않았습니다. 운영자에게 확인하세요.</>
  : (
    <ul style={{ margin: '4px 0 0', paddingLeft: '18px' }}>
      {codes.map((code) => <li key={code}>{describeStartBlock(code)}</li>)}
    </ul>
  ));
