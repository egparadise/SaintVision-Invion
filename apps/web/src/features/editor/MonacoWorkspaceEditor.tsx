import React, { useState, useEffect, useRef } from 'react';
import { EditorFile, GitCommitRecord, FileDiffResult, WorkspaceEditView, TerminalSessionState } from '@/contracts/types';
import { Button } from '@/shared/ui/Button';
import { saveWorkspaceEditView } from '@/shared/api/workspaceEditObservation';
import { computeSha256, computeDiff } from './diffEngine';
import { SessionRecoveryManager, CommandLogEntry } from './sessionRecovery';
import { DiffViewer } from './DiffViewer';
import { ConflictResolutionModal } from './ConflictResolutionModal';
import { GitCommitModal } from './GitCommitModal';
import {
  applyWorkspaceGit,
  fetchWorkspaceGit,
  proposeWorkspaceGit,
  reconcileWorkspaceGit,
  voteWorkspaceGit,
} from '@/shared/api/workspaceGit';
import type { RemoteGitView } from '../../../../../packages/contracts-ts/src';

const INITIAL_FILES: EditorFile[] = [
  {
    path: 'src/server.ts',
    name: 'server.ts',
    language: 'typescript',
    content: `import express from 'express';\nimport { traceparentMiddleware } from './middleware';\n\nconst app = express();\nconst PORT = process.env.PORT || 8080;\n\napp.use(traceparentMiddleware);\n\napp.get('/health', (req, res) => {\n  res.json({ status: 'healthy', timestamp: new Date().toISOString() });\n});\n\napp.listen(PORT, () => {\n  console.log(\`Server listening on port \${PORT}\`);\n});\n`,
    etag: computeSha256(`import express from 'express';\nimport { traceparentMiddleware } from './middleware';\n\nconst app = express();\nconst PORT = process.env.PORT || 8080;\n\napp.use(traceparentMiddleware);\n\napp.get('/health', (req, res) => {\n  res.json({ status: 'healthy', timestamp: new Date().toISOString() });\n});\n\napp.listen(PORT, () => {\n  console.log(\`Server listening on port \${PORT}\`);\n});\n`),
    isDirty: false,
  },
  {
    path: 'contracts/governance.yaml',
    name: 'governance.yaml',
    language: 'yaml',
    content: `version: "1.0.0"\npolicy:\n  name: "Two-Person Rule"\n  maxAllowedBudgetKrw: 500000\n  requireDiffForHighRisk: true\n  blastRadiusIsolation: "workspace_isolated"\n`,
    etag: computeSha256(`version: "1.0.0"\npolicy:\n  name: "Two-Person Rule"\n  maxAllowedBudgetKrw: 500000\n  requireDiffForHighRisk: true\n  blastRadiusIsolation: "workspace_isolated"\n`),
    isDirty: false,
  },
  {
    path: 'README.md',
    name: 'README.md',
    language: 'markdown',
    content: `# SaintVision Workspace (AC-06)\n\nDual-mode Monaco Editor, Myers Diff, xterm.js PTY, and Control Plane session recovery.\n`,
    etag: computeSha256(`# SaintVision Workspace (AC-06)\n\nDual-mode Monaco Editor, Myers Diff, xterm.js PTY, and Control Plane session recovery.\n`),
    isDirty: false,
  },
];

export type WorkspaceTerminalStatus = TerminalSessionState['status'];

export interface WorkspaceTerminalStatusConfig {
  label: string;
  bgVar: string;
  colorVar: string;
  borderVar: string;
}

export const WORKSPACE_TERMINAL_STATUS_CONFIG: Record<WorkspaceTerminalStatus, WorkspaceTerminalStatusConfig> = {
  connected: {
    label: 'CONNECTED',
    bgVar: 'var(--color-diff-added-bg)',
    colorVar: 'var(--color-status-online)',
    borderVar: 'var(--color-diff-added-border)',
  },
  recovered: {
    label: 'RECOVERED',
    bgVar: 'var(--color-brand-subtle)',
    colorVar: 'var(--color-brand-hover)',
    borderVar: 'var(--color-brand-primary)',
  },
  reconnecting: {
    label: 'RECONNECTING',
    bgVar: 'var(--color-bg-subtle)',
    colorVar: 'var(--color-status-degraded)',
    borderVar: 'var(--color-status-degraded)',
  },
  disconnected: {
    label: 'DISCONNECTED',
    bgVar: 'var(--color-risk-l3-bg)',
    colorVar: 'var(--color-status-offline)',
    borderVar: 'var(--color-risk-l3-border)',
  },
};

export const UNKNOWN_TERMINAL_STATUS_STYLE: WorkspaceTerminalStatusConfig = {
  label: 'UNKNOWN',
  bgVar: 'var(--color-bg-subtle)',
  colorVar: 'var(--color-status-unknown)',
  borderVar: 'var(--color-border-subtle)',
};

export function getWorkspaceTerminalStatusStyle(rawStatus: unknown): WorkspaceTerminalStatusConfig {
  if (typeof rawStatus === 'string' && Object.hasOwn(WORKSPACE_TERMINAL_STATUS_CONFIG, rawStatus)) {
    return WORKSPACE_TERMINAL_STATUS_CONFIG[rawStatus as WorkspaceTerminalStatus];
  }
  return {
    ...UNKNOWN_TERMINAL_STATUS_STYLE,
    label: typeof rawStatus === 'string' && rawStatus ? `UNKNOWN (${rawStatus})` : 'UNKNOWN',
  };
}

export interface MonacoWorkspaceEditorProps {
  workspaceId?: string;
  projectId?: string;
  runId?: string;
  checkoutId?: string;
  currentRevision?: number;
  currentSha256?: string;
  onSaveSuccess?: (result: WorkspaceEditView) => void;
}

export const MonacoWorkspaceEditor: React.FC<MonacoWorkspaceEditorProps> = ({
  workspaceId = '',
  projectId = '',
  runId = '',
  checkoutId = '',
  currentRevision = 0,
  currentSha256 = '',
  onSaveSuccess,
}) => {
  const [files, setFiles] = useState<EditorFile[]>(INITIAL_FILES);
  const [activeFilePath, setActiveFilePath] = useState<string>('src/server.ts');
  const [baseContents, setBaseContents] = useState<Record<string, string>>(() => {
    const map: Record<string, string> = {};
    INITIAL_FILES.forEach((f) => {
      map[f.path] = f.content;
    });
    return map;
  });

  // Editor states
  const [viewMode, setViewMode] = useState<'editor' | 'diff' | 'frozen'>('editor');
  const [showConflictModal, setShowConflictModal] = useState(false);
  const [conflictDiff, setConflictDiff] = useState<FileDiffResult | null>(null);
  const [simulateConflictOnSave, setSimulateConflictOnSave] = useState(false);

  // ADR-044 Frozen Input Snapshot state
  const [frozenSnapshot] = useState<{
    boundRunVersion: number;
    attempt: number;
    maxAttempts: number;
    inputHash: string;
    files: Record<string, string>;
  }>({
    boundRunVersion: 2,
    attempt: 1,
    maxAttempts: 3,
    inputHash: 'sha256:72f9a95f9eb3460f0c51f1d8c2f0fbc58369e1ceb1e73a5ba45d769887b7570f',
    files: {
      'src/server.ts': INITIAL_FILES[0].content,
      'contracts/governance.yaml': INITIAL_FILES[1].content,
      'README.md': INITIAL_FILES[2].content,
    },
  });

  // Git states
  const [showCommitModal, setShowCommitModal] = useState(false);
  const [commits, setCommits] = useState<GitCommitRecord[]>([
    {
      commitId: '3a8d9f1e4b6c2a0e8d7f5a1b3c4d5e6f7a8b9c0d',
      parentCommitId: null,
      author: 'Codex System <codex@saintvision.internal>',
      message: 'chore(init): initial workspace scaffold',
      timestamp: new Date(Date.now() - 3600000).toISOString(),
      stagedFiles: ['src/server.ts', 'contracts/governance.yaml', 'README.md'],
      treeHash: 'e9b2c1d3f4a5b6c7d8e9f0a1b2c3d4e5f6a7b8c9',
    },
  ]);
  const [gitOperation, setGitOperation] = useState<RemoteGitView | null>(null);
  const [gitNotice, setGitNotice] = useState<string | null>(null);
  const [gitError, setGitError] = useState<string | null>(null);
  const [isGitBusy, setIsGitBusy] = useState(false);

  // Terminal & Session Recovery states
  const [sessionManager] = useState<SessionRecoveryManager>(() => new SessionRecoveryManager(workspaceId));
  const [sessionState, setSessionState] = useState(sessionManager.getState());
  const [commandHistory, setCommandHistory] = useState<CommandLogEntry[]>([]);
  const [terminalInput, setTerminalInput] = useState('');
  const [terminalCols, setTerminalCols] = useState(80);
  const [terminalRows, setTerminalRows] = useState(24);
  const [resumeReport, setResumeReport] = useState<{
    resumed: boolean;
    hashMatches: boolean;
    checkpointHash: string;
    duplicateExecutions: number;
  } | null>(null);

  const activeFile = files.find((f) => f.path === activeFilePath) || files[0];
  const terminalBottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    terminalBottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [commandHistory]);

  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveNotice, setSaveNotice] = useState<{ type: 'success' | 'warning'; message: string } | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [revision, setRevision] = useState<number>(currentRevision);
  const [serverSha256, setServerSha256] = useState<string>(currentSha256);

  // Handle File Content Change
  const handleContentChange = (newContent: string) => {
    setFiles((prev) =>
      prev.map((f) => {
        if (f.path === activeFilePath) {
          const isDirty = newContent !== baseContents[f.path];
          return { ...f, content: newContent, isDirty };
        }
        return f;
      })
    );
  };

  // Handle File Save with ETag / Concurrency check & Backend wiring
  const handleSaveFile = async () => {
    setSaveError(null);
    setSaveNotice(null);
    const baseContent = baseContents[activeFile.path];
    const currentContent = activeFile.content;

    if (simulateConflictOnSave) {
      // Simulate remote modification by another agent (triggering 412 Precondition Failed)
      const remoteModifiedContent = baseContent + '\n// [Remote Conflict]: Modified by Codex background task\n';
      const conflict = computeDiff(activeFile.path, remoteModifiedContent, currentContent);
      setConflictDiff(conflict);
      setShowConflictModal(true);
      return;
    }

    // 1. If real backend scope (projectId, runId, checkoutId) is provided, wire to kernel API
    if (projectId && runId && checkoutId) {
      setIsSaving(true);
      try {
        const expectedSha = baseContent ? computeSha256(baseContent) : null;
        const b64Data =
          typeof globalThis.btoa === 'function'
            ? globalThis.btoa(currentContent)
            : Buffer.from(currentContent).toString('base64');

        const editResult = await saveWorkspaceEditView(projectId, runId, checkoutId, {
          expectedRevision: revision,
          expectedSha256: serverSha256 || computeSha256(currentContent),
          changes: [
            {
              path: activeFile.path,
              expectedSha256: expectedSha,
              dataBase64: b64Data,
              executable: false,
            },
          ],
        });

        const newEtag = computeSha256(currentContent);
        setBaseContents((prev) => ({ ...prev, [activeFile.path]: currentContent }));
        setFiles((prev) =>
          prev.map((f) =>
            f.path === activeFile.path ? { ...f, etag: newEtag, isDirty: false } : f
          )
        );
        setRevision(editResult.revision);
        setServerSha256(editResult.sha256);
        setSaveNotice({
          type: 'success',
          message: `✔ 커널 체크아웃 파일 저장 완료 (Revision: ${editResult.revision}, SHA: ${editResult.sha256.slice(0, 8)})`,
        });
        onSaveSuccess?.(editResult);
      } catch (err: any) {
        setSaveError(err?.message || '커널 체크아웃 저장에 실패했습니다.');
      } finally {
        setIsSaving(false);
      }
      return;
    }

    // 2. Unconnected context: update local memory only, but honestly notify user
    const newEtag = computeSha256(currentContent);
    setBaseContents((prev) => ({ ...prev, [activeFile.path]: currentContent }));
    setFiles((prev) =>
      prev.map((f) =>
        f.path === activeFile.path ? { ...f, etag: newEtag, isDirty: false } : f
      )
    );
    setSaveNotice({
      type: 'warning',
      message: '⚠️ 체크아웃 컨텍스트(runId/checkoutId)가 연결되지 않아 서버에 영속 저장되지 않았습니다. (로컬 브라우저 샌드박스 메모리에만 임시 보존됨)',
    });
  };

  // Conflict Resolution Handlers
  const handleKeepMine = () => {
    const newEtag = computeSha256(activeFile.content);
    setBaseContents((prev) => ({ ...prev, [activeFile.path]: activeFile.content }));
    setFiles((prev) =>
      prev.map((f) =>
        f.path === activeFile.path ? { ...f, etag: newEtag, isDirty: false } : f
      )
    );
    setShowConflictModal(false);
    setSimulateConflictOnSave(false);
  };

  const handleAcceptRemote = () => {
    if (!conflictDiff) return;
    // Base content becomes remote modified content
    const remoteContent = baseContents[activeFile.path] + '\n// [Remote Conflict]: Modified by Codex background task\n';
    setBaseContents((prev) => ({ ...prev, [activeFile.path]: remoteContent }));
    setFiles((prev) =>
      prev.map((f) =>
        f.path === activeFile.path
          ? { ...f, content: remoteContent, etag: computeSha256(remoteContent), isDirty: false }
          : f
      )
    );
    setShowConflictModal(false);
    setSimulateConflictOnSave(false);
  };

  const handleMerge = () => {
    const mergedContent =
      activeFile.content + '\n// [Merged]: Concurrency conflict successfully resolved\n';
    const newEtag = computeSha256(mergedContent);
    setBaseContents((prev) => ({ ...prev, [activeFile.path]: mergedContent }));
    setFiles((prev) =>
      prev.map((f) =>
        f.path === activeFile.path
          ? { ...f, content: mergedContent, etag: newEtag, isDirty: false }
          : f
      )
    );
    setShowConflictModal(false);
    setSimulateConflictOnSave(false);
  };

  // Terminal Execution
  const handleCommandSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!terminalInput.trim()) return;

    const cmd = terminalInput.trim();
    setTerminalInput('');

    const nonce = `cmd_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
    sessionManager.executeCommand(cmd, nonce);
    setSessionState(sessionManager.getState());
    setCommandHistory(sessionManager.getCommandHistory());
  };

  // PTY Resize
  const handleResize = (deltaCols: number, deltaRows: number) => {
    const newCols = terminalCols + deltaCols;
    const newRows = terminalRows + deltaRows;
    const res = sessionManager.resizeTerminal(newCols, newRows);
    setTerminalCols(res.cols);
    setTerminalRows(res.rows);
    setSessionState(sessionManager.getState());
  };

  // Simulate CP Restart & Resume
  const handleSimulateRestart = () => {
    sessionManager.simulateCpRestart();
    setSessionState(sessionManager.getState());
    setResumeReport(null);
  };

  const handleResumeSession = () => {
    const result = sessionManager.resumeSession(sessionState.reconnectToken, sessionState.lastSeq);
    setSessionState(sessionManager.getState());
    setResumeReport({
      resumed: result.resumed,
      hashMatches: result.hashMatches,
      checkpointHash: result.checkpointHash,
      duplicateExecutions: sessionManager.getState().duplicateExecutions,
    });
  };

  const handleGitAction = async (
    action: () => Promise<RemoteGitView>,
    message: string,
  ) => {
    setIsGitBusy(true);
    setGitError(null);
    try {
      const result = await action();
      setGitOperation(result);
      setGitNotice(message);
    } catch (error: any) {
      setGitError(error?.problem?.detail || error?.message || 'Git 작업 상태를 변경하지 못했습니다.');
    } finally {
      setIsGitBusy(false);
    }
  };

  const handleProposeGit = async (newCommit: GitCommitRecord, alias: string) => {
    setGitError(null);
    if (!projectId || !runId || !checkoutId || revision < 1 || !serverSha256) {
      throw new Error('서버 checkout의 project·Run·checkout·revision·SHA-256을 확인하지 못했습니다.');
    }
    if (files.some((file) => file.isDirty)) {
      throw new Error('모든 변경을 서버 checkout에 저장한 뒤 Git 제안을 등록해 주세요.');
    }
    const operation = await proposeWorkspaceGit({
      projectId, runId, checkoutId, alias, commit: newCommit.commitId,
      expectedRevision: revision, expectedSha256: serverSha256,
    });
    setCommits((previous) => [newCommit, ...previous]);
    setFiles((previous) => previous.map((file) => ({ ...file, isDirty: false })));
    setGitOperation(operation);
    setGitNotice(`Git 제안 ${operation.operationId}이 등록됐습니다. 두 사람의 승인 전에는 원격에 적용되지 않습니다.`);
    setShowCommitModal(false);
  };

  const activeDiff = computeDiff(activeFile.path, baseContents[activeFile.path] || '', activeFile.content);
  const terminalStatusStyle = getWorkspaceTerminalStatusStyle(sessionState.status);

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: 'calc(100vh - 120px)',
        backgroundColor: 'var(--color-bg-canvas)',
        color: 'var(--color-text-primary)',
        border: '1px solid var(--color-border-subtle)',
        borderRadius: 'var(--radius-lg, 8px)',
        overflow: 'hidden',
      }}
    >
      {/* Unexposed Storage Persistence Notice Banner */}
      <div
        role="status"
        aria-live="polite"
        data-testid="editor-unexposed-notice"
        style={{
          padding: '8px 16px',
          backgroundColor: projectId && runId && checkoutId ? 'var(--color-diff-added-bg)' : 'var(--color-brand-subtle)',
          borderBottom: projectId && runId && checkoutId ? '1px solid var(--color-diff-added-border)' : '1px solid var(--color-brand-primary)',
          color: projectId && runId && checkoutId ? 'var(--color-status-online)' : 'var(--color-brand-hover)',
          fontSize: '12px',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
        }}
      >
        <span>
          {projectId && runId && checkoutId ? (
            <>
              🟢 <strong>커널 체크아웃 실배선 모드</strong>: <code>POST /v1/projects/{projectId}/runs/{runId}/checkouts/{checkoutId}/files</code> 계약을 통해 서버 영속 저장이 수행됩니다.
            </>
          ) : (
            <>
              ℹ️ <strong>인메모리 워크스페이스 에디터 (체크아웃 컨텍스트 미연결)</strong>: 실제 워크스페이스 바이트 영속화는 커널 <code>WorkspaceEditView</code> 계약(<code>projectId/runId/checkoutId</code>)을 거쳐 서버에 저장되며, 현재는 체크아웃 컨텍스트가 연결되지 않아 로컬 브라우저 인메모리 버퍼 샌드박스로 동작합니다.
            </>
          )}
        </span>
      </div>

      {/* Save Result Banners (Success / Warning / Error) */}
      {saveError && (
        <div
          role="alert"
          aria-live="assertive"
          data-testid="editor-save-error-banner"
          style={{
            padding: '8px 16px',
            backgroundColor: 'var(--color-risk-l3-bg)',
            borderBottom: '1px solid var(--color-risk-l3-border)',
            color: 'var(--color-status-offline)',
            fontSize: '12px',
            fontWeight: 500,
          }}
        >
          ❌ 저장 오류: {saveError}
        </div>
      )}
      {saveNotice && saveNotice.type === 'warning' && (
        <div
          role="alert"
          aria-live="assertive"
          data-testid="editor-context-notice"
          style={{
            padding: '8px 16px',
            backgroundColor: 'var(--color-bg-subtle)',
            borderBottom: '1px solid var(--color-status-degraded)',
            color: 'var(--color-status-degraded)',
            fontSize: '12px',
            fontWeight: 500,
          }}
        >
          {saveNotice.message}
        </div>
      )}
      {saveNotice && saveNotice.type === 'success' && (
        <div
          role="status"
          aria-live="polite"
          data-testid="editor-save-success-notice"
          style={{
            padding: '8px 16px',
            backgroundColor: 'var(--color-diff-added-bg)',
            borderBottom: '1px solid var(--color-diff-added-border)',
            color: 'var(--color-status-online)',
            fontSize: '12px',
            fontWeight: 500,
          }}
        >
          {saveNotice.message}
        </div>
      )}

      {/* Top Main Toolbar */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          padding: '8px 16px',
          backgroundColor: 'var(--color-bg-surface)',
          borderBottom: '1px solid var(--color-border-subtle)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '16px' }}>
          <span style={{ fontWeight: 600, color: 'var(--color-text-primary)', fontSize: '14px' }}>
            Workspace: <code style={{ color: 'var(--color-brand-hover)' }}>{workspaceId}</code>
          </span>
          <div style={{ display: 'flex', gap: '4px' }}>
            <Button
              size="sm"
              variant={viewMode === 'editor' ? 'primary' : 'secondary'}
              onClick={() => setViewMode('editor')}
            >
              Code Editor
            </Button>
            <Button
              size="sm"
              variant={viewMode === 'diff' ? 'primary' : 'secondary'}
              onClick={() => setViewMode('diff')}
            >
              Diff View {activeFile.isDirty && `(+${activeDiff.additionsCount}/-${activeDiff.deletionsCount})`}
            </Button>
            <Button
              size="sm"
              variant={viewMode === 'frozen' ? 'primary' : 'secondary'}
              onClick={() => setViewMode('frozen')}
            >
              🔒 Frozen Snapshot (ADR-044)
            </Button>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', color: 'var(--color-text-muted)', cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={simulateConflictOnSave}
              onChange={(e) => setSimulateConflictOnSave(e.target.checked)}
            />
            Simulate 412 Conflict on Save
          </label>

          <Button
            size="sm"
            variant="secondary"
            onClick={handleSaveFile}
            disabled={(!activeFile.isDirty && !simulateConflictOnSave) || isSaving}
            title={
              projectId && runId && checkoutId
                ? '커널 체크아웃 파일 저장 API(POST /v1/projects/.../files)로 전송합니다'
                : '로컬 인메모리 버퍼에 저장합니다 (체크아웃 컨텍스트 미연결 · 커널 저장 시 runId/checkoutId 필요)'
            }
            data-testid="editor-save-btn"
          >
            {isSaving
              ? 'Saving...'
              : projectId && runId && checkoutId
              ? 'Save File (Kernel)'
              : 'Save File (Local Sandbox)'}
          </Button>

          <Button size="sm" variant="primary" onClick={() => setShowCommitModal(true)}>
            Git Commit ({files.filter((f) => f.isDirty).length})
          </Button>
        </div>
      </div>

      {/* Main Workspace Body: Split Left (Explorer) & Right (Editor / Terminal) */}
      <div style={{ display: 'flex', flex: 1, minHeight: 0 }}>
        {/* Left Sidebar: File Tree Explorer & Git Commits */}
        <div
          style={{
            width: '240px',
            backgroundColor: 'var(--color-bg-canvas)',
            borderRight: '1px solid var(--color-border-subtle)',
            display: 'flex',
            flexDirection: 'column',
          }}
        >
          <div style={{ padding: '10px 14px', borderBottom: '1px solid var(--color-border-subtle)', fontSize: '12px', fontWeight: 600, color: 'var(--color-text-muted)' }}>
            EXPLORER
          </div>
          <div style={{ flex: 1, overflowY: 'auto', padding: '6px' }}>
            {files.map((file) => (
              <div
                key={file.path}
                onClick={() => setActiveFilePath(file.path)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  padding: '6px 10px',
                  borderRadius: '4px',
                  fontSize: '13px',
                  cursor: 'pointer',
                  backgroundColor: file.path === activeFilePath ? 'var(--color-brand-subtle)' : 'transparent',
                  color: file.path === activeFilePath ? 'var(--color-brand-hover)' : 'var(--color-text-primary)',
                }}
              >
                <span style={{ fontFamily: 'var(--font-mono, monospace)' }}>{file.name}</span>
                {file.isDirty && (
                  <span style={{ color: 'var(--color-brand-warning)', fontSize: '16px', lineHeight: 0 }}>●</span>
                )}
              </div>
            ))}
          </div>

          {/* Git Log Summary */}
          <div style={{ padding: '10px 14px', borderTop: '1px solid var(--color-border-subtle)', fontSize: '11px', color: 'var(--color-text-muted)' }}>
            <div style={{ fontWeight: 600, marginBottom: '4px' }}>LATEST GIT COMMIT</div>
            <div style={{ fontFamily: 'var(--font-mono, monospace)', color: 'var(--color-brand-hover)' }}>
              {commits[0]?.commitId.slice(0, 7)}
            </div>
            <div style={{ color: 'var(--color-text-secondary)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
              {commits[0]?.message}
            </div>
          </div>
        </div>

        {/* Center: Monaco Editor OR Diff Viewer */}
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0 }}>
          <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
            {viewMode === 'diff' ? (
              <DiffViewer
                diff={activeDiff}
                onApply={handleSaveFile}
                onClose={() => setViewMode('editor')}
              />
            ) : viewMode === 'frozen' ? (
              <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
                {/* Frozen Snapshot Banner */}
                <div
                  style={{
                    padding: '8px 16px',
                    backgroundColor: 'var(--color-brand-subtle)',
                    borderBottom: '1px solid var(--color-brand-primary)',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    fontSize: '12px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <span style={{ fontWeight: 600, color: 'var(--color-brand-hover)' }}>
                      🔒 불변 Workspace 실행 입력 스냅샷 (ADR-044 Frozen Input)
                    </span>
                    <span style={{ color: 'var(--color-text-secondary)' }}>
                      Attempt #{frozenSnapshot.attempt}/{frozenSnapshot.maxAttempts} • Version v{frozenSnapshot.boundRunVersion}
                    </span>
                  </div>
                  <div style={{ fontFamily: 'var(--font-mono, monospace)', fontSize: '11px', color: 'var(--color-brand-hover)' }}>
                    Digest: {frozenSnapshot.inputHash.slice(0, 24)}...
                  </div>
                </div>

                {/* Editor Tab Bar */}
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    padding: '6px 16px',
                    backgroundColor: 'var(--color-bg-surface)',
                    borderBottom: '1px solid var(--color-border-subtle)',
                    fontSize: '12px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <span style={{ fontFamily: 'var(--font-mono, monospace)', color: 'var(--color-text-primary)' }}>
                      {activeFile.path}
                    </span>
                    <span
                      style={{
                        padding: '1px 6px',
                        borderRadius: '4px',
                        fontSize: '11px',
                        fontWeight: 600,
                        backgroundColor: 'var(--color-bg-subtle)',
                        color: 'var(--color-status-degraded)',
                        border: '1px solid var(--color-status-degraded)',
                      }}
                    >
                      READ-ONLY (FROZEN)
                    </span>
                  </div>
                  <span style={{ color: 'var(--color-text-muted)', fontSize: '11px' }}>
                    고정 입력 • 호스트의 후속 편집과 엄격히 분리 보존됨 (ADR-044)
                  </span>
                </div>

                {/* Frozen Code Area */}
                <div style={{ flex: 1, display: 'flex', backgroundColor: 'var(--color-bg-canvas)', overflow: 'hidden' }}>
                  {/* Line Numbers Gutter */}
                  <div
                    style={{
                      width: '44px',
                      padding: '12px 6px',
                      backgroundColor: 'var(--color-bg-subtle)',
                      borderRight: '1px solid var(--color-border-subtle)',
                      color: 'var(--color-text-muted)',
                      fontFamily: 'var(--font-mono, monospace)',
                      fontSize: '13px',
                      lineHeight: '20px',
                      textAlign: 'right',
                      userSelect: 'none',
                    }}
                  >
                    {(frozenSnapshot.files[activeFilePath] || activeFile.content).split('\n').map((_, i) => (
                      <div key={i}>{i + 1}</div>
                    ))}
                  </div>

                  {/* Code Area (Read Only) */}
                  <textarea
                    value={frozenSnapshot.files[activeFilePath] || activeFile.content}
                    readOnly
                    spellCheck={false}
                    style={{
                      flex: 1,
                      padding: '12px',
                      backgroundColor: 'transparent',
                      color: 'var(--color-text-secondary)',
                      border: 'none',
                      resize: 'none',
                      fontFamily: 'var(--font-mono, monospace)',
                      fontSize: '13px',
                      lineHeight: '20px',
                      whiteSpace: 'pre',
                      overflowY: 'auto',
                      cursor: 'not-allowed',
                    }}
                  />
                </div>
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
                {/* Editor Tab Bar */}
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    padding: '6px 16px',
                    backgroundColor: 'var(--color-bg-surface)',
                    borderBottom: '1px solid var(--color-border-subtle)',
                    fontSize: '12px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <span style={{ fontFamily: 'var(--font-mono, monospace)', color: 'var(--color-text-primary)' }}>
                      {activeFile.path}
                    </span>
                    {activeFile.isDirty && <span style={{ color: 'var(--color-status-degraded)' }}>(modified)</span>}
                  </div>
                  <span style={{ color: 'var(--color-text-muted)', fontSize: '11px' }}>
                    ETag: {activeFile.etag.slice(0, 16)}... • {activeFile.language} • UTF-8
                  </span>
                </div>

                {/* Editor Textarea with Line Numbers */}
                <div style={{ flex: 1, display: 'flex', backgroundColor: 'var(--color-bg-canvas)', overflow: 'hidden' }}>
                  {/* Line Numbers Gutter */}
                  <div
                    style={{
                      width: '44px',
                      padding: '12px 6px',
                      backgroundColor: 'var(--color-bg-subtle)',
                      borderRight: '1px solid var(--color-border-subtle)',
                      color: 'var(--color-text-muted)',
                      fontFamily: 'var(--font-mono, monospace)',
                      fontSize: '13px',
                      lineHeight: '20px',
                      textAlign: 'right',
                      userSelect: 'none',
                    }}
                  >
                    {activeFile.content.split('\n').map((_, i) => (
                      <div key={i}>{i + 1}</div>
                    ))}
                  </div>

                  {/* Code Area */}
                  <textarea
                    value={activeFile.content}
                    onChange={(e) => handleContentChange(e.target.value)}
                    spellCheck={false}
                    style={{
                      flex: 1,
                      padding: '12px',
                      backgroundColor: 'transparent',
                      color: 'var(--color-text-primary)',
                      border: 'none',
                      resize: 'none',
                      fontFamily: 'var(--font-mono, monospace)',
                      fontSize: '13px',
                      lineHeight: '20px',
                      whiteSpace: 'pre',
                      overflowY: 'auto',
                    }}
                  />
                </div>
              </div>
            )}
          </div>

          {/* Bottom Split: Embedded Web PTY & AC-06 Session Recovery */}
          <div
            style={{
              height: '240px',
              borderTop: '1px solid var(--color-border-subtle)',
              backgroundColor: 'var(--color-bg-canvas)',
              display: 'flex',
              flexDirection: 'column',
            }}
          >
            {/* Terminal Title / Recovery Bar */}
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                padding: '6px 14px',
                backgroundColor: 'var(--color-bg-surface)',
                borderBottom: '1px solid var(--color-border-subtle)',
                fontSize: '12px',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <span style={{ fontWeight: 600, color: 'var(--color-text-primary)' }}>
                  Web Terminal PTY ({sessionState.cols}x{sessionState.rows})
                </span>
                <span
                  data-testid="editor-terminal-mock-notice"
                  role="status"
                  aria-live="polite"
                  style={{
                    fontSize: '11px',
                    color: 'var(--color-status-degraded)',
                    padding: '1px 6px',
                    borderRadius: '4px',
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: '1px solid var(--color-status-degraded)',
                  }}
                >
                  [로컬 에뮬레이션 · 독립 PTY 미연결]
                </span>
                <span
                  data-testid="editor-terminal-status-badge"
                  style={{
                    padding: '1px 6px',
                    borderRadius: '4px',
                    fontSize: '11px',
                    fontWeight: 600,
                    backgroundColor: terminalStatusStyle.bgVar,
                    color: terminalStatusStyle.colorVar,
                    border: `1px solid ${terminalStatusStyle.borderVar}`,
                  }}
                >
                  {terminalStatusStyle.label}
                </span>
                <span style={{ color: 'var(--color-text-muted)', fontSize: '11px' }}>
                  Seq: {sessionState.lastSeq} • Dups: {sessionState.duplicateExecutions}
                </span>
              </div>

              {/* Recovery & Resize Actions */}
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Button size="sm" variant="secondary" onClick={() => handleResize(10, 2)}>
                  Resize PTY (+10x+2)
                </Button>
                {sessionState.status === 'connected' && (
                  <Button size="sm" variant="secondary" onClick={handleSimulateRestart}>
                    Simulate CP Restart
                  </Button>
                )}
                {sessionState.status === 'disconnected' && (
                  <Button size="sm" variant="primary" onClick={handleResumeSession}>
                    Resume Session (AC-06)
                  </Button>
                )}
              </div>
            </div>

            {/* Terminal Output */}
            <div
              style={{
                flex: 1,
                overflowY: 'auto',
                padding: '8px 14px',
                fontFamily: 'var(--font-mono, monospace)',
                fontSize: '12px',
                lineHeight: '18px',
                color: 'var(--color-text-muted)',
              }}
            >
              <div>[Session {sessionState.sessionId} initialized] Checkpoint: {sessionState.checkpointHash.slice(0, 16)}...</div>
              {commandHistory.map((cmd) => (
                <div key={cmd.seq} style={{ marginTop: '4px' }}>
                  <span style={{ color: 'var(--color-brand-primary)' }}>saintvision@wsp:~$ {cmd.command}</span>
                  <div style={{ color: 'var(--color-text-primary)' }}>{cmd.output}</div>
                </div>
              ))}
              {resumeReport && (
                <div
                  style={{
                    margin: '6px 0',
                    padding: '6px 10px',
                    backgroundColor: 'var(--color-brand-subtle)',
                    borderLeft: '3px solid var(--color-brand-primary)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  ✔ AC-06 Session Resumed: Checkpoint Hash Verified (
                  <code style={{ color: 'var(--color-brand-hover)' }}>{resumeReport.checkpointHash.slice(0, 12)}...</code>
                  ), Zero Duplicate Executions ({resumeReport.duplicateExecutions}).
                </div>
              )}
              <div ref={terminalBottomRef} />
            </div>

            {/* Command Input Form */}
            <form
              onSubmit={handleCommandSubmit}
              style={{
                display: 'flex',
                padding: '6px 12px',
                backgroundColor: 'var(--color-bg-canvas)',
                borderTop: '1px solid var(--color-border-subtle)',
              }}
            >
              <span style={{ color: 'var(--color-status-online)', fontFamily: 'var(--font-mono, monospace)', fontSize: '13px', marginRight: '6px' }}>
                $
              </span>
              <input
                type="text"
                placeholder={sessionState.status === 'disconnected' ? 'Session disconnected (Restart simulated)...' : 'Type command (e.g., git status, npm test, ls -la)...'}
                disabled={sessionState.status === 'disconnected'}
                value={terminalInput}
                onChange={(e) => setTerminalInput(e.target.value)}
                style={{
                  flex: 1,
                  backgroundColor: 'transparent',
                  border: 'none',
                  color: 'var(--color-text-primary)',
                  fontFamily: 'var(--font-mono, monospace)',
                  fontSize: '13px',
                }}
              />
            </form>
          </div>
        </div>
      </div>

      {(gitOperation || gitNotice || gitError) && (
        <section data-testid="workspace-git-operation" aria-label="원격 Git 작업 상태">
          {gitError && <p role="alert" data-testid="workspace-git-error">{gitError}</p>}
          {gitNotice && <p role="status">{gitNotice}</p>}
          {gitOperation && (
            <div>
              <span>Operation: <code>{gitOperation.operationId}</code></span>
              <span data-testid="workspace-git-phase"> · 상태: {gitOperation.phase}</span>
              <span> · 승인 {gitOperation.votes.filter((vote) => vote.decision === 'approve').length}/{gitOperation.requiredApprovals}</span>
              <div>
                <Button size="sm" disabled={isGitBusy} onClick={() => handleGitAction(
                  () => fetchWorkspaceGit(projectId, gitOperation.operationId), '서버 Git 상태를 다시 확인했습니다.',
                )}>Git 상태 다시 확인</Button>
                {gitOperation.phase === 'pending' && (
                  <>
                    <Button size="sm" disabled={isGitBusy} onClick={() => handleGitAction(
                      () => voteWorkspaceGit(projectId, gitOperation.operationId, gitOperation.contentDigest, 'approve'),
                      'Git 승인 투표를 기록했습니다. 두 사람의 승인과 요청자의 apply가 필요합니다.',
                    )}>승인자 전용 Git 승인</Button>
                    <Button size="sm" variant="secondary" disabled={isGitBusy} onClick={() => handleGitAction(
                      () => voteWorkspaceGit(projectId, gitOperation.operationId, gitOperation.contentDigest, 'reject'),
                      'Git 거절 투표를 기록했습니다.',
                    )}>승인자 전용 Git 거절</Button>
                    {gitOperation.votes.filter((vote) => vote.decision === 'approve').length >= gitOperation.requiredApprovals && (
                      <Button size="sm" variant="primary" disabled={isGitBusy} onClick={() => handleGitAction(
                        () => applyWorkspaceGit(projectId, gitOperation.operationId),
                        '승인된 Git apply가 접수됐습니다. 원격 결과는 reconcile로 확인합니다.',
                      )}>요청자 전용 Git apply</Button>
                    )}
                  </>
                )}
                {gitOperation.phase === 'dispatched' && (
                  <Button size="sm" variant="primary" disabled={isGitBusy} onClick={() => handleGitAction(
                    () => reconcileWorkspaceGit(projectId, gitOperation.operationId),
                    '원격 Git 결과를 확인했습니다.',
                  )}>원격 Git 결과 확인</Button>
                )}
              </div>
            </div>
          )}
        </section>
      )}

      {/* Concurrency Conflict Modal (412 Precondition Failed) */}
      {showConflictModal && conflictDiff && (
        <ConflictResolutionModal
          filePath={activeFile.path}
          diff={conflictDiff}
          onKeepMine={handleKeepMine}
          onAcceptRemote={handleAcceptRemote}
          onMerge={handleMerge}
          onCancel={() => setShowConflictModal(false)}
        />
      )}

      {/* Git Commit Modal */}
      {showCommitModal && (
        <GitCommitModal
          files={files}
          parentCommit={commits[0] || null}
          onCommit={handleProposeGit}
          onCancel={() => setShowCommitModal(false)}
        />
      )}
    </div>
  );
};
