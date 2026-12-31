import React from 'react';
import type { TerminalBrowserOutputFrame, TerminalCloseDetail } from '@/shared/realtime/ws-terminal';

export interface TerminalSessionStatusPanelProps {
  ticketExpiresAt: string | null;
  remainingSeconds: number | null;
  ticketExpired: boolean;
  closeDetail: TerminalCloseDetail | null;
  runEnded?: string | null;
  runCancelled?: boolean;
  ptyTelemetry: TerminalBrowserOutputFrame | null;
  canReconnect: boolean;
  onReconnect: () => void;
}

function describeCloseDetail(detail: TerminalCloseDetail, runEnded?: string | null, runCancelled?: boolean): {
  isAlert: boolean;
  title: string;
  body: string;
} {
  // A cancelled Run closes without its last output. A refusal stays a refusal: a withdrawn permission can also cancel.
  if (runCancelled && (detail.category === 'normal' || detail.category === 'server_error')) {
    return {
      isAlert: false,
      title: '실행이 취소되었습니다',
      body: `취소 직전의 출력은 빠졌을 수 있습니다. ${runEnded ?? ''}`,
    };
  }
  if (detail.category === 'auth_or_expired') {
    return {
      isAlert: true,
      title: `WebSocket ${detail.code} 인증 거부 / 만료`,
      body: '일회용 티켓 만료·재사용, 프로젝트 권한 회수 또는 Origin 불일치로 PTY 세션이 종료되었습니다. 권한과 실행 상태를 확인한 뒤 새 티켓으로 재접속하십시오.',
    };
  }
  if (detail.category === 'slot_limit') {
    return {
      isAlert: true,
      title: `WebSocket ${detail.code} 슬롯 포화`,
      body: '제어 평면 동시 터미널 슬롯 한도(32)가 가득 찼습니다. 유휴 세션을 종료한 뒤 재접속하십시오.',
    };
  }
  if (detail.category === 'server_error') {
    return {
      isAlert: true,
      title: `WebSocket ${detail.code} 내부 오류`,
      body: '서버가 터미널 출력을 전달하지 못했거나 출력 상한을 넘어 연결이 끊겼습니다. 마지막 출력이 빠졌을 수 있습니다. 프로그램이 끝났다는 뜻은 아니므로 실행 상태를 확인한 뒤 다시 연결하세요.',
    };
  }
  if (detail.category === 'network_drop') {
    return {
      isAlert: true,
      title: `WebSocket ${detail.code} 비정상 연결 종료`,
      body: '네트워크 단절로 PTY 연결이 끊어졌습니다. 기존 실행은 재시작되지 않으며 새 일회용 티켓으로 재접속할 수 있습니다.',
    };
  }
  // A normal close only ends the connection: a cancelled Run, or one that lost its Node, closes the same way.
  // The program is called ended once the server says that its Run ended.
  if (runEnded) return { isAlert: false, title: '프로그램이 끝났습니다', body: runEnded };
  return {
    isAlert: false,
    title: '터미널 연결이 닫혔습니다',
    body: runEnded === null
      ? '실행이 끝났는지와 종료 코드를 서버에서 확인하는 중입니다.'
      : '실행이 끝났는지와 종료 코드는 실행 상세에서 확인하세요.',
  };
}

export const TerminalSessionStatusPanel: React.FC<TerminalSessionStatusPanelProps> = ({
  ticketExpiresAt,
  remainingSeconds,
  ticketExpired,
  closeDetail,
  runEnded,
  runCancelled,
  ptyTelemetry,
  canReconnect,
  onReconnect,
}) => {
  if (!ticketExpiresAt && !ticketExpired && !closeDetail && !ptyTelemetry) {
    return null;
  }

  const closeInfo = closeDetail ? describeCloseDetail(closeDetail, runEnded, runCancelled) : null;

  return (
    <div
      data-testid="terminal-session-status-panel"
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: '6px',
        padding: '8px 14px',
        backgroundColor: 'var(--color-bg-surface)',
        borderBottom: '1px solid var(--color-border-strong)',
        fontSize: '0.75rem',
        boxSizing: 'border-box',
        maxWidth: '100%',
        minWidth: 0,
        overflowWrap: 'anywhere',
      }}
    >
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '8px',
          minWidth: 0,
        }}
      >
        {ticketExpiresAt && (
          <span
            data-testid="terminal-ticket-ttl-status"
            role="status"
            style={{
              color: ticketExpired
                ? 'var(--color-status-offline)'
                : remainingSeconds !== null && remainingSeconds <= 5
                ? 'var(--color-status-degraded)'
                : 'var(--color-text-secondary)',
              fontFamily: 'monospace',
            }}
          >
            티켓 만료 시각: {ticketExpiresAt}
            {remainingSeconds !== null && !ticketExpired ? ` (잔여 ${remainingSeconds}초)` : ''}
            {ticketExpired ? ' (만료됨)' : ''}
          </span>
        )}

        {ptyTelemetry && (
          <span
            data-testid="terminal-pty-telemetry"
            role="status"
            style={{
              color: 'var(--color-text-secondary)',
              fontFamily: 'monospace',
            }}
          >
            프로토콜: inv-terminal-v1 · mode={ptyTelemetry.outputMode} · cursor={ptyTelemetry.cursor} · seq={ptyTelemetry.sequence}
          </span>
        )}
      </div>

      {ticketExpired && (
        <div
          role="alert"
          data-testid="terminal-ticket-expired-alert"
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '8px',
            padding: '6px 10px',
            borderRadius: '4px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-degraded)',
            color: 'var(--color-status-degraded)',
          }}
        >
          <span>
            30초 일회용 PTY 티켓 유효기간이 만료되었습니다. 기존 실행은 유지되며 새 일회용 티켓을 발급받아 재접속해야 합니다.
          </span>
          <button
            type="button"
            data-testid="terminal-expired-reconnect-btn"
            disabled={!canReconnect}
            onClick={onReconnect}
            style={{
              padding: '3px 10px',
              borderRadius: '4px',
              backgroundColor: 'var(--color-brand-primary-bg)',
              color: 'var(--color-brand-primary-fg)',
              border: '1px solid var(--color-brand-primary-bg)',
              fontSize: '0.75rem',
              fontWeight: 600,
              cursor: canReconnect ? 'pointer' : 'not-allowed',
            }}
          >
            새 티켓으로 재접속
          </button>
        </div>
      )}

      {closeInfo && (
        <div
          role={closeInfo.isAlert ? 'alert' : 'status'}
          data-testid="terminal-close-diagnostic"
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '8px',
            padding: '6px 10px',
            borderRadius: '4px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: `1px solid ${
              closeInfo.isAlert ? 'var(--color-status-offline)' : 'var(--color-border-strong)'
            }`,
            color: closeInfo.isAlert ? 'var(--color-status-offline)' : 'var(--color-text-secondary)',
          }}
        >
          <span>
            <strong>[{closeInfo.title}]</strong> {closeInfo.body}
            {closeInfo.isAlert && runEnded && ` 서버 기록으로는 이 실행이 이미 끝났습니다. ${runEnded}`}
          </span>
          {closeInfo.isAlert && (
            <button
              type="button"
              data-testid="terminal-close-reconnect-btn"
              disabled={!canReconnect}
              onClick={onReconnect}
              style={{
                padding: '3px 10px',
                borderRadius: '4px',
                backgroundColor: 'var(--color-bg-surface)',
                color: 'var(--color-text-primary)',
                border: '1px solid var(--color-border-strong)',
                fontSize: '0.75rem',
                fontWeight: 600,
                cursor: canReconnect ? 'pointer' : 'not-allowed',
              }}
            >
              재접속 시도
            </button>
          )}
        </div>
      )}
    </div>
  );
};
