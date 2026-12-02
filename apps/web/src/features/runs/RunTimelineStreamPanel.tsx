import React, { useEffect, useRef, useState } from 'react';
import {
  getAuthSessionState,
  onAuthSessionChange,
  onAuthTeardown,
  type AuthSessionState,
} from '@/shared/api/client';
import {
  SseStreamManager,
  type SseConnectionState,
  type SseEvent,
  type SseStreamError,
} from '@/shared/realtime/sse-client';

export interface RunTimelineEvent {
  id: string;
  eventId: string;
  eventType: string;
  runId: string;
  sequence: number;
}

export interface RunTimelineStreamPanelProps {
  projectId?: string;
  runId: string;
}

export function parseRunTimelineEvent(
  event: SseEvent<unknown>,
  expectedRunId: string,
): RunTimelineEvent | null {
  const payload = event.data;
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    return null;
  }
  const record = payload as Record<string, unknown>;
  const id = typeof record.id === 'string' && record.id.length > 0 ? record.id : event.id;
  const eventId = typeof record.eventId === 'string' ? record.eventId : '';
  const eventType = typeof record.eventType === 'string' ? record.eventType : '';
  const runId = typeof record.runId === 'string' ? record.runId : '';
  const sequence = record.sequence;

  if (
    !id ||
    !eventId ||
    !eventType ||
    runId !== expectedRunId ||
    typeof sequence !== 'number' ||
    !Number.isInteger(sequence) ||
    sequence < 1
  ) {
    return null;
  }

  return { id, eventId, eventType, runId, sequence };
}

const STATE_LABELS: Record<SseConnectionState | 'idle', string> = {
  idle: '인증 토큰 대기 중 (미연결)',
  connecting: 'SSE 스트림 연결 중',
  connected: '실시간 SSE 연결됨',
  reconnecting: 'SSE 재연결 중 (Last-Event-ID)',
  closed: 'SSE 스트림 종료됨',
  error: 'SSE 스트림 오류',
};

export const RunTimelineStreamPanel: React.FC<RunTimelineStreamPanelProps> = ({
  projectId,
  runId,
}) => {
  const [events, setEvents] = useState<RunTimelineEvent[]>([]);
  const [streamState, setStreamState] = useState<SseConnectionState | 'idle'>('idle');
  const [streamError, setStreamError] = useState<SseStreamError | null>(null);
  const [authSession, setAuthSession] = useState<AuthSessionState>(() => getAuthSessionState());
  const activeGenerationRef = useRef<number>(0);

  useEffect(() => {
    const clearMountedSessionState = () => {
      activeGenerationRef.current += 1;
      setEvents([]);
      setStreamError(null);
      setStreamState('idle');
    };

    const unsubscribeTeardown = onAuthTeardown(() => {
      clearMountedSessionState();
      setAuthSession(getAuthSessionState());
    });

    const unsubscribeSessionChange = onAuthSessionChange((nextState) => {
      if (!nextState.authenticated) {
        clearMountedSessionState();
      } else {
        activeGenerationRef.current += 1;
        setEvents([]);
        setStreamError(null);
      }
      setAuthSession(nextState);
    });

    const latest = getAuthSessionState();
    setAuthSession((prev) =>
      prev.authenticated === latest.authenticated && prev.epoch === latest.epoch ? prev : latest,
    );

    return () => {
      unsubscribeTeardown();
      unsubscribeSessionChange();
    };
  }, []);

  useEffect(() => {
    const generation = ++activeGenerationRef.current;
    let disposed = false;

    setEvents([]);
    setStreamError(null);

    if (!projectId || !runId || !authSession.authenticated || !getAuthSessionState().authenticated) {
      setStreamState('idle');
      return () => {
        disposed = true;
      };
    }

    const isActive = () => !disposed && generation === activeGenerationRef.current;
    const url = `/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/events`;
    const manager = new SseStreamManager(url, {
      acceptEvent: (sseEvent) => {
        if (sseEvent.event === 'inv.stream.closed') return true;
        return parseRunTimelineEvent(sseEvent, runId) !== null;
      },
      onStateChange: (nextState) => {
        if (!isActive()) return;
        setStreamState(nextState);
        if (nextState === 'connected') {
          setStreamError(null);
        }
      },
      onError: (err) => {
        if (!isActive()) return;
        setStreamError(err);
      },
      onAuthReset: () => {
        activeGenerationRef.current += 1;
        if (!disposed) {
          setEvents([]);
          setStreamError(null);
          setStreamState('idle');
        }
      },
    });

    const unsubscribeEvent = manager.on<unknown>('inv.event', (sseEvent) => {
      if (!isActive()) return;
      const parsed = parseRunTimelineEvent(sseEvent, runId);
      if (!parsed) return;
      setEvents((prev) => [...prev, parsed]);
    });

    const unsubscribeClosed = manager.on<unknown>('inv.stream.closed', () => {
      if (!isActive()) return;
      setStreamError({
        message: '서버가 SSE 스트림을 종료했습니다. 인증 또는 서비스 상태를 확인하세요.',
        retryable: true,
      });
    });

    manager.start();

    return () => {
      disposed = true;
      activeGenerationRef.current += 1;
      unsubscribeEvent();
      unsubscribeClosed();
      manager.stop();
    };
  }, [projectId, runId, authSession.authenticated, authSession.epoch]);

  return (
    <section
      data-testid="run-timeline-stream-panel"
      aria-label="실시간 Run Outbox 이벤트 타임라인"
      style={{
        marginTop: '20px',
        paddingTop: '16px',
        borderTop: '1px solid var(--color-border-strong)',
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '12px',
          marginBottom: '12px',
          flexWrap: 'wrap',
        }}
      >
        <h4
          style={{
            margin: 0,
            fontSize: '0.9375rem',
            fontWeight: 600,
            color: 'var(--color-text-primary)',
          }}
        >
          실시간 Outbox 이벤트 스트림 (SSE)
        </h4>
        <span
          role="status"
          data-testid="run-sse-status"
          data-sse-state={streamState}
          style={{
            fontSize: '0.75rem',
            fontWeight: 600,
            padding: '4px 10px',
            borderRadius: '999px',
            backgroundColor: 'var(--color-bg-subtle)',
            color: 'var(--color-text-primary)',
            border: '1px solid var(--color-border-strong)',
          }}
        >
          {STATE_LABELS[streamState]}
        </span>
      </div>

      {streamError && (
        <div
          role="alert"
          data-testid="run-sse-error"
          style={{
            padding: '10px 12px',
            marginBottom: '12px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-subtle)',
            color: 'var(--color-text-primary)',
            border: '1px solid var(--color-border-strong)',
            fontSize: '0.8125rem',
          }}
        >
          {streamError.code ? `[${streamError.code}] ` : ''}
          {streamError.message}
        </div>
      )}

      {events.length === 0 ? (
        <p
          data-testid="run-timeline-events-empty"
          style={{
            margin: 0,
            fontSize: '0.8125rem',
            color: 'var(--color-text-secondary)',
          }}
        >
          {streamState === 'idle'
            ? '인증 세션이 활성화되면 서버 Outbox 이벤트 스트림을 수신합니다.'
            : '수신된 Run 이벤트가 아직 없습니다.'}
        </p>
      ) : (
        <ol
          data-testid="run-timeline-events"
          style={{
            listStyle: 'none',
            margin: 0,
            padding: 0,
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          {events.map((ev, index) => (
            <li
              key={`${ev.id}-${index}`}
              data-testid="run-timeline-event"
              data-event-id={ev.id}
              data-sequence={ev.sequence}
              data-event-type={ev.eventType}
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '12px',
                padding: '8px 12px',
                borderRadius: '6px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-border-strong)',
                fontSize: '0.8125rem',
                color: 'var(--color-text-primary)',
              }}
            >
              <span>
                <strong>#{ev.sequence}</strong> {ev.eventType}
              </span>
              <code
                style={{
                  fontSize: '0.75rem',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {ev.id}
              </code>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
};
