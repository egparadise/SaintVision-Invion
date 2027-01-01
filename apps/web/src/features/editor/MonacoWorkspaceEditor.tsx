import { singleOperatorFacts } from '@/shared/api/singleOperator';
import { mayEdit } from './expiryDrafts';
import { isResumed, forgetCheckout } from './editorDrafts';
import React, { useState, useEffect, useRef } from 'react';
import { flushSync } from 'react-dom';
import { EditorFile, WorkspaceEditView } from '@/contracts/types';
import { Button } from '@/shared/ui/Button';
import {
  fetchWorkspaceEditView,
  mapWorkspaceFilesToInvItems,
  saveWorkspaceEditView,
} from '@/shared/api/workspaceEditObservation';
import { computeDiff } from './diffEngine';
import { DiffViewer } from './DiffViewer';
import { draftScope, dropDraft, keepDraft, readDraft, withDrafts, type OpenFile } from './editorDrafts';
import { ApiError } from '@/shared/api/client';
import { within } from '@/shared/api/within';
import { saveRefusal } from '@/shared/api/editRefusal';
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
  /** The files are being read again: nothing is changed or saved until they are on the screen. */
  reading?: boolean;
  /** Set at once while a read or a save is under way, before the screen can show it. */
  taken?: React.RefObject<boolean>;
  /** Told when a save starts and when it has ended, however it ends. */
  onSaving?: (saving: boolean) => void;
}

export const MonacoWorkspaceEditor: React.FC<MonacoWorkspaceEditorProps> = ({
  workspaceId = '',
  projectId = '',
  runId = '',
  checkoutId = '',
  currentRevision = 0,
  currentSha256 = '',
  initialView, onProposed, onSaveSuccess, reading = false, taken, onSaving,
}) => {
  const own = useRef(false);
  const underWay = taken ?? own;
  const [files, setFiles] = useState<OpenFile[]>([]);
  const [activeFilePath, setActiveFilePath] = useState('');
  const [baseContents, setBaseContents] = useState<Record<string, string>>({});

  // Editor states
  const [viewMode, setViewMode] = useState<'editor' | 'diff'>('editor');
  const lineNumbers = useRef<HTMLDivElement>(null);

  // Git states
  const [showCommitModal, setShowCommitModal] = useState(false);
  const source = useRef<WorkspaceEditView | undefined>(undefined);
  const [gitNotice, setGitNotice] = useState<string | null>(null);

  const activeFile: OpenFile = files.find((f) => f.path === activeFilePath) || files[0] || EMPTY_FILE;
  const scope = projectId && runId && checkoutId ? draftScope(projectId, runId, checkoutId, workspaceId) : null;
  const openScope = useRef<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveNotice, setSaveNotice] = useState<string | null>(null);
  const [savingPath, setSavingPath] = useState<string | null>(null);
  const isSaving = savingPath !== null;
  const [revision, setRevision] = useState<number>(currentRevision);
  const [serverSha256, setServerSha256] = useState<string>(currentSha256);
  const [fileLoadError, setFileLoadError] = useState<string | null>(null);
  const [isLoadingFiles, setIsLoadingFiles] = useState(false);
  const [settledView, setSettledView] = useState<WorkspaceEditView | undefined>(undefined);
  // Until the answer is drawn. Old text can so never be taken for an edit of the new version.
  const isReading = reading || isLoadingFiles || initialView !== settledView;

  /** Reads and saves do not overlap, so this is not expected; if it happens, the newer files stay. */
  const refuseOlder = (view: WorkspaceEditView) => {
    if (source.current?.checkoutId === view.checkoutId && view.revision < source.current.revision) {
      throw new Error('서버가 이 화면보다 이전 판을 보내 쓰지 않았습니다. 체크아웃을 다시 열어 확인하세요.');
    }
  };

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
      setSettledView(initialView);
      return () => { active = false; };
    }
    setIsLoadingFiles(true);
    const restoring = isResumed(scope);
    const freshView = async () => {
      if (restoring && !(await mayEdit(projectId))) {
        if (active) forgetCheckout(scope);
        throw new Error('편집 권한이 없어 저장 전 편집을 버렸습니다.');
      }
      if (!active) return;
      if (!restoring && initialView) return initialView;
      return fetchWorkspaceEditView(projectId, runId, checkoutId);
    };
    within(freshView(), 30).then((view) => {
      if (!view) return;
      if (!active) return;
      if (workspaceId && view.snapshot.workspaceId !== workspaceId) throw new Error('작업공간이 일치하지 않습니다.');
      refuseOlder(view);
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
      source.current = view;
      const merged = withDrafts(scope, loaded);
      setFiles(merged);
      setActiveFilePath((path) => (merged.some((file) => file.path === path) ? path : merged[0]?.path || ''));
      const unsaved = merged.filter((file) => file.isDirty).length;
      if (unsaved > 0) {
        if (restoring) setSaveNotice(`로그인 만료 전 편집 ${unsaved}개를 복원했습니다. 서버에는 저장하지 않았습니다.`);
        else setSaveNotice(`저장하지 않은 편집 ${unsaved}개를 그대로 두었습니다.`);
      }
      setBaseContents(Object.fromEntries(loaded.map((file) => [file.path, file.content])));
      setRevision(view.revision);
      setServerSha256(view.sha256);
    }).catch((error) => {
      if (active && restoring && [403, 404].includes(error?.problem?.status)) forgetCheckout(scope);
      if (active) setFileLoadError(error?.message || '실제 작업공간 파일을 불러오지 못했습니다.');
    }).finally(() => {
      if (!active) return;
      setIsLoadingFiles(false);
      setSettledView(initialView);
    });
    return () => { active = false; };
  }, [projectId, runId, checkoutId, initialView, workspaceId]);

  // Handle File Content Change
  const handleContentChange = (newContent: string) => {
    if (isReading) return;
    const { path, etag } = activeFile;
    const isDirty = newContent !== baseContents[path];
    if (scope && path) {
      // The first edit fixes which server bytes it started from; later edits keep that.
      // During a save, text put back to what the save set out from is an edit too.
      if (isDirty || savingPath === path) keepDraft(scope, path, { content: newContent, baseSha256: readDraft(scope, path)?.baseSha256 ?? etag });
      else dropDraft(scope, path);
    }
    setFiles((prev) => prev.map((f) => (f.path === path
      ? { ...f, content: newContent, isDirty, conflict: isDirty ? f.conflict : undefined } : f)));
  };

  const continueOverServer = () => {
    if (!scope || isReading || underWay.current) return;
    keepDraft(scope, activeFile.path, { content: activeFile.content, baseSha256: activeFile.etag });
    setFiles((prev) => prev.map((f) => (f.path === activeFile.path ? { ...f, conflict: undefined } : f)));
  };

  const discardEdit = () => {
    if (!scope || isReading || underWay.current) return;
    const { path, conflict } = activeFile;
    dropDraft(scope, path);
    setFiles((prev) => (conflict === 'deleted' ? prev.filter((f) => f.path !== path)
      : prev.map((f) => (f.path === path ? { ...f, content: baseContents[path], isDirty: false, conflict: undefined } : f))));
  };

  // Handle File Save with ETag / Concurrency check & Backend wiring
  const mountedScope = useRef<string | null>(null);
  React.useLayoutEffect(() => {
    mountedScope.current = scope;
    return () => { mountedScope.current = null; };
  }, [scope]);
  const handleSaveFile = async () => {
    if (!activeFile.path || activeFile.conflict || !scope || isReading || underWay.current) return;
    underWay.current = true;
    setSaveError(null);
    setSaveNotice(null);
    const currentContent = activeFile.content;
    let sent = false;

    setSavingPath(activeFile.path);
    onSaving?.(true);
    try {
      const original = source.current?.snapshot.files.find(file => file.path === activeFile.path);
      if (!original) throw new Error('저장된 파일을 다시 확인하세요.');
      const expectedSha = original.sha256;
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(currentContent));
      const contentSha = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
      const b64Data = btoa(Array.from(new TextEncoder().encode(currentContent), b => String.fromCharCode(b)).join(''));

      if (mountedScope.current !== scope) return;
      sent = true;
      const editResult = await within(saveWorkspaceEditView(projectId, runId, checkoutId, {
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
      }), 30);

      if (mountedScope.current !== scope) return;
      const newEtag = editResult.snapshot.files.find(file => file.path === activeFile.path)?.sha256;
      if (newEtag !== contentSha || editResult.snapshot.workspaceId !== source.current?.snapshot.workspaceId) throw new Error('저장 결과가 일치하지 않습니다.');
      refuseOlder(editResult);
      source.current = editResult;
      const draft = readDraft(scope, activeFile.path);
      if (draft && draft.content !== currentContent) keepDraft(scope, activeFile.path, { ...draft, baseSha256: contentSha });
      else dropDraft(scope, activeFile.path);
      setBaseContents((prev) => ({ ...prev, [activeFile.path]: currentContent }));
      setFiles((prev) =>
        prev.map((f) =>
          f.path === activeFile.path ? { ...f, etag: newEtag, isDirty: f.content !== currentContent } : f
        )
      );
      setRevision(editResult.revision);
      setServerSha256(editResult.sha256);
      setSaveNotice(`✔ 커널 체크아웃 파일 저장 완료 (Revision: ${editResult.revision}, SHA: ${editResult.sha256.slice(0, 8)})`);
      onSaveSuccess?.(editResult);
    } catch (err: any) {
      if (mountedScope.current !== scope) return;
      const refused = err instanceof ApiError && err.problem.status < 500;
      if (err instanceof ApiError && err.problem.status === 403) {
        forgetCheckout(scope);
        setFiles([]); setBaseContents({}); setActiveFilePath('');
        setSaveNotice(null);
      }
      const shown = err instanceof ApiError && err.problem.status === 409
        ? await within(saveRefusal(projectId, runId, err), 10).catch(() => err.message)
        : sent && !refused ? `저장됐는지 확인하지 못했습니다. 편집은 그대로 있습니다. 체크아웃을 다시 열어 확인하세요. (${err?.message || '응답 없음'})`
          : err?.message || '커널 체크아웃 저장에 실패했습니다.';
      // Certainly not saved: text that was put back, until now, is what the server had, and no edit.
      if (refused && readDraft(scope, activeFile.path)?.content === baseContents[activeFile.path]) dropDraft(scope, activeFile.path);
      // Another checkout may have been opened while the server was asked about the lock.
      if (mountedScope.current === scope && openScope.current === scope) setSaveError(shown);
    } finally {
      // Drawn at once, so that the next key belongs to the saved version.
      underWay.current = false;
      flushSync(() => { setSavingPath(null); onSaving?.(false); });
    }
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
    setGitNotice(`Git 제안 ${operation.operationId}이 등록됐습니다. ${singleOperatorFacts(operation) ? '운영자의' : '두 사람의'} 승인 전에는 원격에 적용되지 않습니다.`);
    setShowCommitModal(false);
  };

  const activeDiff = computeDiff(activeFile.path, baseContents[activeFile.path] || '', activeFile.content);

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
              ℹ️ <strong>체크아웃이 연결되지 않았습니다.</strong> 실행의 체크아웃을 열어야 파일을 편집하고 서버에 저장할 수 있습니다.
            </>
          )}
        </span>
      </div>

      {/* Save Result Banners (Success / Error) */}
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
      {scope && isResumed(scope) && activeFile.isDirty && !activeFile.conflict &&
        <button type="button" disabled={isReading || isSaving} onClick={() => {
          discardEdit(); setSaveNotice('선택한 파일의 편집을 버렸습니다.');
        }}>이 파일의 복원한 편집 버리기</button>}
      {saveNotice && (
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
          {saveNotice}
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
            <Button size="sm" variant="secondary" data-testid="conflict-keep-mine" disabled={isReading || isSaving} onClick={continueOverServer}>내 편집으로 저장할 수 있게 하기</Button>{' '}
          </>}
          <Button size="sm" variant="secondary" data-testid="conflict-discard" disabled={isReading || isSaving} onClick={discardEdit}>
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
              코드 편집
            </Button>
            <Button
              size="sm"
              variant={viewMode === 'diff' ? 'primary' : 'secondary'}
              onClick={() => setViewMode('diff')}
            >
              변경 비교 {activeFile.isDirty && `(+${activeDiff.additionsCount}/-${activeDiff.deletionsCount})`}
            </Button>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <Button
            size="sm"
            variant="secondary"
            onClick={handleSaveFile}
            disabled={!activeFile.path || !activeFile.isDirty || Boolean(activeFile.conflict) || !scope || isReading || isSaving}
            data-testid="editor-save-btn"
          >
            {isSaving
              ? '저장 중…'
              : '파일 저장'}
          </Button>

          <Button size="sm" variant="primary" disabled={!activeFile.path || isReading || isSaving} data-testid="git-propose" onClick={() => setShowCommitModal(true)}>
            Git 게시 제안
          </Button>
        </div>
      </div>

      {/* Main Workspace Body: Split Left (Explorer) & Right (Editor) */}
      <div style={{ display: 'flex', flex: 1, minHeight: 0 }}>
        {/* Left Sidebar: File Tree Explorer & Git Commits */}
        <div
          style={{
            width: '240px',
            maxWidth: '40%',
            overflowWrap: 'anywhere',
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
              <button
                type="button"
                key={file.path}
                aria-current={file.path === activeFilePath ? 'true' : undefined}
                onClick={() => setActiveFilePath(file.path)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  width: '100%',
                  border: 'none',
                  textAlign: 'left',
                  fontFamily: 'inherit',
                  lineHeight: 'inherit',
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
              </button>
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
                onApply={isReading || isSaving ? undefined : handleSaveFile}
                onClose={() => setViewMode('editor')}
              />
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
                    {activeFile.isDirty && <span style={{ color: 'var(--color-status-degraded)' }}>(수정됨)</span>}
                  </div>
                  <span style={{ color: 'var(--color-text-muted)', fontSize: '11px' }}>
                    ETag: {activeFile.etag.slice(0, 16)}... • {activeFile.language} • UTF-8
                  </span>
                </div>

                {/* Editor Textarea with Line Numbers */}
                <div style={{ flex: 1, display: 'flex', backgroundColor: 'var(--color-bg-canvas)', overflow: 'hidden' }}>
                  {/* Line Numbers Gutter */}
                  <div
                    aria-hidden="true"
                    style={{
                      flexShrink: 0,
                      minWidth: '44px',
                      overflow: 'hidden',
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
                    <div ref={lineNumbers}>
                      {activeFile.content.split(/\r\n?|\n/).map((_, i) => (
                        <div key={i}>{i + 1}</div>
                      ))}
                    </div>
                  </div>

                  {/* Code Area */}
                  <textarea
                    data-testid="workspace-buffer"
                    wrap="off"
                    onScroll={(event) => {
                      // A horizontal scrollbar can make the textarea scroll farther than the gutter.
                      if (lineNumbers.current) lineNumbers.current.style.transform = `translateY(${-event.currentTarget.scrollTop}px)`;
                    }}
                    value={activeFile.content}
                    readOnly={isReading}
                    onChange={(e) => handleContentChange(e.target.value)}
                    spellCheck={false}
                    style={{
                      flex: 1,
                      minWidth: 0,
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
