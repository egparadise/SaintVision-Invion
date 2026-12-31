import React, { useState, useEffect, useRef } from 'react';
import { Button } from '@/shared/ui/Button';
import {
  WsTerminalClient,
  type TerminalBrowserOutputFrame,
  type TerminalCloseDetail,
} from '@/shared/realtime/ws-terminal';
import {
  classifyTerminalProblem,
  isCanonicalCommandUuid,
  issueTicketOnceStarted,
  terminalTicketHandshake,
} from '@/shared/api/terminalTicket';
import { TerminalSessionStatusPanel } from './TerminalSessionStatusPanel';

export const PLACEHOLDER_COMMAND_ID = '11111111-1111-4111-8111-111111111111';

export function isAuthorizedCommandId(id?: string | null): id is string {
  if (!id || typeof id !== 'string') return false;
  const trimmed = id.trim();
  if (!trimmed || trimmed === PLACEHOLDER_COMMAND_ID) return false;
  return isCanonicalCommandUuid(trimmed);
}

export interface WebTerminalProps {
  workspaceId: string;
  sessionId?: string | null;
  commandId?: string | null;
  onClose?: () => void;
  initialConnectionStatus?: WebTerminalConnectionStatus;
  disableAutoConnect?: boolean;
  onStatusChange?: (status: WebTerminalConnectionStatus) => void;
  /** How the Run ended, null while the server has not said so, undefined when this screen does not know the Run. */
  runEnded?: string | null;
  runCancelled?: boolean;
}


export type WebTerminalConnectionStatus = 'connecting' | 'connected' | 'disconnected' | 'error';

export interface WebTerminalConnectionStatusConfigItem {
  label: string;
  dotColor: string;
  colorVar: string;
  promptColor: string;
  borderVar: string;
  bgVar: string;
}

export const WEB_TERMINAL_CONNECTION_STATUS_CONFIG = {
  connected: {
    label: 'connected',
    dotColor: 'var(--color-status-online)',
    colorVar: 'var(--color-status-online)',
    promptColor: 'var(--color-brand-primary)',
    borderVar: 'var(--color-status-online)',
    bgVar: 'var(--color-diff-added-bg)',
  },
  connecting: {
    label: 'connecting',
    dotColor: 'var(--color-status-degraded)',
    colorVar: 'var(--color-status-degraded)',
    promptColor: 'var(--color-status-degraded)',
    borderVar: 'var(--color-status-degraded)',
    bgVar: 'var(--color-bg-subtle)',
  },
  disconnected: {
    label: 'disconnected',
    dotColor: 'var(--color-text-muted)',
    colorVar: 'var(--color-text-muted)',
    promptColor: 'var(--color-text-muted)',
    borderVar: 'var(--color-border-subtle)',
    bgVar: 'var(--color-bg-subtle)',
  },
  error: {
    label: 'error',
    dotColor: 'var(--color-status-offline)',
    colorVar: 'var(--color-status-offline)',
    promptColor: 'var(--color-status-offline)',
    borderVar: 'var(--color-status-offline)',
    bgVar: 'var(--color-risk-l3-bg)',
  },
} as const satisfies Record<WebTerminalConnectionStatus, WebTerminalConnectionStatusConfigItem>;

export const WEB_TERMINAL_CONNECTION_STATUS_FALLBACK: WebTerminalConnectionStatusConfigItem = {
  label: 'UNKNOWN',
  dotColor: 'var(--color-status-unknown)',
  colorVar: 'var(--color-status-unknown)',
  promptColor: 'var(--color-status-unknown)',
  borderVar: 'var(--color-status-unknown)',
  bgVar: 'var(--color-bg-subtle)',
};

export function getWebTerminalConnectionStatusConfig(
  status?: string | null
): WebTerminalConnectionStatusConfigItem {
  if (
    typeof status === 'string' &&
    Object.hasOwn(WEB_TERMINAL_CONNECTION_STATUS_CONFIG, status)
  ) {
    return WEB_TERMINAL_CONNECTION_STATUS_CONFIG[status as WebTerminalConnectionStatus];
  }
  const raw = status !== undefined && status !== null ? String(status).trim() : '';
  return {
    ...WEB_TERMINAL_CONNECTION_STATUS_FALLBACK,
    label: raw ? `UNKNOWN (${raw})` : 'UNKNOWN',
  };
}

const CONNECTED_GUIDE = '승인된 프로그램에 연결됐습니다. 명령 창(셸)이 아닙니다. 프로그램이 입력을 기다리면 아래에 넣으세요. 출력은 한 줄이 끝날 때마다 보입니다.';

export const WebTerminal: React.FC<WebTerminalProps> = ({
  workspaceId,
  sessionId,
  commandId,
  onClose,
  initialConnectionStatus,
  disableAutoConnect,
  onStatusChange,
  runEnded,
  runCancelled,
}) => {
  const [activeSessionId, setActiveSessionId] = useState<string | null>(sessionId || null);
  const [terminalOutput, setTerminalOutput] = useState<string[]>([
    `SaintVision Web Terminal PTY (Workspace: ${workspaceId || '미지정'})`,
    '대기 중: 승인된 실행 명령(commandId) 및 30초 일회용 티켓 검증 대기...',
    '------------------------------------------------------------',
  ]);
  const [currentInput, setCurrentInput] = useState('');
  const [isAccessibleView, setIsAccessibleView] = useState(false);
  const [connectionStatus, setConnectionStatus] = useState<WebTerminalConnectionStatus>(initialConnectionStatus || 'disconnected');

  useEffect(() => {
    if (initialConnectionStatus !== undefined) {
      setConnectionStatus(initialConnectionStatus);
    }
  }, [initialConnectionStatus]);
  useEffect(() => { onStatusChange?.(connectionStatus); }, [connectionStatus, onStatusChange]);
  const [lastError, setLastError] = useState<string | null>(null);
  const [disconnectedCmdAlert, setDisconnectedCmdAlert] = useState<string | null>(null);
  const [ticketExpiresAt, setTicketExpiresAt] = useState<string | null>(null);
  const [remainingSeconds, setRemainingSeconds] = useState<number | null>(null);
  const [ticketExpired, setTicketExpired] = useState<boolean>(false);
  const [closeDetail, setCloseDetail] = useState<TerminalCloseDetail | null>(null);
  const [ptyTelemetry, setPtyTelemetry] = useState<TerminalBrowserOutputFrame | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const clientRef = useRef<WsTerminalClient | null>(null);
  const attemptSeqRef = useRef<number>(0);
  const abortControllerRef = useRef<AbortController | null>(null);
  const ttlTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const clearTtlTimer = () => {
    if (ttlTimerRef.current !== null) {
      clearInterval(ttlTimerRef.current);
      ttlTimerRef.current = null;
    }
  };

  const startLiveTicketTtlWatch = (expiresAtIso: string, seq: number) => {
    clearTtlTimer();
    const expiresMs = Date.parse(expiresAtIso);
    const nowMs = Date.now();
    if (!Number.isFinite(expiresMs) || expiresMs <= nowMs) {
      setRemainingSeconds(0);
      setTicketExpired(true);
      if (clientRef.current) {
        clientRef.current.disconnect();
        clientRef.current = null;
      }
      setConnectionStatus('disconnected');
      return;
    }
    const initialDeltaMs = expiresMs - nowMs;
    setTicketExpired(false);
    setRemainingSeconds(Math.max(1, Math.ceil(initialDeltaMs / 1000)));
    ttlTimerRef.current = setInterval(() => {
      if (attemptSeqRef.current !== seq) {
        clearTtlTimer();
        return;
      }
      const leftMs = expiresMs - Date.now();
      if (leftMs <= 0) {
        clearTtlTimer();
        setRemainingSeconds(0);
        setTicketExpired(true);
        if (clientRef.current) {
          clientRef.current.disconnect();
          clientRef.current = null;
        }
        setConnectionStatus('disconnected');
        setTerminalOutput((prev) => [
          ...prev,
          '⏰ [티켓 만료]: 30초 일회용 PTY 티켓 유효기간이 만료되었습니다. [재접속 (새 티켓)]을 실행하십시오.',
        ]);
      } else {
        setRemainingSeconds(Math.ceil(leftMs / 1000));
      }
    }, 250);
  };

  const connectWithFreshTicket = async (isManualReconnect: boolean) => {
    attemptSeqRef.current += 1;
    const seq = attemptSeqRef.current;
    abortControllerRef.current?.abort();
    clearTtlTimer();

    if (clientRef.current) {
      clientRef.current.disconnect();
      clientRef.current = null;
    }

    const wsProtocol = typeof window !== 'undefined' && window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsHost =
      typeof window !== 'undefined' && window.location.port === '3000'
        ? '127.0.0.1:8080'
        : typeof window !== 'undefined'
        ? window.location.host
        : '127.0.0.1:8080';

    if (!workspaceId || !workspaceId.trim()) {
      setConnectionStatus('disconnected');
      setLastError(null);
      setTicketExpiresAt(null);
      setRemainingSeconds(null);
      setTicketExpired(false);
      setCloseDetail(null);
      setPtyTelemetry(null);
      return;
    }

    if (!isAuthorizedCommandId(commandId)) {
      setConnectionStatus('disconnected');
      setLastError(null);
      setTicketExpiresAt(null);
      setRemainingSeconds(null);
      setTicketExpired(false);
      setCloseDetail(null);
      setPtyTelemetry(null);
      if (isManualReconnect) {
        setDisconnectedCmdAlert(
          '승인된 실행(commandId)이 선택되지 않아 새 PTY 티켓을 발급받을 수 없습니다. 상단에서 실행을 선택하십시오.'
        );
      } else {
        setTerminalOutput((prev) => [
          ...prev,
          '⚠️ [승인 실행 필요]: 유효한 승인 명령 신원(commandId)이 지정되지 않았습니다.',
          '보안 정책: 백엔드 티켓 발급 요청(POST /terminal-tickets) 및 WebSocket 연결을 수행하지 않고 중단했습니다.',
          '상위 파이프라인에서 승인된 실행(Approved Execution)을 선택하십시오. (위조 식별자 합성 방지)',
        ]);
      }
      return;
    }

    const normalizedCommandId = commandId.trim();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    try {
      setConnectionStatus('connecting');
      setLastError(null);
      setDisconnectedCmdAlert(null);
      setCloseDetail(null);
      setTicketExpired(false);
      setTerminalOutput((prev) => [
        ...prev,
        isManualReconnect
          ? '[안내] 신규 30초 일회용 티켓으로 PTY WebSocket 재접속을 요청합니다...'
          : `[인계] 제어 평면(/v1/workspaces/${workspaceId}/terminal-tickets)에서 30초 일회용 PTY 티켓 발급 요청 중...`,
      ]);
      // Canonical TerminalTicketInput: strictly requires authorized commandId UUID
      const ticketData = await issueTicketOnceStarted(
        workspaceId,
        { commandId: normalizedCommandId },
        controller.signal,
        () => {
          if (attemptSeqRef.current !== seq) return;
          setTerminalOutput((prev) => [...prev, '⏳ 기기에서 실행이 시작되는 중입니다. 시작되면 자동으로 연결합니다.']);
        },
      );
      if (attemptSeqRef.current !== seq || controller.signal.aborted) return;

      setActiveSessionId(ticketData.sessionId);
      setTicketExpiresAt(ticketData.expiresAt);
      setPtyTelemetry(null);

      // Fail closed if the returned ticket is already expired on arrival:
      // NEVER initiate a WebSocket connection with an expired ticket.
      const expiresMs = Date.parse(ticketData.expiresAt);
      if (!Number.isFinite(expiresMs) || expiresMs <= Date.now()) {
        clearTtlTimer();
        setRemainingSeconds(0);
        setTicketExpired(true);
        setCloseDetail(null);
        setLastError(null);
        setConnectionStatus('disconnected');
        setTerminalOutput((prev) => [
          ...prev,
          '⏰ [티켓 만료]: 발급된 30초 일회용 PTY 티켓이 이미 만료되어 WebSocket 연결을 시작하지 않았습니다. [새 티켓으로 재접속]을 실행하십시오.',
        ]);
        return;
      }

      startLiveTicketTtlWatch(ticketData.expiresAt, seq);

      const handshake = terminalTicketHandshake(ticketData);
      const finalWsUrl = `${wsProtocol}//${wsHost}${handshake.websocketPath}`;

      // SECURITY INVARIANT: NEVER log ticketData.ticket or its slice/prefix!
      setTerminalOutput((prev) => [
        ...prev,
        isManualReconnect
          ? '[확인] 신규 30초 일회용 티켓 발급 완료. 재연결 진행 중...'
          : '[확인] 30초 일회용 티켓 발급 완료 (유효기간: 30초). PTY WebSocket 연결 시도 중...',
      ]);

      const client = new WsTerminalClient(
        finalWsUrl,
        (data) => {
          if (attemptSeqRef.current !== seq) return;
          const lines = data.split(/\r?\n/).filter((l) => l.length > 0);
          if (lines.length > 0) {
            setTerminalOutput((prev) => [...prev, ...lines]);
          }
        },
        (status) => {
          if (attemptSeqRef.current !== seq) return;
          setConnectionStatus(status);
          if (status === 'connected') {
            // The ticket is spent. Its 30 seconds limit the connection attempt, not the open session.
            clearTtlTimer();
            setTicketExpiresAt(null);
            setRemainingSeconds(null);
            setLastError(null);
            setDisconnectedCmdAlert(null);
            setCloseDetail(null);
            // ONLY append Connected message and guide after server confirms session! The page never prints a
            // prompt of its own: the terminal is attached to the approved program, not to a shell.
            setTerminalOutput((prev) => [
              ...prev,
              'Connected via secure WebSocket with 30s one-time ticket.',
              CONNECTED_GUIDE,
            ]);
          }
        },
        {
          protocolMode: 'canonical',
          expectedSessionId: ticketData.sessionId,
          onBrowserOutput: (frame) => {
            if (attemptSeqRef.current !== seq) return;
            setPtyTelemetry(frame);
          },
          onCloseDetail: (detail) => {
            if (attemptSeqRef.current !== seq) return;
            clearTtlTimer();
            setCloseDetail(detail);
            if (detail.category === 'auth_or_expired') {
              setLastError('AUTH-0070: WebSocket 4403 거부 (일회용 티켓 만료·재사용 또는 권한 회수)');
              setTerminalOutput((prev) => [
                ...prev,
                `❌ [WebSocket ${detail.code}]: 일회용 티켓 만료·재사용 또는 권한 회수로 PTY 연결이 종료되었습니다.`,
              ]);
            } else if (detail.category === 'slot_limit') {
              setLastError('WebSocket 4429: 동시 터미널 슬롯 한도(32) 초과');
            } else if (detail.category === 'server_error') {
              setLastError('WebSocket 1011: 터미널 출력을 끝까지 전달하지 못해 연결이 끊겼습니다.');
            } else if (detail.category === 'normal') {
              setLastError(null);
              setTerminalOutput((prev) => [...prev, '서버가 연결을 닫았습니다. 위 출력은 그대로 남습니다.']);
            }
          },
        }
      );

      clientRef.current = client;
      client.connect(handshake.authFrame.ticket);
    } catch (err: unknown) {
      if (attemptSeqRef.current !== seq || controller.signal.aborted) return;
      clearTtlTimer();
      const classified = classifyTerminalProblem(err);
      setConnectionStatus('error');
      setLastError(classified.message);
      const refused = classified.category === 'auth_expired' ||
        classified.category === 'permission_denied' ||
        classified.category === 'workspace_mismatch';
      if (refused) {
        setActiveSessionId(null);
        setTicketExpiresAt(null);
        setRemainingSeconds(null);
        setPtyTelemetry(null);
      }
      setTerminalOutput((prev) => [
        ...prev,
        isManualReconnect ? `❌ [재접속 실패]: ${classified.message}` : `❌ [티켓 발급 실패]: ${classified.message}`,
        ...(!isManualReconnect && refused
          ? ['보안 거부: 서버가 위 이유로 터미널을 열지 않았습니다.']
          : []),
      ]);
    }
  };

  useEffect(() => {
    if (disableAutoConnect) return;
    void connectWithFreshTicket(false);

    return () => {
      attemptSeqRef.current += 1;
      abortControllerRef.current?.abort();
      clearTtlTimer();
      clientRef.current?.disconnect();
      clientRef.current = null;
    };
  }, [sessionId, workspaceId, commandId]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [terminalOutput]);

  const programEnded = closeDetail?.category === 'normal';

  const handleReconnect = async () => {
    await connectWithFreshTicket(true);
  };

  const handleCommandSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!currentInput.trim()) return;

    const cmd = currentInput;
    setCurrentInput('');

    // Send command to live WebSocket
    if (clientRef.current && connectionStatus === 'connected') {
      clientRef.current.sendInput(cmd + '\r');
      setDisconnectedCmdAlert(null);
    } else {
      // Truthful error notice if disconnected (Zero-Mock: never fabricate fake exit codes)
      const alertMsg = `PTY 터미널 세션이 오프라인 상태(${connectionStatus})입니다. 명령 '${cmd}'을(를) 전송할 수 없습니다. [재접속] 버튼으로 새 티켓을 발급받으세요.`;
      setDisconnectedCmdAlert(alertMsg);
      setTerminalOutput((prev) => [
        ...prev,
        `입력> ${cmd}`,
        `🛑 [전송 불가]: ${alertMsg}`,
      ]);
    }
  };

  return (
    <div
      data-testid="web-terminal-container"
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '520px',
        width: '100%',
        maxWidth: '100%',
        minWidth: 0,
        boxSizing: 'border-box',
        backgroundColor: 'var(--color-bg-canvas)',
        color: 'var(--color-text-primary)',
        borderRadius: 'var(--radius-lg)',
        border: '1px solid var(--color-border-subtle)',
        overflow: 'hidden',
        boxShadow: 'var(--shadow-lg)',
      }}
    >
      {/* Terminal Title Bar */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '8px',
          padding: '8px 16px',
          backgroundColor: 'var(--color-bg-surface)',
          borderBottom: '1px solid var(--color-border-subtle)',
          fontSize: '0.8125rem',
          maxWidth: '100%',
          minWidth: 0,
          boxSizing: 'border-box',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', minWidth: 0, overflowWrap: 'anywhere' }}>
          {(() => {
            const statusConfig = getWebTerminalConnectionStatusConfig(connectionStatus);
            return (
              <>
                <span
                  data-testid="connection-status-dot"
                  aria-hidden="true"
                  style={{
                    width: '10px',
                    height: '10px',
                    borderRadius: '50%',
                    backgroundColor: statusConfig.dotColor,
                  }}
                />
                <span>
                  PTY Web Terminal: <code>{workspaceId}</code>{' '}
                  <span
                    data-testid="terminal-session-id"
                    style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}
                  >
                    (세션: {activeSessionId || '미발급'})
                  </span>{' '}
                  <span
                    data-testid="terminal-connection-status"
                    role="status"
                    aria-live="polite"
                    style={{
                      fontSize: '0.75rem',
                      display: 'inline-flex',
                      alignItems: 'center',
                      padding: '1px 6px',
                      borderRadius: '4px',
                      backgroundColor: statusConfig.bgVar,
                      color: statusConfig.colorVar,
                      border: `1px solid ${statusConfig.borderVar}`,
                    }}
                  >
                    ({statusConfig.label})
                  </span>
                </span>
              </>
            );
          })()}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', minWidth: 0 }}>
          <Button
            data-testid="terminal-reconnect-btn"
            variant="secondary"
            size="sm"
            aria-disabled={!isAuthorizedCommandId(commandId)}
            aria-describedby={!isAuthorizedCommandId(commandId) ? 'terminal-command-required-notice' : undefined}
            title={!isAuthorizedCommandId(commandId) ? '승인된 실행(commandId)이 필요합니다 (사용자 조치 필요).' : '재접속 (새 티켓)'}
            style={{ fontSize: '0.75rem', padding: '2px 8px' }}
            onClick={handleReconnect}
          >
            🔄 재접속 (새 티켓)
          </Button>
          <Button
            data-testid="terminal-toggle-a11y-btn"
            variant="ghost"
            size="sm"
            style={{ color: 'var(--color-text-primary)', fontSize: '0.75rem', padding: '2px 8px' }}
            onClick={() => setIsAccessibleView((prev) => !prev)}
          >
            {isAccessibleView ? '💻 xterm 터미널 보기' : '♿ 스크린리더 텍스트 뷰'}
          </Button>
          {onClose && (
            <Button
              data-testid="terminal-close-btn"
              variant="ghost"
              size="sm"
              style={{ color: 'var(--color-status-offline)', fontSize: '0.75rem', padding: '2px 8px' }}
              onClick={onClose}
            >
              닫기
            </Button>
          )}
        </div>
      </div>

      {/* Missing Authorized Command Notice Banner */}
      <TerminalSessionStatusPanel
        ticketExpiresAt={ticketExpiresAt}
        remainingSeconds={remainingSeconds}
        ticketExpired={ticketExpired}
        closeDetail={closeDetail}
        runEnded={runEnded}
        runCancelled={runCancelled}
        ptyTelemetry={ptyTelemetry}
        canReconnect={isAuthorizedCommandId(commandId)}
        onReconnect={() => void handleReconnect()}
      />
      {!isAuthorizedCommandId(commandId) && (
        <div
          id="terminal-command-required-notice"
          role="alert"
          data-testid="terminal-command-required-notice"
          style={{
            padding: '8px 16px',
            backgroundColor: 'var(--color-bg-subtle)',
            color: 'var(--color-status-degraded)',
            fontSize: '0.8125rem',
            borderBottom: '1px solid var(--color-status-degraded)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '8px',
          }}
        >
          <span>
            ⚠️ <strong>[승인 명령 부재]</strong> 유효한 승인 명령 신원(commandId)이 없어 30초 일회용 PTY 티켓을 발급하지 않았습니다. (위조 식별자 합성 방지)
            <br />
            <span style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)' }}>
              👉 <strong>[사용자 조치 필요]</strong>: 상단 '승인 실행(Run)' 드롭다운에서 실행을 선택하거나 '승인 명령 ID' 입력창에 유효한 commandId(예: cmd_...)를 입력하십시오.
            </span>
          </span>
        </div>
      )}

      {/* Ticket / Connection Error Alert Banner */}
      {connectionStatus === 'error' && !(runCancelled && closeDetail?.category === 'server_error') && (
        <div
          role="alert"
          data-testid="terminal-error-alert"
          style={{
            padding: '8px 16px',
            backgroundColor: 'var(--color-risk-l3-bg)',
            color: 'var(--color-status-offline)',
            fontSize: '0.8125rem',
            borderBottom: '1px solid var(--color-risk-l3-border)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <span>
            ❌ {lastError || '30초 일회용 PTY 티켓 발급 또는 연결 실패'}
          </span>
          <button
            type="button"
            data-testid="terminal-error-retry-btn"
            onClick={handleReconnect}
            disabled={!isAuthorizedCommandId(commandId)}
            aria-disabled={!isAuthorizedCommandId(commandId)}
            aria-describedby={!isAuthorizedCommandId(commandId) ? 'terminal-command-required-notice' : undefined}
            title={!isAuthorizedCommandId(commandId) ? '승인된 실행(commandId)을 선택해야 재시도할 수 있습니다 (사용자 조치 필요).' : '새 티켓으로 재시도'}
            style={{
              padding: '2px 8px',
              backgroundColor: isAuthorizedCommandId(commandId) ? 'var(--color-status-offline-bg)' : 'var(--color-bg-subtle)',
              color: isAuthorizedCommandId(commandId) ? 'var(--color-brand-primary-fg)' : 'var(--color-text-muted)',
              border: 'none',
              borderRadius: '4px',
              cursor: isAuthorizedCommandId(commandId) ? 'pointer' : 'not-allowed',
              fontSize: '0.75rem',
              fontWeight: 600,
            }}
          >
            {isAuthorizedCommandId(commandId) ? '새 티켓으로 재시도' : '실행 선택 후 재시도'}
          </button>
        </div>
      )}

      {/* Disconnected Command Rejection Alert Banner */}
      {disconnectedCmdAlert && (
        <div
          role="alert"
          data-testid="terminal-disconnected-cmd-alert"
          style={{
            padding: '6px 16px',
            backgroundColor: 'var(--color-bg-subtle)',
            color: 'var(--color-status-degraded)',
            fontSize: '0.75rem',
            borderBottom: '1px solid var(--color-status-degraded)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <span>⚠️ {disconnectedCmdAlert}</span>
          <button
            type="button"
            onClick={() => setDisconnectedCmdAlert(null)}
            style={{
              background: 'none',
              border: 'none',
              color: 'var(--color-status-degraded)',
              cursor: 'pointer',
              fontSize: '0.75rem',
            }}
          >
            ✕
          </button>
        </div>
      )}

      {/* Terminal Content Area */}
      {isAccessibleView ? (
        <div
          role="region"
          data-testid="terminal-a11y-region"
          aria-label="텍스트 로그 대체 뷰"
          tabIndex={0}
          style={{
            flex: 1,
            padding: '16px',
            overflowY: 'auto',
            backgroundColor: 'var(--color-bg-canvas)',
            color: 'var(--color-text-primary)',
            fontFamily: 'sans-serif',
            fontSize: '0.875rem',
            lineHeight: 1.6,
          }}
        >
          <h4 style={{ fontSize: '1rem', fontWeight: 600, marginBottom: '8px' }}>
            접근성 텍스트 로그 대체 뷰 (WCAG AA 대응)
          </h4>
          <p style={{ color: 'var(--color-text-muted)', marginBottom: '16px' }}>
            스크린리더 및 텍스트 브라우저를 위한 순수 텍스트 로그 출력 모드입니다.
          </p>
          <pre
            data-testid="terminal-a11y-output"
            style={{ whiteSpace: 'pre-wrap', fontFamily: 'monospace', fontSize: '0.8125rem' }}
          >
            {terminalOutput.join('\n')}
          </pre>
        </div>
      ) : (
        <div
          data-testid="terminal-raw-stream"
          style={{
            flex: 1,
            padding: '16px',
            overflowY: 'auto',
            overflowX: 'auto',
            maxWidth: '100%',
            minWidth: 0,
            boxSizing: 'border-box',
            overflowWrap: 'anywhere',
            fontFamily: 'SFMono-Regular, Consolas, "Liberation Mono", Menlo, monospace',
            fontSize: '0.8125rem',
            lineHeight: 1.5,
          }}
        >
          {terminalOutput.map((line, idx) => (
            <div key={idx}>{line}</div>
          ))}
          <form
            data-testid="terminal-command-form"
            onSubmit={handleCommandSubmit}
            style={{ display: 'flex', marginTop: '4px', minWidth: 0, maxWidth: '100%' }}
          >
            <span style={{ color: getWebTerminalConnectionStatusConfig(connectionStatus).promptColor }}>
              {connectionStatus === 'connected'
                ? '입력> '
                : `[${connectionStatus}] 입력> `}
              &nbsp;
            </span>
            <input
              data-testid="terminal-command-input"
              type="text"
              value={currentInput}
              onChange={(e) => setCurrentInput(e.target.value)}
              disabled={connectionStatus === 'connecting' || programEnded}
              aria-disabled={connectionStatus === 'connecting' || programEnded}
              placeholder={connectionStatus === 'connecting' ? '서버 세션 확인 대기 중...'
                : programEnded ? '프로그램이 끝나 입력을 받지 않습니다.' : undefined}
              autoFocus
              style={{
                flex: 1,
                minWidth: 0,
                backgroundColor: 'transparent',
                border: 'none',
                color: 'var(--color-text-primary)',
                fontFamily: 'inherit',
                fontSize: 'inherit',
              }}
            />
          </form>
          <div ref={bottomRef} />
        </div>
      )}
    </div>
  );
};
