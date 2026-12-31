import React, { useEffect, useMemo, useRef, useState } from 'react';
import { nodePlacement, placementStopReason } from '@/shared/api/nodeObservation';
import { fetchWorkspaceStart } from '@/shared/api/workspaceStart';
import {
  PLACEHOLDER_COMMAND_ID,
  WebTerminal,
  isAuthorizedCommandId,
  type WebTerminalConnectionStatus,
} from '@/features/terminal/WebTerminal';
import { useRunCommand } from '@/features/terminal/useRunCommand';
import { ConnectedWorkspaceEditor } from '@/features/editor/ConnectedWorkspaceEditor';
import { NodeItem, RunItem, WorkspaceItem } from '@/contracts/types';
import { TerminalShellType } from '@/contracts/virtualFabric';
import { isCanonicalCommandUuid } from '@/shared/api/terminalTicket';
import { TerminalSessionBindingNotice } from './TerminalSessionBindingNotice';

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

export const UI_PTY_AUTH_PROJECTION_STATUSES = ['ticket_bound', 'awaiting_ticket', 'awaiting_command'] as const;
export type UiPtyAuthProjectionStatus = typeof UI_PTY_AUTH_PROJECTION_STATUSES[number];

export interface PtyAuthStatusStyle {
  color: string;
  label: string;
}

export const PTY_AUTH_STATUS_CONFIG: Record<UiPtyAuthProjectionStatus, PtyAuthStatusStyle> = {
  ticket_bound: {
    color: 'var(--color-status-degraded)',
    label: '30초 1회용 티켓으로 연결됨',
  },
  awaiting_ticket: {
    color: 'var(--color-text-muted)',
    label: '명령 선택됨 · 아직 연결되지 않음',
  },
  awaiting_command: {
    color: 'var(--color-text-muted)',
    label: '승인 명령 ID 대기 중 (인증 대기 · mTLS)',
  },
};

/** Only the server's answer over the open connection proves that the ticket was accepted. */
export function derivePtyAuthStatus(commandId?: string | null, connected = false): UiPtyAuthProjectionStatus {
  if (!commandId || !commandId.trim()) return 'awaiting_command';
  return connected ? 'ticket_bound' : 'awaiting_ticket';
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
  workspaces?: WorkspaceItem[];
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

const KNOWN_TERMINAL_SHELLS = new Set<TerminalShellType>(['powershell', 'bash', 'zsh', 'cmd']);

/**
 * The server attaches a terminal to an approved Run and checks it again. The screen refuses only a
 * Node the server refused; one it said nothing about may ask. An open terminal outlives one late report.
 */
function isNodePtyEligible(node: NodeItem, openNodeId: string | null): boolean {
  if (nodePlacement(node).state !== 'blocked') return true;
  return node.id === openNodeId && node.availabilityReason === 'heartbeat-stale' && node.killSwitchEngaged !== true;
}

/** A Workspace without a Node runs where the server places it, so no single Node may be named. */
function sessionNodeName(node: NodeItem, workspace: WorkspaceItem | null | undefined, nodeCount: number): string {
  return nodeCount > 1 && node.telemetryUnavailable && workspace && !workspace.targetNodeId
    ? '서버가 배정한 기기' : node.hostname;
}

function deriveShellTypeForNode(
  node: NodeItem,
  workspace?: WorkspaceItem | null
): TerminalShellType {
  const tool = workspace?.toolName?.trim().toLowerCase();
  if (tool && KNOWN_TERMINAL_SHELLS.has(tool as TerminalShellType)) {
    return tool as TerminalShellType;
  }
  return node.os === 'windows' ? 'powershell' : 'bash';
}

function formatShellDisplayName(shell: TerminalShellType): string {
  if (shell === 'powershell') return 'PowerShell';
  if (shell === 'bash') return 'Bash';
  if (shell === 'zsh') return 'Zsh';
  return 'CMD';
}

function findReadyWorkspaceForNode(
  nodeId: string,
  workspaces: WorkspaceItem[],
  preferredWorkspaceId?: string,
  allowUnbound = false
): WorkspaceItem | null {
  const exactMatches = workspaces.filter(
    (w) => w.status === 'ready' && w.targetNodeId === nodeId
  );
  if (exactMatches.length > 0) {
    if (preferredWorkspaceId) {
      const preferred = exactMatches.find((w) => w.id === preferredWorkspaceId);
      if (preferred) return preferred;
    }
    return exactMatches[0];
  }
  if (allowUnbound) {
    const unboundMatches = workspaces.filter(
      (w) => w.status === 'ready' && (w.targetNodeId === null || w.targetNodeId === undefined)
    );
    if (unboundMatches.length > 0) {
      if (preferredWorkspaceId) {
        const preferred = unboundMatches.find((w) => w.id === preferredWorkspaceId);
        if (preferred) return preferred;
      }
      return unboundMatches[0];
    }
  }
  return null;
}

export const TerminalSessionView: React.FC<TerminalSessionViewProps> = ({
  nodes = [],
  workspaces,
  runs = [],
  defaultNodeId,
  defaultWorkspaceId = '',
  projectId = '',
  initialMode = 'terminal',
  commandId,
  onCreateSessionError,
  initialSessions: initialSessionsProp,
}) => {
  const hasWorkspaceCatalog = workspaces !== undefined;
  const workspaceList = workspaces ?? [];
  const initialAuthorizedCommand = isAuthorizedCommandId(commandId) ? commandId.trim() : '';

  const [activeCommandId, setActiveCommandId] = useState<string>(initialAuthorizedCommand);
  const [commandInputDraft, setCommandInputDraft] = useState<string>(initialAuthorizedCommand);
  const [commandValidationError, setCommandValidationError] = useState<string | null>(null);
  const [connectionStatus, setConnectionStatus] = useState<WebTerminalConnectionStatus>('disconnected');
  // Start with the newest running Run, then keep it: a later Run must not take over an open terminal.
  const [pickedRunId, setPickedRunId] = useState<string | null>(null);
  const newestRunning = [...runs].reverse().find((run) => run.state === 'running')?.id;
  useEffect(() => {
    if (newestRunning) setPickedRunId((picked) => picked ?? newestRunning);
  }, [newestRunning]);
  const selectedRunId = pickedRunId ?? '';
  // The server refuses a terminal in any Workspace but the Run's own; with several, ask which one it is.
  const [runWorkspace, setRunWorkspace] = useState<{ runId: string; workspaceId: string | null } | null>(null);
  const asksRunWorkspace = commandId === undefined && Boolean(projectId && selectedRunId) &&
    (workspaces ?? []).filter((w) => w.status === 'ready').length > 1;
  const runWorkspaceSettled = !asksRunWorkspace || runWorkspace?.runId === selectedRunId;
  const runWorkspaceId = runWorkspace?.runId === selectedRunId ? runWorkspace.workspaceId : null;
  useEffect(() => {
    if (runWorkspaceSettled) return;
    let active = true;
    const settle = (workspaceId: string | null) => { if (active) setRunWorkspace({ runId: selectedRunId, workspaceId }); };
    fetchWorkspaceStart(projectId, selectedRunId).then(
      (view) => settle(view.run.runId === selectedRunId ? view.workload.workspaceId : null), () => settle(null));
    return () => { active = false; };
  }, [projectId, selectedRunId, runWorkspaceSettled]);
  const runCommand = useRunCommand(projectId, commandId === undefined ? selectedRunId : null);
  const hasManualTabSelectionRef = useRef<boolean>(false);
  // Nodes whose tab the person closed: a refreshed list must not open it again.
  const closedNodeIdsRef = useRef<Set<string>>(new Set());

  const commitCommandDraft = (raw: string, showValidationOnInvalid: boolean) => {
    const trimmed = raw.trim();
    if (!trimmed) {
      setActiveCommandId('');
      setCommandValidationError(null);
      return;
    }
    if (trimmed === PLACEHOLDER_COMMAND_ID) {
      setActiveCommandId('');
      if (showValidationOnInvalid) {
        setCommandValidationError(
          '예약된 자리표시자 명령 ID는 사용할 수 없습니다. 실제 승인된 commandId UUID(36자)를 입력하십시오.'
        );
      }
      return;
    }
    if (isCanonicalCommandUuid(trimmed)) {
      setActiveCommandId(trimmed);
      setCommandValidationError(null);
      return;
    }
    setActiveCommandId('');
    if (showValidationOnInvalid) {
      setCommandValidationError(
        `명령 ID는 RFC 4122 UUID(36자) 형식이어야 합니다. (현재 ${trimmed.length}자 입력 — 티켓 발급 요청을 차단했습니다)`
      );
    }
  };

  useEffect(() => {
    if (commandId !== undefined) {
      const next = isAuthorizedCommandId(commandId) ? commandId.trim() : '';
      setActiveCommandId(next);
      setCommandInputDraft(next);
      setCommandValidationError(null);
    }
  }, [commandId]);

  useEffect(() => {
    if (commandId !== undefined || !selectedRunId) return;
    // Hold a found command until its Workspace is known; an unfound one always clears the earlier Run's.
    if (!runWorkspaceSettled && runCommand.commandId) return;
    setActiveCommandId(runCommand.commandId ?? '');
    setCommandInputDraft(runCommand.commandId ?? '');
    setCommandValidationError(null);
  }, [commandId, selectedRunId, runWorkspaceSettled, runCommand.commandId]);

  const [openNodeId, setOpenNodeId] = useState<string | null>(null);
  const eligibleNodes = useMemo(() => {
    return (nodes || []).filter((n) =>
      isNodePtyEligible(n, openNodeId)
    );
  }, [nodes, openNodeId]);

  const primaryNode = useMemo(() => {
    if (eligibleNodes.length === 0) return null;
    if (hasWorkspaceCatalog) {
      const preferredDefault = defaultNodeId
        ? eligibleNodes.find(
            (n) =>
              n.id === defaultNodeId &&
              Boolean(
                findReadyWorkspaceForNode(
                  n.id,
                  workspaceList,
                  defaultWorkspaceId,
                  isNodePtyEligible(n, openNodeId)
                )
              )
          )
        : null;
      if (preferredDefault) return preferredDefault;

      const firstWithReadyWorkspace = eligibleNodes.find((n) =>
        Boolean(
          findReadyWorkspaceForNode(
            n.id,
            workspaceList,
            defaultWorkspaceId,
            isNodePtyEligible(n, openNodeId)
          )
        )
      );
      if (firstWithReadyWorkspace) return firstWithReadyWorkspace;
    }
    return (
      (defaultNodeId ? eligibleNodes.find((n) => n.id === defaultNodeId) : null) ||
      eligibleNodes[0]
    );
  }, [eligibleNodes, hasWorkspaceCatalog, defaultNodeId, workspaceList, defaultWorkspaceId]);

  const initialSessions: ActiveSessionTab[] = useMemo(() => {
    if (initialSessionsProp && initialSessionsProp.length > 0) {
      return initialSessionsProp;
    }
    if (!primaryNode) return [];
    const list: ActiveSessionTab[] = [];
    const primaryWs = hasWorkspaceCatalog
      ? findReadyWorkspaceForNode(
          primaryNode.id,
          workspaceList,
          defaultWorkspaceId,
          isNodePtyEligible(primaryNode, openNodeId)
        )
      : null;
    const primaryShell = deriveShellTypeForNode(primaryNode, primaryWs);

    list.push({
      id: 'sess_init_01',
      title: `${sessionNodeName(primaryNode, primaryWs, nodes.length)} (${
        initialMode === 'ide' ? 'IDE' : formatShellDisplayName(primaryShell)
      })`,
      nodeId: primaryNode.id,
      shellType: primaryShell,
      mode: initialMode,
      workspaceId: hasWorkspaceCatalog ? primaryWs?.id || '' : defaultWorkspaceId,
    });

    const secondaryNodes = eligibleNodes.filter((n) => n.id !== primaryNode.id);
    const orderedSecondary = hasWorkspaceCatalog
      ? [
          ...secondaryNodes.filter((n) =>
            Boolean(findReadyWorkspaceForNode(n.id, workspaceList))
          ),
          ...secondaryNodes.filter(
            (n) => !findReadyWorkspaceForNode(n.id, workspaceList)
          ),
        ]
      : secondaryNodes;
    const secondaryNode = orderedSecondary[0];
    if (secondaryNode) {
      const secWs = hasWorkspaceCatalog
        ? findReadyWorkspaceForNode(secondaryNode.id, workspaceList)
        : null;
      const secShell = deriveShellTypeForNode(secondaryNode, secWs);
      list.push({
        id: 'sess_init_02',
        title: `${secondaryNode.hostname} (${formatShellDisplayName(secShell)})`,
        nodeId: secondaryNode.id,
        shellType: secShell,
        mode: 'terminal',
        workspaceId: hasWorkspaceCatalog ? secWs?.id || '' : defaultWorkspaceId,
      });
    }

    return list;
  }, [
    initialSessionsProp,
    primaryNode,
    hasWorkspaceCatalog,
    workspaceList,
    defaultWorkspaceId,
    initialMode,
    eligibleNodes,
  ]);

  const [sessions, setSessions] = useState<ActiveSessionTab[]>(initialSessions);
  const [activeSessionId, setActiveSessionId] = useState<string>(
    initialSessions[0]?.id || 'sess_init_01'
  );
  const [sessionError, setSessionError] = useState<string | null>(null);

  // Sync and re-evaluate tabs when cluster nodes or workspaces update asynchronously
  useEffect(() => {
    if (initialSessionsProp && initialSessionsProp.length > 0) {
      return;
    }

    if (eligibleNodes.length === 0) {
      setSessions((prev) => {
        const ideOnly = prev.filter((s) => s.mode === 'ide');
        return ideOnly.length === prev.length ? prev : ideOnly;
      });
      return;
    }

    setSessions((prev) => {
      if (prev.length === 0) {
        return initialSessions;
      }

      const eligibleById = new Map(eligibleNodes.map((n) => [n.id, n]));
      let changed = false;

      // Drop terminal sessions whose node is no longer eligible
      const filtered: ActiveSessionTab[] = [];
      for (const tab of prev) {
        const node = eligibleById.get(tab.nodeId);
        if (tab.mode === 'terminal' && !node) {
          changed = true;
          continue;
        }
        if (hasWorkspaceCatalog && node) {
          const matchedWs = findReadyWorkspaceForNode(
            node.id,
            workspaceList,
            tab.workspaceId || defaultWorkspaceId,
            isNodePtyEligible(node, openNodeId)
          );
          const nextWorkspaceId = matchedWs?.id || '';
          const nextShell = deriveShellTypeForNode(node, matchedWs);
          const nextTitle = `${sessionNodeName(node, matchedWs, nodes.length)} (${
            tab.mode === 'ide' ? 'IDE' : formatShellDisplayName(nextShell)
          })`;
          if (
            tab.workspaceId !== nextWorkspaceId ||
            tab.shellType !== nextShell ||
            tab.title !== nextTitle
          ) {
            changed = true;
            filtered.push({
              ...tab,
              workspaceId: nextWorkspaceId,
              shellType: nextShell,
              title: nextTitle,
            });
            continue;
          }
        } else if (!hasWorkspaceCatalog && defaultWorkspaceId && !tab.workspaceId && node) {
          changed = true;
          filtered.push({ ...tab, workspaceId: defaultWorkspaceId });
          continue;
        }
        filtered.push(tab);
      }

      // Ensure an eligible node that now has a matching ready workspace has a tab
      if (hasWorkspaceCatalog) {
        for (const node of eligibleNodes) {
          const matchedWs = findReadyWorkspaceForNode(node.id, workspaceList);
          if (matchedWs && !closedNodeIdsRef.current.has(node.id) && !filtered.some((t) => t.nodeId === node.id)) {
            const shell = deriveShellTypeForNode(node, matchedWs);
            changed = true;
            filtered.push({
              id: `sess_node_${node.id}`,
              title: `${node.hostname} (${formatShellDisplayName(shell)})`,
              nodeId: node.id,
              shellType: shell,
              mode: 'terminal',
              workspaceId: matchedWs.id,
            });
          }
        }
      }

      if (filtered.length === 0 && initialSessions.length > 0) {
        return initialSessions;
      }
      return changed ? filtered : prev;
    });
  }, [
    initialSessionsProp,
    eligibleNodes,
    initialSessions,
    hasWorkspaceCatalog,
    workspaceList,
    defaultWorkspaceId,
  ]);

  // Keep activeSessionId bound to an eligible tab with a matching ready workspace
  // when async updates arrive before the user has manually selected a tab.
  useEffect(() => {
    if (sessions.length === 0) return;
    const current = sessions.find((s) => s.id === activeSessionId);
    if (!current) {
      const preferred =
        (hasWorkspaceCatalog ? sessions.find((s) => Boolean(s.workspaceId)) : null) ||
        sessions[0];
      setActiveSessionId(preferred.id);
      return;
    }
    if (hasWorkspaceCatalog && !hasManualTabSelectionRef.current && !current.workspaceId) {
      const readyTab = sessions.find((s) => s.mode === 'terminal' && Boolean(s.workspaceId));
      if (readyTab && readyTab.id !== current.id) {
        setActiveSessionId(readyTab.id);
      }
    }
  }, [sessions, activeSessionId, hasWorkspaceCatalog]);

  if (!nodes || nodes.length === 0) {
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
    sessions.find((s) => s.id === activeSessionId) || sessions[0] || null;
  const activeNode = activeSession
    ? nodes.find((n) => n.id === activeSession.nodeId) || null
    : null;
  const connectedNodeId = connectionStatus === 'connected' && activeSession?.mode === 'terminal' ? activeSession.nodeId : null;
  if (connectedNodeId !== openNodeId) setOpenNodeId(connectedNodeId);
  const activeNodeEligible = Boolean(
    activeNode && isNodePtyEligible(activeNode, openNodeId)
  );
  const matchedActiveWorkspace =
    hasWorkspaceCatalog && activeNode && activeNodeEligible
      ? findReadyWorkspaceForNode(
          activeNode.id,
          workspaceList,
          runWorkspaceId || activeSession?.workspaceId || defaultWorkspaceId,
          isNodePtyEligible(activeNode, openNodeId)
        )
      : null;
  const resolvedWorkspaceId = hasWorkspaceCatalog
    ? matchedActiveWorkspace?.id || ''
    : activeSession?.workspaceId || defaultWorkspaceId;
  const resolvedShellType =
    initialSessionsProp && initialSessionsProp.length > 0
      ? activeSession?.shellType
      : activeNode && hasWorkspaceCatalog
      ? deriveShellTypeForNode(activeNode, matchedActiveWorkspace)
      : activeSession?.shellType;

  let bindingUnavailableTitle: string | null = null;
  let bindingUnavailableDetail: string | null = null;
  if (!activeSession || activeSession.mode === 'terminal') {
    if (eligibleNodes.length === 0) {
      bindingUnavailableTitle = '대화형 PTY 연결 불가: 스케줄 가능한 실행 노드가 없습니다.';
      bindingUnavailableDetail =
        `${placementStopReason(nodes, true) ?? '서버가 새 작업을 받지 않는 노드뿐입니다.'} 터미널 연결을 요청하지 않았습니다.`;
    } else if (!activeNode || !activeNodeEligible) {
      bindingUnavailableTitle = '대화형 PTY 연결 불가: 선택된 노드는 PTY 세션을 지원하지 않습니다.';
      bindingUnavailableDetail =
        `${activeNode ? `${nodePlacement(activeNode).reason}. ` : ''}다른 노드를 선택하십시오. 터미널 연결을 요청하지 않았습니다.`;
    } else if (hasWorkspaceCatalog && !matchedActiveWorkspace) {
      bindingUnavailableTitle = `대화형 PTY 연결 불가: 노드 ${activeNode.hostname}에 준비(ready)된 워크스페이스가 없습니다.`;
      bindingUnavailableDetail =
        '표시된 노드와 일치하는 ready 상태 워크스페이스가 확인될 때까지 PTY 티켓 발급 요청을 차단합니다. 다른 준비된 노드 탭을 선택하거나 워크스페이스 준비 완료를 기다리십시오.';
    }
  }

  /** Why a terminal cannot be opened on this Node, or null. Without a ready Workspace nothing could be asked. */
  const terminalRefusal = (node: NodeItem): string | null => {
    if (!isNodePtyEligible(node, openNodeId)) return nodePlacement(node).reason;
    return hasWorkspaceCatalog && !findReadyWorkspaceForNode(node.id, workspaceList, defaultWorkspaceId, true)
      ? '이 기기에서 쓸 준비된 워크스페이스가 없음' : null;
  };

  const handleCreateSession = (mode: 'terminal' | 'ide', targetNodeId: string) => {
    const node = nodes.find((n) => n.id === targetNodeId) || nodes[0];

    // Observation-only / unschedulable node guard (ADR-028 & ADR-041)
    const refusal = mode === 'terminal' ? terminalRefusal(node) : null;
    if (refusal) {
      const err = node.observationOnly
        ? `노드 ${node.hostname}은(는) 관측 전용 노드로 대화형 PTY 세션을 생성할 수 없습니다.`
        : `노드 ${node.hostname}에는 터미널을 열 수 없습니다: ${refusal}`;
      setSessionError(err);
      onCreateSessionError?.(err);
      return;
    }

    hasManualTabSelectionRef.current = true;
    setSessionError(null);
    const matchedWs = hasWorkspaceCatalog
      ? findReadyWorkspaceForNode(
          node.id,
          workspaceList,
          defaultWorkspaceId,
          isNodePtyEligible(node, openNodeId)
        )
      : null;
    const shellType = deriveShellTypeForNode(node, matchedWs);
    const newId = `sess_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
    const newTab: ActiveSessionTab = {
      id: newId,
      title: `${sessionNodeName(node, matchedWs, nodes.length)} (${
        mode === 'ide' ? 'IDE' : formatShellDisplayName(shellType)
      })`,
      nodeId: node.id,
      shellType,
      mode,
      workspaceId: hasWorkspaceCatalog ? matchedWs?.id || '' : defaultWorkspaceId,
    };

    closedNodeIdsRef.current.delete(node.id);
    setSessions((prev) => [...prev, newTab]);
    setActiveSessionId(newId);
  };

  const handleCloseSession = (id: string) => {
    if (sessions.length <= 1) return;
    hasManualTabSelectionRef.current = true;
    const remaining = sessions.filter((s) => s.id !== id);
    const closed = sessions.find((s) => s.id === id);
    if (closed && !remaining.some((s) => s.nodeId === closed.nodeId)) closedNodeIdsRef.current.add(closed.nodeId);
    setSessions(remaining);
    if (activeSessionId === id) {
      setActiveSessionId(remaining[0].id);
    }
  };

  const handleToggleMode = () => {
    if (!activeSession) return;
    const nextMode = activeSession.mode === 'terminal' ? 'ide' : 'terminal';
    setSessions((prev) =>
      prev.map((s) => (s.id === activeSession.id ? { ...s, mode: nextMode } : s))
    );
  };

  const currentShellConfig = getTerminalShellConfig(resolvedShellType);
  const currentPtyStatusConfig = getPtyAuthStatusConfig(
    derivePtyAuthStatus(activeCommandId, activeSession?.mode !== 'ide' && connectionStatus === 'connected'));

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
                onClick={() => {
                  hasManualTabSelectionRef.current = true;
                  setActiveSessionId(sess.id);
                }}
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
              const refusal = terminalRefusal(n);
              return (
                <option
                  key={`term:${n.id}`}
                  value={`terminal:${n.id}`}
                  disabled={refusal !== null}
                  data-testid={`option-node-${n.id}`}
                >
                  ⌨️ 터미널: {n.hostname} ({n.os === 'windows' ? 'PowerShell' : 'Bash'})
                  {refusal ? ` [연결 불가 - ${refusal}]` : ''}
                </option>
              );
            })}
            <option value={`ide:${primaryNode?.id ?? nodes[0].id}`} data-testid="option-ide-mode">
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
              {activeNode ? sessionNodeName(activeNode, matchedActiveWorkspace, nodes.length) : '이용 가능한 PTY 노드 없음'}
            </strong>{' '}
            ({activeNode?.ipAddress || '미할당'})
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
                value={selectedRunId}
                onChange={(e) => {
                  setPickedRunId(e.target.value);
                  setCommandInputDraft('');
                  commitCommandDraft('', false);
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
                commitCommandDraft(raw, Boolean(commandValidationError));
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  commitCommandDraft(commandInputDraft, true);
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
            {activeSession?.mode === 'ide' ? '⌨️ PTY 터미널로 전환' : '📝 IDE 모드로 전환'}
          </button>
        </div>
      </div>

      {runCommand.message && activeSession?.mode !== 'ide' && (
        <p role="status" data-testid="terminal-run-command-status">{runCommand.message}</p>
      )}
      <TerminalSessionBindingNotice
        commandValidationError={commandValidationError}
        onDismissCommandValidationError={() => setCommandValidationError(null)}
        bindingUnavailableTitle={null}
        bindingUnavailableDetail={null}
      />

      {/* Session Active Body */}
      <div style={{ flex: 1, overflow: 'hidden', display: 'flex', flexDirection: 'column', minWidth: 0, maxWidth: '100%' }}>
        {activeSession?.mode === 'ide' ? (
          <div data-testid="active-ide-container" style={{ flex: 1, overflow: 'auto', backgroundColor: 'var(--color-bg-surface)', minWidth: 0, maxWidth: '100%', boxSizing: 'border-box' }}>
            <ConnectedWorkspaceEditor
              runId={selectedRunId || undefined}
              workspaceId={resolvedWorkspaceId}
              projectId={projectId}
            />
          </div>
        ) : (
          <div
            data-testid="active-terminal-container"
            style={{ flex: 1, padding: '16px', overflow: 'auto', backgroundColor: 'var(--color-bg-surface)', minWidth: 0, maxWidth: '100%', boxSizing: 'border-box' }}
          >
            {bindingUnavailableTitle ? (
              <TerminalSessionBindingNotice
                commandValidationError={null}
                bindingUnavailableTitle={bindingUnavailableTitle}
                bindingUnavailableDetail={bindingUnavailableDetail}
              />
            ) : (
              <WebTerminal
                workspaceId={resolvedWorkspaceId}
                commandId={activeCommandId.trim() ? activeCommandId.trim() : null}
                onStatusChange={setConnectionStatus}
                runEnded={runCommand.commandId && activeCommandId.trim() === runCommand.commandId ? runCommand.ended : undefined}
                runCancelled={activeCommandId.trim() === runCommand.commandId && runCommand.cancelled}
              />
            )}
          </div>
        )}
      </div>
    </div>
  );
};
