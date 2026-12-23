import React from 'react';

export interface TerminalSessionBindingNoticeProps {
  commandValidationError: string | null;
  onDismissCommandValidationError?: () => void;
  bindingUnavailableTitle: string | null;
  bindingUnavailableDetail: string | null;
}

export const TerminalSessionBindingNotice: React.FC<TerminalSessionBindingNoticeProps> = ({
  commandValidationError,
  onDismissCommandValidationError,
  bindingUnavailableTitle,
  bindingUnavailableDetail,
}) => {
  if (!commandValidationError && !bindingUnavailableTitle) {
    return null;
  }

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: '6px',
        maxWidth: '100%',
        minWidth: 0,
        boxSizing: 'border-box',
      }}
    >
      {commandValidationError && (
        <div
          role="alert"
          data-testid="terminal-command-validation-error"
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: '8px',
            padding: '8px 16px',
            backgroundColor: 'var(--color-risk-l3-bg)',
            color: 'var(--color-status-offline)',
            borderBottom: '1px solid var(--color-risk-l3-border)',
            fontSize: '0.8125rem',
            maxWidth: '100%',
            minWidth: 0,
            boxSizing: 'border-box',
            overflowWrap: 'anywhere',
          }}
        >
          <span>{commandValidationError}</span>
          {onDismissCommandValidationError && (
            <button
              type="button"
              aria-label="명령 ID 검증 오류 닫기"
              onClick={onDismissCommandValidationError}
              style={{
                backgroundColor: 'var(--color-bg-surface)',
                color: 'var(--color-text-primary)',
                border: '1px solid var(--color-border-strong)',
                borderRadius: '4px',
                padding: '2px 8px',
                fontSize: '0.75rem',
                cursor: 'pointer',
              }}
            >
              닫기
            </button>
          )}
        </div>
      )}

      {bindingUnavailableTitle && (
        <div
          role="alert"
          data-testid="terminal-binding-unavailable"
          style={{
            display: 'flex',
            flexDirection: 'column',
            gap: '6px',
            margin: '16px',
            padding: '16px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-subtle)',
            color: 'var(--color-text-primary)',
            border: '1px solid var(--color-border-strong)',
            fontSize: '0.875rem',
            maxWidth: '100%',
            minWidth: 0,
            boxSizing: 'border-box',
            overflowWrap: 'anywhere',
          }}
        >
          <strong style={{ color: 'var(--color-status-degraded)' }}>
            {bindingUnavailableTitle}
          </strong>
          {bindingUnavailableDetail && (
            <span style={{ color: 'var(--color-text-secondary)', fontSize: '0.8125rem' }}>
              {bindingUnavailableDetail}
            </span>
          )}
        </div>
      )}
    </div>
  );
};
