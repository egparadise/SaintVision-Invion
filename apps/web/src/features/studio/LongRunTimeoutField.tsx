import React from 'react';
import { parseLongRunTimeout, type LongRunTimeoutLimits } from '../runs/longRunObservation';

export const LongRunTimeoutField: React.FC<{
  id: string;
  value: string;
  onChange: (value: string) => void;
  limits?: LongRunTimeoutLimits;
}> = ({ id, value, onChange, limits }) => {
  const parsed = limits ? parseLongRunTimeout(value, limits) : null;
  const error = parsed && !parsed.ok ? parsed.error : null;
  return (
  <div style={{ marginTop: '12px' }}>
    <label htmlFor={id} style={{ display: 'block', fontSize: '0.8125rem', fontWeight: 600, marginBottom: '4px' }}>
      최대 실행 시간 (초)
    </label>
    {limits && (
      <p data-testid="run-time-limit" style={{ fontSize: '0.8125rem', margin: '0 0 6px' }}>
        이 서버의 최대 실행 시간은 <strong>{limits.maxTimeoutSeconds}초</strong>입니다.
        {!limits.renewable && ' 긴 작업을 할 수 없는 설정이라, 이 시간이 지나면 끝나지 않은 작업도 멈추고 실패로 기록됩니다.'}
      </p>
    )}
    <input
      id={id}
      data-testid="long-run-timeout-input"
      type="number"
      min={1}
      max={limits?.maxTimeoutSeconds}
      step={1}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      disabled={!limits}
      aria-describedby={error ? `${id}-help ${id}-error` : `${id}-help`}
      aria-invalid={error ? true : undefined}
      placeholder={limits ? '기존 작업 시간 유지' : '서버 한도 확인 후 입력'}
      style={{
        width: '100%', padding: '8px 12px', borderRadius: 'var(--radius-md)',
        border: '1px solid var(--color-border-strong)', backgroundColor: 'var(--color-bg-subtle)',
        color: 'var(--color-text-primary)', fontSize: '0.875rem',
      }}
    />
    <p id={`${id}-help`} role={limits ? undefined : 'status'} style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', margin: '4px 0 0' }}>
      {limits
        ? `비우면 서버가 공개한 승인 시간 ${limits.maxTimeoutSeconds}초를 사용합니다. 직접 입력할 때도 이 최대값을 초과할 수 없습니다.`
        : '서버에서 최대 실행 시간 한도를 받지 못해 시간은 변경할 수 없습니다.'}
    </p>
    {error && (
      <p id={`${id}-error`} role="alert" data-testid="long-run-timeout-error" style={{ fontSize: '0.8125rem', color: 'var(--color-status-offline)', margin: '4px 0 0' }}>
        {error}
      </p>
    )}
  </div>
  );
};
