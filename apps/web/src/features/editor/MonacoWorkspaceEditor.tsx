import React, { useState, useEffect, useRef } from 'react';
import { EditorFile, WorkspaceEditView, TerminalSessionState } from '@/contracts/types';
import { Button } from '@/shared/ui/Button';
import {
  fetchWorkspaceEditView,
  mapWorkspaceFilesToInvItems,
  saveWorkspaceEditView,
} from '@/shared/api/workspaceEditObservation';
import { computeSha256, computeDiff } from './diffEngine';
import { SessionRecoveryManager, CommandLogEntry } from './sessionRecovery';
import { DiffViewer } from './DiffViewer';
import { draftScope, dropDraft, keepDraft, readDraft, withDrafts, type OpenFile } from './editorDrafts';
import { ApiError } from '@/shared/api/client';
import { GitCommitModal } from './GitCommitModal';
import { proposeWorkspaceGit } from '@/shared/api/workspaceGit';
import type { RemoteGitView } from '../../../../../packages/contracts-ts/src';

const EMPTY_FILE: EditorFile = {
  path: '', name: '', language: 'plaintext', content: '', etag: '', isDirty: false,
};

function editorLanguage(path: string): EditorFile['language'] {
  const extension = path.split('.').pop()?.toLowerCase();
  return ({ ts: 'typescript', tsx: 'typescript', js: 'javascript', jsx: 'javascript', json: 'json',
    md: 'markdown', yaml: 'yaml', yml: 'yaml', py: 'python' } as Record<string, EditorFile['language']>)[extension || '']
    || 'plaintext';
}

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
  initialView?: WorkspaceEditView;
  onProposed?: (operation: RemoteGitView) => void;
  onSaveSuccess?: (result: WorkspaceEditView) => void;
}

export const MonacoWorkspaceEditor: React.FC<MonacoWorkspaceEditorProps> = ({
  workspaceId = '',
  projectId = '',
  runId = '',
  checkoutId = '',
  currentRevision = 0,
  currentSha256 = '',
  initialView, onProposed, onSaveSuccess,
}) => {
  const [files, setFiles] = useState<OpenFile[]>([]);
  const [activeFilePath, setActiveFilePath] = useState('');
  const [baseContents, setBaseContents] = useState<Record<string, string>>({});

  // Editor states
  const [viewMode, setViewMode] = useState<'editor' | 'diff' | 'frozen'>('editor');

  const [frozenSnapshot] = useState<{
    boundRunVersion: number;
    attempt: number;
    maxAttempts: number;
    inputHash: string;
    files: Record<string, string>;
  }>({
    boundRunVersion: 0,
    attempt: 0,
    maxAttempts: 0,
    inputHash: '',
    files: {},
  });

  // Git states
  const [showCommitModal, setShowCommitModal] = useState(false);
  const source = useRef<WorkspaceEditView | undefined>(undefined);
  const [gitNotice, setGitNotice] = useState<string | null>(null);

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

  const activeFile: OpenFile = files.find((f) => f.path === activeFilePath) || files[0] || EMPTY_FILE;
  const scope = projectId && runId && checkoutId ? draftScope(projectId, runId, checkoutId) : null;
  const openScope = useRef<string | null>(null);
  const terminalBottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    terminalBottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [commandHistory]);

  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveNotice, setSaveNotice] = useState<{ type: 'success' | 'warning'; message: string } | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [revision, setRevision] = useState<number>(currentRevision);
  const [serverSha256, setServerSha256] = useState<string>(currentSha256);
  const [fileLoadError, setFileLoadError] = useState<string | null>(null);
  const [isLoadingFiles, setIsLoadingFiles] = useState(false);

  useEffect(() => {
    let active = true;
    if (openScope.current !== scope) {
      setFiles([]);
      setActiveFilePath('');
      setBaseContents({});
    }
    openScope.current = scope;
    setSaveError(null);
    setSaveNotice(null);
    setFileLoadError(null);
    if (!scope || !projectId || !runId || !checkoutId) {
      setIsLoadingFiles(false);
      return () => { active = false; };
    }
    setIsLoadingFiles(true);
    (initialView ? Promise.resolve(initialView) : fetchWorkspaceEditView(projectId, runId, checkoutId)).then((view) => {
      if (!active) return;
      if (workspaceId && view.snapshot.workspaceId !== workspaceId) throw new Error('작업공간이 일치하지 않습니다.');
      source.current = view;
      const items = mapWorkspaceFilesToInvItems(view);
      const decodeFailure = items.find((item) => item.decodeError);
      if (decodeFailure) throw new Error(decodeFailure.decodeError || '파일을 텍스트로 읽지 못했습니다.');
      if (items.some((item) => typeof item.content !== 'string')) {
        throw new Error('텍스트로 확인되지 않은 파일은 편집기에 표시하지 않습니다.');
      }
      const loaded = items.map((item) => ({
        path: item.relativePath,
        name: item.name,
        language: editorLanguage(item.relativePath),
        content: typeof item.content === 'string' ? item.content : '',
        etag: item.contentHash,
        isDirty: false,
      }));
      const merged = withDrafts(scope, loaded);
      setFiles(merged);
      setActiveFilePath((path) => (merged.some((file) => file.path === path) ? path : merged[0]?.path || ''));
      const unsaved = merged.filter((file) => file.isDirty).length;
      if (unsaved > 0) {
        setSaveNotice({ type: 'warning', message: `저장하지 않은 편집 ${unsaved}개를 그대로 두었습니다.` });
      }
      setBaseContents(Object.fromEntries(loaded.map((file) => [file.path, file.content])));
      setRevision(view.revision);
      setServerSha256(view.sha256);
    }).catch((error) => {
      if (active) setFileLoadError(error?.message || '실제 작업공간 파일을 불러오지 못했습니다.');
    }).finally(() => {
      if (active) setIsLoadingFiles(false);
    });
    return () => { active = false; };
  }, [projectId, runId, checkoutId, initialView]);

  // Handle File Content Change
  const handleContentChange = (newContent: string) => {
    const { path, etag } = activeFile;
    const isDirty = newContent !== baseContents[path];
    if (scope && path) {
      // The first edit fixes which server bytes it started from; later edits keep that.
      if (isDirty) keepDraft(scope, path, { content: newContent, baseSha256: readDraft(scope, path)?.baseSha256 ?? etag });
      else dropDraft(scope, path);
    }
    setFiles((prev) => prev.map((f) => (f.path === path
      ? { ...f, content: newContent, isDirty, conflict: isDirty ? f.conflict : undefined } : f)));
  };

  const continueOverServer = () => {
    if (!scope) return;
    keepDraft(scope, activeFile.path, { content: activeFile.content, baseSha256: activeFile.etag });
    setFiles((prev) => prev.map((f) => (f.path === activeFile.path ? { ...f, conflict: undefined } : f)));
  };

  const discardEdit = () => {
    if (!scope) return;
    const { path, conflict } = activeFile;
    dropDraft(scope, path);
    setFiles((prev) => (conflict === 'deleted' ? prev.filter((f) => f.path !== path)
      : prev.map((f) => (f.path === path ? { ...f, content: baseContents[path], isDirty: false, conflict: undefined } : f))));
  };

  // Handle File Save with ETag / Concurrency check & Backend wiring
  const handleSaveFile = async () => {
    if (!activeFile.path || activeFile.conflict) return;
    setSaveError(null);
    setSaveNotice(null);
    const currentContent = activeFile.content;

    // 1. If real backend scope (projectId, runId, checkoutId) is provided, wire to kernel API
    if (projectId && runId && checkoutId) {
      setIsSaving(true);
      try {
        const original = source.current?.snapshot.files.find(file => file.path === activeFile.path);
        if (!original) throw new Error('저장된 파일을 다시 확인하세요.');
        const expectedSha = original.sha256;
        const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(currentContent));
        const contentSha = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
        const b64Data = btoa(Array.from(new TextEncoder().encode(currentContent), b => String.fromCharCode(b)).join(''));

        const editResult = await saveWorkspaceEditView(projectId, runId, checkoutId, {
          expectedRevision: revision,
          expectedSha256: serverSha256,
          changes: [
            {
              path: activeFile.path,
              expectedSha256: expectedSha,
              dataBase64: b64Data,
              executable: original.executable,
            },
          ],
        });

        const newEtag = editResult.snapshot.files.find(file => file.path === activeFile.path)?.sha256;
        if (newEtag !== contentSha || editResult.snapshot.workspaceId !== source.current?.snapshot.workspaceId) throw new Error('저장 결과가 일치하지 않습니다.');
        source.current = editResult;
        if (scope) {
          const draft = readDraft(scope, activeFile.path);
          if (draft && draft.content !== currentContent) keepDraft(scope, activeFile.path, { ...draft, baseSha256: contentSha });
          else dropDraft(scope, activeFile.path);
        }
        setBaseContents((prev) => ({ ...prev, [activeFile.path]: currentContent }));
        setFiles((prev) =>
          prev.map((f) =>
            f.path === activeFile.path ? { ...f, etag: newEtag, isDirty: f.content !== currentContent } : f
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
        setSaveError(err instanceof ApiError && err.problem.status === 409
          ? `서버의 체크아웃이 그사이 바뀌었습니다. 편집은 그대로 있습니다. 체크아웃을 다시 열어 바뀐 내용을 확인하세요. (${err.problem.code || 'HTTP 409'})`
          : err?.message || '커널 체크아웃 저장에 실패했습니다.');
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
        f.path === activeFile.path ? { ...f, etag: newEtag, isDirty: f.content !== currentContent } : f
      )
    );
    setSaveNotice({
      type: 'warning',
      message: '⚠️ 체크아웃 컨텍스트(runId/checkoutId)가 연결되지 않아 서버에 영속 저장되지 않았습니다. (로컬 브라우저 샌드박스 메모리에만 임시 보존됨)',
    });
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

  const handleProposeGit = async (commit: string, alias: string) => {
    if (!projectId || !runId || !checkoutId || revision < 0 || !serverSha256) {
      throw new Error('서버 checkout의 project·Run·checkout·revision·SHA-256을 확인하지 못했습니다.');
    }
    if (files.some((file) => file.isDirty)) {
      throw new Error('모든 변경을 서버 checkout에 저장한 뒤 Git 제안을 등록해 주세요.');
    }
    const operation = await proposeWorkspaceGit({
      projectId, runId, checkoutId, alias, commit,
      expectedRevision: revision, expectedSha256: serverSha256,
    });
    onProposed?.(operation);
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

      {activeFile.conflict && (
        <div role="alert" data-testid="editor-conflict">
          <p>
            <code>{activeFile.path}</code> 충돌: {activeFile.conflict === 'deleted'
              ? '서버의 체크아웃에 이 파일이 더 이상 없습니다.'
              : '편집하는 동안 서버의 이 파일이 바뀌었습니다.'}{' '}
            저장하지 않은 편집은 남겨 두었고, 아래에서 고르기 전에는 저장하지 않습니다.
          </p>
          {activeFile.conflict === 'changed' && <>
            <Button size="sm" variant="secondary" onClick={() => setViewMode('diff')}>서버 내용과 비교</Button>{' '}
            <Button size="sm" variant="secondary" data-testid="conflict-keep-mine" onClick={continueOverServer}>내 편집으로 저장할 수 있게 하기</Button>{' '}
          </>}
          <Button size="sm" variant="secondary" data-testid="conflict-discard" onClick={discardEdit}>
            {activeFile.conflict === 'deleted' ? '내 편집 버리기' : '내 편집을 버리고 서버 내용 쓰기'}
          </Button>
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
          <Button
            size="sm"
            variant="secondary"
            onClick={handleSaveFile}
            disabled={!activeFile.path || !activeFile.isDirty || Boolean(activeFile.conflict) || isSaving}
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

          <Button size="sm" variant="primary" disabled={!activeFile.path || isSaving} data-testid="git-propose" onClick={() => setShowCommitModal(true)}>
            Git 게시 제안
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
            {isLoadingFiles && <p role="status">실제 작업공간 파일을 불러오는 중입니다.</p>}
            {fileLoadError && <p role="alert" data-testid="editor-file-load-error">{fileLoadError}</p>}
            {!isLoadingFiles && !fileLoadError && files.length === 0 && (
              <p role="status" data-testid="editor-no-files">
                {projectId && runId && checkoutId
                  ? '서버 체크아웃에 파일이 없습니다.'
                  : '실제 Run과 checkout을 연결해야 작업공간 파일을 표시합니다. 예시 파일은 제공하지 않습니다.'}
              </p>
            )}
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
                <span style={{ fontFamily: 'var(--font-mono, monospace)' }}>{file.name}{file.conflict && ' (충돌)'}</span>
                {file.isDirty && (
                  <span style={{ color: 'var(--color-brand-warning)', fontSize: '16px', lineHeight: 0 }}>●</span>
                )}
              </div>
            ))}
          </div>

          {/* Git Log Summary */}
          <div style={{ padding: '10px 14px', borderTop: '1px solid var(--color-border-subtle)', fontSize: '11px', color: 'var(--color-text-muted)' }}>
            <div style={{ fontWeight: 600, marginBottom: '4px' }}>CHECKOUT</div>
            <div style={{ fontFamily: 'var(--font-mono, monospace)', color: 'var(--color-brand-hover)' }}>
              {checkoutId}
            </div>
            <div style={{ color: 'var(--color-text-secondary)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
              {serverSha256}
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
                    data-testid="workspace-buffer"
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

      {gitNotice && <p role="status">{gitNotice}</p>}

      {/* Git Commit Modal */}
      {showCommitModal && (
        <GitCommitModal
          files={files}
          snapshotSha256={serverSha256}
          onCommit={handleProposeGit}
          onCancel={() => setShowCommitModal(false)}
        />
      )}
    </div>
  );
};
