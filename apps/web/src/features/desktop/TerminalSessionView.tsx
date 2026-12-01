import React, { useEffect, useMemo, useState } from 'react';
import { WebTerminal } from '@/features/terminal/WebTerminal';
import { MonacoWorkspaceEditor } from '@/features/editor/MonacoWorkspaceEditor';
import { NodeItem, RunItem } from '@/contracts/types';
import { TerminalShellType } from '@/contracts/virtualFabric';
import { isCanonicalCommandUuid } from '@/shared/api/terminalTicket';

export interface TerminalShellStyle {
  color: string;
  label: string;
}

export const TERMINAL_SHELL_CONFIG: Record<TerminalShellType, TerminalShellStyle> = {
  powershell: {
    color: 'var(--color-brand-hover)',
    label: 'POWERSHELL',
  },
  bash: {
    color: 'var(--color-status-online)',
    label: 'BASH',
  },
  zsh: {
    color: 'var(--color-brand-hover)',
    label: 'ZSH',
  },
  cmd: {
    color: 'var(--color-text-primary)',
    label: 'CMD',
  },
};

export function getTerminalShellConfig(shellType: unknown): TerminalShellStyle {
  if (typeof shellType === 'string' && Object.hasOwn(TERMINAL_SHELL_CONFIG, shellType)) {
    return TERMINAL_SHELL_CONFIG[shellType as TerminalShellType];
  }
  return {
    color: 'var(--color-status-unknown)',
    label: typeof shellType === 'string' && shellType.trim() ? `UNKNOWN (${shellType})` : 'UNKNOWN',
  };
}

export const UI_PTY_AUTH_PROJECTION_STATUSES = ['ticket_bound', 'awaiting_command'] as const;
export type UiPtyAuthProjectionStatus = typeof UI_PTY_AUTH_PROJECTION_STATUSES[number];

export interface PtyAuthStatusStyle {
  color: string;
  label: string;
}

export const PTY_AUTH_STATUS_CONFIG: Record<UiPtyAuthProjectionStatus, PtyAuthStatusStyle> = {
  ticket_bound: {
    color: 'var(--color-status-degraded)',
    label: '30초 암호학적 1회용 PTY 티켓 인증 연동 (mTLS 격리)',
  },
  awaiting_command: {
    color: 'var(--color-text-muted)',
    label: '승인 명령 ID 대기 중 (인증 대기 · mTLS)',
  },
};

export function derivePtyAuthStatus(commandId?: string | null): UiPtyAuthProjectionStatus {
  return commandId && commandId.trim() ? 'ticket_bound' : 'awaiting_command';
}

export function getPtyAuthStatusConfig(status: unknown): PtyAuthStatusStyle {
  if (typeof status === 'string' && Object.hasOwn(PTY_AUTH_STATUS_CONFIG, status)) {
    return PTY_AUTH_STATUS_CONFIG[status as UiPtyAuthProjectionStatus];
  }
  return {
    color: 'var(--color-status-unknown)',
    label: typeof status === 'string' && status.trim() ? `UNKNOWN (${status})` : 'UNKNOWN',
  };
}

export interface TerminalSessionViewProps {
  nodes?: NodeItem[];
  runs?: RunItem[];
  defaultNodeId?: string;
  defaultWorkspaceId?: string;
  projectId?: string;
  initialMode?: 'terminal' | 'ide';
  commandId?: string | null;
  onCreateSessionError?: (err: string) => void;
  initialSessions?: ActiveSessionTab[];
}

export interface ActiveSessionTab {
  id: string;
  title: string;
  nodeId: string;
  shellType: unknown;
  mode: 'terminal' | 'ide';
  workspaceId: string;
}

export const TerminalSessionView: React.FC<TerminalSessionViewProps> = ({
  nodes = [],
  runs = [],
  defaultNodeId,
  defaultWorkspaceId = '',
  projectId = '',
  initialMode = 'terminal',
  commandId,
  onCreateSessionError,
  initialSessions: initialSessionsProp,
}) => {
  const [activeCommandId, setActiveCommandId] = useState<string>(commandId ?? '');
  const [commandInputDraft, setCommandInputDraft] = useState<string>(commandId ?? '');

  useEffect(() => {
    if (commandId !== undefined) {
      const next = commandId ?? '';
      setActiveCommandId(next);
      setCommandInputDraft(next);
    }
  }, [commandId]);

  const eligibleNodes = useMemo(() => {
    return (nodes || []).filter((n) => !n.observationOnly && n.schedulable !== false);
  }, [nodes]);

  const primaryNode = useMemo(() => {
    if (!nodes || nodes.length === 0) return null;
    return (defaultNodeId ? nodes.find((n) => n.id === defaultNodeId) : null) || eligibleNodes[0] || nodes[0];
  }, [nodes, defaultNodeId, eligibleNodes]);

  const initialSessions: ActiveSessionTab[] = useMemo(() => {
    if (initialSessionsProp && initialSessionsProp.length > 0) {
      return initialSessionsProp;
    }
    if (!primaryNode) return [];
    const list: ActiveSessionTab[] = [];
    const isWin = primaryNode.os === 'windows';
    const shell: TerminalShellType = isWin ? 'powershell' : 'bash';

    list.push({
      id: 'sess_init_01',
      title: `${primaryNode.hostname} (${initialMode === 'ide' ? 'IDE' : isWin ? 'PowerShell' : 'Bash'})`,
      nodeId: primaryNode.id,
      shellType: shell,
      mode: initialMode,
      workspaceId: defaultWorkspaceId,
    });

    const secondaryNode = eligibleNodes.find((n) => n.id !== primaryNode.id);
    if (secondaryNode) {
      const secIsWin = secondaryNode.os === 'windows';
      list.push({
        id: 'sess_init_02',
        title: `${secondaryNode.hostname} (${secIsWin ? 'PowerShell' : 'Bash'})`,
        nodeId: secondaryNode.id,
        shellType: secIsWin ? 'powershell' : 'bash',
        mode: 'terminal',
        workspaceId: defaultWorkspaceId,
      });
    }

    return list;
  }, [primaryNode, defaultWorkspaceId, initialMode, eligibleNodes]);

  const [sessions, setSessions] = useState<ActiveSessionTab[]>(initialSessions);
  const [activeSessionId, setActiveSessionId] = useState<string>(
    initialSessions[0]?.id || 'sess_init_01'
  );
  const [sessionError, setSessionError] = useState<string | null>(null);

  // Sync sessions when cluster nodes load asynchronously after initial mount
  useEffect(() => {
    if (sessions.length === 0 && initialSessions.length > 0) {
      setSessions(initialSessions);
      setActiveSessionId(initialSessions[0].id);
    }
  }, [sessions.length, initialSessions]);

  // Backfill workspaceId on sessions when defaultWorkspaceId loads asynchronously
  useEffect(() => {
    if (!defaultWorkspaceId) return;
    setSessions((prev) =>
      prev.some((s) => !s.workspaceId)
        ? prev.map((s) => (s.workspaceId ? s : { ...s, workspaceId: defaultWorkspaceId }))
        : prev
    );
  }, [defaultWorkspaceId]);

  if (!nodes || nodes.length === 0 || !primaryNode) {
    return (
      <div
        data-testid="terminal-session-view-container"
        style={{
          display: 'flex',
          flexDirection: 'column',
          height: '100%',
          backgroundColor: 'var(--color-bg-surface)',
          color: 'var(--color-text-primary)',
        }}
      >
        <div
          id="terminal-empty-nodes-notice"
          data-testid="terminal-empty-nodes-notice"
          role="alert"
          style={{
            padding: '16px',
            backgroundColor: 'var(--color-bg-subtle)',
            color: 'var(--color-text-muted)',
            fontSize: '0.875rem',
            borderBottom: '1px solid var(--color-border-subtle)',
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <span data-testid="terminal-no-nodes-notice">
            ℹ️ 등록된 클러스터 노드가 없습니다. PTY 터미널 세션을 생성할 수 없습니다.
            <span style={{ marginLeft: '8px', color: 'var(--color-status-degraded)', fontSize: '0.8125rem' }}>
              🛠️ <strong>[운영자 조치 필요]</strong>: 클러스터에 등록된 온라인 노드가 없습니다. 인프라 운영자에게 노드 편입(Node 온보딩)을 요청하십시오.
            </span>
          </span>
        </div>
      </div>
    );
  }

  const activeSession =
    sessions.find((s) => s.id === activeSessionId) || sessions[0] || initialSessions[0];
  const activeNode =
    nodes.find((n) => n.id === activeSession.nodeId) || primaryNode;

  const handleCreateSession = (mode: 'terminal' | 'ide', targetNodeId: string) => {
    const node = nodes.find((n) => n.id === targetNodeId) || nodes[0];

    // Observation-only / unschedulable node guard (ADR-028 & ADR-041)
    if (mode === 'terminal' && (node.observationOnly || node.schedulable === false)) {
      const err = `노드 ${node.hostname}은(는) 관측 전용 노드로 대화형 PTY 세션을 생성할 수 없습니다.`;
      setSessionError(err);
      onCreateSessionError?.(err);
      return;
    }

    setSessionError(null);
    const isWin = node.os === 'windows';
    const shellType: TerminalShellType = isWin ? 'powershell' : 'bash';
    const newId = `sess_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
    const newTab: ActiveSessionTab = {
      id: newId,
      title: `${node.hostname} (${mode === 'ide' ? 'IDE' : isWin ? 'PowerShell' : 'Bash'})`,
      nodeId: node.id,
      shellType,
      mode,
      workspaceId: defaultWorkspaceId,
    };

    setSessions((prev) => [...prev, newTab]);
    setActiveSessionId(newId);
  };

  const handleCloseSession = (id: string) => {
    if (sessions.length <= 1) return;
    const remaining = sessions.filter((s) => s.id !== id);
    setSessions(remaining);
    if (activeSessionId === id) {
      setActiveSessionId(remaining[0].id);
    }
  };

  const handleToggleMode = () => {
    const nextMode = activeSession.mode === 'terminal' ? 'ide' : 'terminal';
    setSessions((prev) =>
      prev.map((s) => (s.id === activeSession.id ? { ...s, mode: nextMode } : s))
    );
  };

  const currentShellConfig = getTerminalShellConfig(activeSession.shellType);
  const currentPtyStatusConfig = getPtyAuthStatusConfig(derivePtyAuthStatus(activeCommandId));

  return (
    <div
      data-testid="terminal-session-view-container"
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        width: '100%',
        maxWidth: '100%',
        minWidth: 0,
        boxSizing: 'border-box',
        backgroundColor: 'var(--color-bg-surface)',
        color: 'var(--color-text-primary)',
      }}
    >
      {/* Session Top Bar / Tabs */}
      <div
        role="tablist"
        aria-label="PTY 및 IDE 활성 세션 탭"
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '6px',
          backgroundColor: 'var(--color-bg-subtle)',
          borderBottom: '1px solid var(--color-border-subtle)',
          padding: '4px 12px',
          minHeight: '42px',
          maxWidth: '100%',
          minWidth: 0,
          boxSizing: 'border-box',
        }}
      >
        {/* Tabs */}
        <div style={{ display: 'flex', gap: '4px', overflow: 'auto', flex: '1 1 180px', minWidth: 0, maxWidth: '100%' }}>
          {sessions.map((sess) => {
            const isActive = sess.id === activeSessionId;
            return (
              <div
                key={sess.id}
                role="tab"
                aria-selected={isActive}
                data-testid={`session-tab-${sess.id}`}
                onClick={() => setActiveSessionId(sess.id)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '8px',
                  padding: '6px 12px',
                  backgroundColor: isActive ? 'var(--color-bg-surface)' : 'transparent',
                  borderTop: isActive ? '2px solid var(--color-brand-primary)' : '2px solid transparent',
                  borderRight: '1px solid var(--color-border-subtle)',
                  color: isActive ? 'var(--color-text-primary)' : 'var(--color-text-muted)',
                  fontSize: '0.8125rem',
                  fontWeight: isActive ? 600 : 500,
                  cursor: 'pointer',
                  userSelect: 'none',
                }}
              >
                <span>{sess.mode === 'ide' ? '📝' : sess.shellType === 'powershell' ? '🟦' : '🐧'}</span>
                <span>{sess.title}</span>
                {sessions.length > 1 && (
                  <button
                    type="button"
                    title="세션 종료"
                    data-testid={`close-session-${sess.id}`}
                    onClick={(e) => {
                      e.stopPropagation();
                      handleCloseSession(sess.id);
                    }}
                    style={{
                      background: 'none',
                      border: 'none',
                      color: 'var(--color-text-muted)',
                      cursor: 'pointer',
                      padding: '0 2px',
                      fontSize: '0.75rem',
                    }}
                  >
                    ×
                  </button>
                )}
              </div>
            );
          })}
        </div>

        {/* New Session Controls */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', minWidth: 0, maxWidth: '100%' }}>
          <select
            data-testid="new-session-select"
            onChange={(e) => {
              if (e.target.value) {
                const [mode, nId] = e.target.value.split(':');
                handleCreateSession(mode as 'terminal' | 'ide', nId);
                e.target.value = '';
              }
            }}
            defaultValue=""
            style={{
              padding: '4px 8px',
              fontSize: '0.75rem',
              borderRadius: '4px',
              backgroundColor: 'var(--color-bg-surface)',
              color: 'inherit',
              border: '1px solid var(--color-border-strong)',
              maxWidth: '100%',
              minWidth: 0,
              boxSizing: 'border-box',
            }}
          >
            <option value="" disabled>
              ➕ 새 세션 열기...
            </option>
            {nodes.map((n) => {
              const isObs = n.observationOnly || n.schedulable === false;
              return (
                <option
                  key={`term:${n.id}`}
                  value={`terminal:${n.id}`}
                  disabled={isObs}
                  data-testid={`option-node-${n.id}`}
                >
                  ⌨️ 터미널: {n.hostname} ({n.os === 'windows' ? 'PowerShell' : 'Bash'})
                  {isObs ? ' [관측 전용 - PTY 불가]' : ''}
                </option>
              );
            })}
            <option value={`ide:${primaryNode.id}`} data-testid="option-ide-mode">
              📝 웹 IDE (Monaco Workspace Editor)
            </option>
          </select>
        </div>
      </div>

      {/* Observation node error alert */}
      {sessionError && (
        <div
          role="alert"
          data-testid="terminal-session-error-alert"
          style={{
            padding: '8px 16px',
            backgroundColor: 'var(--color-risk-l3-bg)',
            color: 'var(--color-risk-l3-text)',
            fontSize: '0.8125rem',
            borderBottom: '1px solid var(--color-risk-l3-border)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <span>🚫 {sessionError}</span>
          <button
            type="button"
            onClick={() => setSessionError(null)}
            style={{
              background: 'none',
              border: 'none',
              color: 'var(--color-risk-l3-text)',
              cursor: 'pointer',
              fontSize: '0.875rem',
            }}
          >
            ✕
          </button>
        </div>
      )}

      {/* Session Header Info */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '8px',
          padding: '8px 16px',
          backgroundColor: 'var(--color-bg-subtle)',
          borderBottom: '1px solid var(--color-border-subtle)',
          fontSize: '0.75rem',
          color: 'var(--color-text-muted)',
          maxWidth: '100%',
          minWidth: 0,
          boxSizing: 'border-box',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap', minWidth: 0, overflowWrap: 'anywhere' }}>
          <span>
            대상 노드:{' '}
            <strong
              data-testid="active-node-hostname"
              style={{ color: 'var(--color-text-primary)' }}
            >
              {activeNode.hostname}
            </strong>{' '}
            ({activeNode.ipAddress || '127.0.0.1'})
          </span>
          <span>
            쉘 유형:{' '}
            <strong
              data-testid="active-shell-type"
              style={{ color: currentShellConfig.color }}
            >
              {currentShellConfig.label}
            </strong>
          </span>
          <span>
            인증 방식:{' '}
            <strong
              data-testid="pty-ticket-badge"
              style={{ color: currentPtyStatusConfig.color }}
            >
              {currentPtyStatusConfig.label}
            </strong>
          </span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', minWidth: 0, maxWidth: '100%' }}>
          {runs && runs.length > 0 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '4px', minWidth: 0, maxWidth: '100%' }}>
              <span style={{ fontSize: '0.6875rem' }}>승인 Run:</span>
              <select
                data-testid="terminal-run-select"
                value={activeCommandId}
                onChange={(e) => {
                  const val = e.target.value;
                  setActiveCommandId(val);
                  setCommandInputDraft(val);
                }}
                style={{
                  backgroundColor: 'var(--color-bg-surface)',
                  border: '1px solid var(--color-border-strong)',
                  borderRadius: '4px',
                  color: 'var(--color-text-primary)',
                  fontSize: '0.6875rem',
                  padding: '2px 6px',
                  maxWidth: '100%',
                  minWidth: 0,
                  boxSizing: 'border-box',
                }}
              >
                <option value="">-- 승인 Run 선택 --</option>
                {runs.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.id} ({r.state})
                  </option>
                ))}
              </select>
            </div>
          )}
          <div style={{ display: 'flex', alignItems: 'center', gap: '4px', minWidth: 0, maxWidth: '100%' }}>
            <span style={{ fontSize: '0.6875rem' }}>명령 ID:</span>
            <input
              type="text"
              data-testid="terminal-command-id-input"
              value={commandInputDraft}
              onChange={(e) => {
                const raw = e.target.value;
                setCommandInputDraft(raw);
                const trimmed = raw.trim();
                if (!trimmed) {
                  setActiveCommandId('');
                } else if (isCanonicalCommandUuid(trimmed)) {
                  setActiveCommandId(trimmed);
                }
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  setActiveCommandId(commandInputDraft.trim());
                }
              }}
              placeholder="승인 commandId..."
              style={{
                backgroundColor: 'var(--color-bg-surface)',
                border: '1px solid var(--color-border-strong)',
                borderRadius: '4px',
                color: 'var(--color-text-primary)',
                fontSize: '0.6875rem',
                padding: '2px 6px',
                width: '130px',
                maxWidth: '100%',
                minWidth: 0,
                boxSizing: 'border-box',
              }}
            />
          </div>
          <button
            type="button"
            data-testid="switch-mode-btn"
            onClick={handleToggleMode}
            style={{
              padding: '2px 8px',
              borderRadius: '4px',
              backgroundColor: 'var(--color-brand-subtle)',
              border: '1px solid var(--color-brand-primary)',
              color: 'var(--color-brand-hover)',
              fontSize: '0.6875rem',
              cursor: 'pointer',
            }}
          >
            {activeSession.mode === 'terminal' ? '📝 IDE 모드로 전환' : '⌨️ PTY 터미널로 전환'}
          </button>
        </div>
      </div>

      {/* Session Active Body */}
      <div style={{ flex: 1, overflow: 'hidden', display: 'flex', flexDirection: 'column', minWidth: 0, maxWidth: '100%' }}>
        {activeSession.mode === 'terminal' ? (
          <div
            data-testid="active-terminal-container"
            style={{ flex: 1, padding: '16px', overflow: 'auto', backgroundColor: 'var(--color-bg-surface)', minWidth: 0, maxWidth: '100%', boxSizing: 'border-box' }}
          >
            <WebTerminal
              workspaceId={activeSession.workspaceId}
              commandId={activeCommandId.trim() ? activeCommandId.trim() : null}
            />
          </div>
        ) : (
          <div data-testid="active-ide-container" style={{ flex: 1, overflow: 'auto', backgroundColor: 'var(--color-bg-surface)', minWidth: 0, maxWidth: '100%', boxSizing: 'border-box' }}>
            <MonacoWorkspaceEditor
              workspaceId={activeSession.workspaceId}
              projectId={projectId}
            />
          </div>
        )}
      </div>
    </div>
  );
};
