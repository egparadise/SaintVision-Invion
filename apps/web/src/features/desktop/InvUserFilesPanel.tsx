import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from '@/shared/ui/Button';
import {
  cancelUpload,
  canSaveDirectly,
  chooseSaveFolder,
  downloadUserFile,
  fetchUserFiles,
  formatFileSize,
  runUpload,
  saveUserFile,
  UploadContentChangedError,
  UploadRefusedError,
  userFileProblem,
  type UploadProgress,
  type UserFile,
} from '@/shared/api/userFiles';

const box: React.CSSProperties = {
  padding: '12px 14px',
  borderRadius: '8px',
  border: '1px solid var(--color-border-strong)',
  backgroundColor: 'var(--color-bg-subtle)',
  display: 'flex',
  flexDirection: 'column',
  gap: '10px',
  minWidth: 0,
  maxWidth: '100%',
  boxSizing: 'border-box',
  fontSize: '0.8125rem',
  overflowWrap: 'anywhere',
};
const heading: React.CSSProperties = { margin: 0, fontSize: '0.875rem', fontWeight: 700 };
const row: React.CSSProperties = { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px', minWidth: 0 };
const errorText: React.CSSProperties = { margin: 0, color: 'var(--color-status-lost)' };

/** Where a listed entry's bytes are: on the server, or only on somebody's contributed folder. */
export const StorageOriginBadge: React.FC<{ origin: 'server' | 'contribution' }> = ({ origin }) => (
  <span
    data-testid={`storage-origin-${origin}`}
    style={{
      fontSize: '0.6875rem',
      fontWeight: 600,
      padding: '1px 6px',
      borderRadius: '4px',
      border: '1px solid var(--color-border-strong)',
      backgroundColor: 'var(--color-bg-surface)',
      color: 'var(--color-text-secondary)',
      flexShrink: 0,
    }}
  >
    {origin === 'server' ? '서버에 올린 파일' : '등록한 위치'}
  </span>
);

function saveBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/** From this size a download goes straight to a chosen folder, or the memory it needs is told. */
const LARGE_IN_MEMORY = 100 * 1024 * 1024;

export const UserFileRow: React.FC<{ projectId: string; file: UserFile }> = ({ projectId, file }) => {
  const large = file.sizeBytes >= LARGE_IN_MEMORY;
  const [received, setReceived] = useState<number | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  const download = async () => {
    const controller = new AbortController();
    active.current = controller;
    setMessage(null);
    setReceived(0);
    try {
      const folder = large ? await chooseSaveFolder() : null;
      if (folder === 'cancelled') return;
      let saved = '';
      if (folder) saved = `고른 폴더에 "${await saveUserFile(projectId, file, folder, setReceived, controller.signal)}" 이름으로 저장했습니다. `;
      else saveBlob(await downloadUserFile(projectId, file, setReceived, controller.signal), file.name);
      setMessage({ ok: true, text: `${saved}내려받은 내용의 크기와 SHA-256이 등록된 값과 같습니다.` });
    } catch (error) {
      setMessage({
        ok: false,
        text: controller.signal.aborted ? '내려받기를 중단했습니다.' : `내려받지 못했습니다. ${userFileProblem(error)}`,
      });
    } finally {
      setReceived(null);
    }
  };

  return (
    <div data-testid={`user-file-${file.objectId}`} style={{ display: 'flex', flexDirection: 'column', gap: '4px', minWidth: 0 }}>
      <div style={row}>
        <StorageOriginBadge origin="server" />
        <strong>{file.name}</strong>
        <span style={{ color: 'var(--color-text-muted)' }}>{formatFileSize(file.sizeBytes)}</span>
        {received === null ? (
          <Button size="sm" variant="secondary" data-testid={`user-file-download-${file.objectId}`} onClick={() => void download()}
            title={large && canSaveDirectly() ? '저장할 폴더를 고릅니다. 같은 이름의 파일이 있으면 새 이름으로 저장하고 기존 파일은 바꾸지 않습니다.' : undefined}>
            내려받기
          </Button>
        ) : (
          <>
            <span role="status">받는 중 {Math.floor((received / file.sizeBytes) * 100)}%</span>
            <Button size="sm" variant="secondary" onClick={() => active.current?.abort()}>중단</Button>
          </>
        )}
      </div>
      <span style={{ color: 'var(--color-text-muted)', fontSize: '0.75rem' }}>
        <code>{file.uri}</code> · SHA-256 <code>{file.sha256}</code>
      </span>
      {large && !canSaveDirectly() && (
        <span data-testid={`user-file-memory-${file.objectId}`} style={{ color: 'var(--color-text-secondary)', fontSize: '0.75rem' }}>
          이 브라우저는 받는 내용을 파일에 바로 쓰지 못해, 다 받을 때까지 메모리를 약 {formatFileSize(file.sizeBytes)} 씁니다. 메모리가 부족하면 최신 Chrome이나 Edge에서 https 주소로 여세요.
        </span>
      )}
      {message && (
        <p role={message.ok ? 'status' : 'alert'} data-testid={`user-file-result-${file.objectId}`}
          style={message.ok ? { margin: 0, color: 'var(--color-status-online)' } : errorText}>
          {message.text}
        </p>
      )}
    </div>
  );
};

const ENDED: Partial<Record<UploadProgress['phase'], string>> = {
  ready: '올리기가 끝났습니다. 서버가 저장된 내용을 다시 읽어 확인했습니다.',
  cancelled: '올리기를 취소했습니다. 올라간 조각은 서버가 정리합니다.',
  expired: '올리기 기한(24시간)이 지나 끝났습니다. 파일을 다시 올려야 합니다.',
  failed: '서버가 저장된 내용을 확인하지 못해 실패로 끝났습니다. 파일을 다시 올려야 합니다.',
};

function phaseText(progress: UploadProgress, total: number): string {
  switch (progress.phase) {
    case 'preparing': return '서버의 한도와 이전 올리기를 확인하는 중입니다.';
    case 'uploading':
    case 'waiting': return `올리는 중 ${formatFileSize(progress.sentBytes)} / ${formatFileSize(total)}`;
    case 'verifying': return `모두 보냈습니다. 서버가 내용을 확인하는 중 ${formatFileSize(progress.verifiedBytes)} / ${formatFileSize(total)}`;
    default: return ENDED[progress.phase] ?? '';
  }
}

export interface InvUserFilesPanelProps {
  projectId: string;
}

/** Sends real file bytes to the server and lists what the server has stored. Remount it per project. */
export const InvUserFilesPanel: React.FC<InvUserFilesPanelProps> = ({ projectId }) => {
  const [files, setFiles] = useState<UserFile[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [listState, setListState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [listError, setListError] = useState('');

  const [file, setFile] = useState<File | null>(null);
  const [progress, setProgress] = useState<UploadProgress | null>(null);
  const [running, setRunning] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [problem, setProblem] = useState<{ text: string; resumeOnly?: boolean; mustCancel?: boolean } | null>(null);
  const transfer = useRef<AbortController | null>(null);
  const listRequest = useRef<AbortController | null>(null);

  const loadFiles = useCallback(async (after: string | null = null) => {
    listRequest.current?.abort();
    const controller = new AbortController();
    listRequest.current = controller;
    setListState('loading');
    try {
      const page = await fetchUserFiles(projectId, after, controller.signal);
      if (controller.signal.aborted) return;
      setFiles((previous) => (after ? [...previous, ...page.items] : page.items));
      setCursor(page.nextCursor);
      setListState('ready');
    } catch (error) {
      if (controller.signal.aborted) return;
      setListError(userFileProblem(error));
      setListState('error');
    }
  }, [projectId]);

  useEffect(() => {
    void loadFiles();
    return () => {
      listRequest.current?.abort();
      transfer.current?.abort();
    };
  }, [loadFiles]);

  const start = async (selected: File, options: { uploadId?: string | null; resumeOnly?: boolean } = {}) => {
    const controller = new AbortController();
    transfer.current = controller;
    setProblem(null);
    setRunning(true);
    let latest: UploadProgress | null = null;
    try {
      const result = await runUpload({
        projectId,
        file: selected,
        ...options,
        signal: controller.signal,
        onProgress: (next) => { latest = next; setProgress(next); },
      });
      if (result.phase === 'ready') void loadFiles();
    } catch (error) {
      if (controller.signal.aborted) return;
      const refused = error instanceof UploadRefusedError;
      if (refused) setProgress(null);
      setProblem({
        text: userFileProblem(error),
        resumeOnly: refused && error.mayResume,
        mustCancel: error instanceof UploadContentChangedError,
      });
      if (!refused && !(latest as UploadProgress | null)?.uploadId && !options.uploadId) setProgress(null);
    } finally {
      if (transfer.current === controller) setRunning(false);
    }
  };

  const choose = (event: React.ChangeEvent<HTMLInputElement>) => {
    const selected = event.target.files?.[0];
    event.target.value = '';
    if (!selected) return;
    setFile(selected);
    setProgress(null);
    void start(selected);
  };

  const stop = () => {
    transfer.current?.abort();
    setRunning(false);
    setProblem({ text: '올리기를 멈췄습니다. 24시간 안에 이어 올리거나, 나중에 같은 파일을 다시 골라도 이어집니다.' });
  };

  const cancel = async () => {
    const uploadId = progress?.uploadId;
    if (!uploadId) return;
    transfer.current?.abort();
    setRunning(false);
    setCancelling(true);
    setProblem(null);
    try {
      const status = await cancelUpload(projectId, uploadId);
      setProgress((previous) => previous && ({
        ...previous, phase: status.state, verifiedBytes: status.verifiedBytes, file: status.file,
        note: status.state === 'ready' ? '취소하기 전에 올리기가 먼저 끝났습니다.' : null,
      }));
      if (status.state === 'ready') void loadFiles();
    } catch (error) {
      setProblem({ text: `취소하지 못했습니다. ${userFileProblem(error)}` });
    } finally {
      setCancelling(false);
    }
  };

  const ended = Boolean(progress && ENDED[progress.phase]);
  const open = Boolean(progress?.uploadId) && !ended;
  const total = file?.size ?? 0;
  const shown = progress?.phase === 'verifying' ? progress.verifiedBytes : progress?.sentBytes ?? 0;

  return (
    <section data-testid="inv-user-files-panel" aria-label="파일 올리기와 내려받기" style={box}>
      <div>
        <h3 style={heading}>파일 올리기</h3>
        <p style={{ margin: '2px 0 0 0', fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
          고른 파일의 내용을 서버에 저장합니다. 한 번에 한 파일씩 올립니다. 올리는 동안 이 화면을 열어 두세요. 화면을 떠나면 멈추고, 같은 파일을 다시 고르면 이어집니다.
        </p>
      </div>
      <label style={row}>
        <span>올릴 파일</span>
        <input type="file" data-testid="user-file-input" onChange={choose} disabled={running || cancelling || open}
          style={{ fontSize: '0.75rem', maxWidth: '100%', minWidth: 0 }} />
      </label>

      {file && (progress || problem) && (
        <div data-testid="user-upload" data-phase={progress?.phase ?? 'none'} style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <strong>{file.name} ({formatFileSize(total)})</strong>
          {progress && (
            <>
              {!ended && (
                <progress aria-label={progress.phase === 'verifying' ? '서버 확인 진행률' : '올리기 진행률'}
                  value={shown} max={total} style={{ width: '100%' }} />
              )}
              <p role="status" data-testid="user-upload-status" style={{ margin: 0 }}>{phaseText(progress, total)}</p>
              {progress.note && (running || ended) && <p data-testid="user-upload-note" style={{ margin: 0, color: 'var(--color-text-secondary)' }}>{progress.note}</p>}
            </>
          )}
          {problem && <p role="alert" data-testid="user-upload-problem" style={errorText}>{problem.text}</p>}
          <div style={row}>
            {running && progress?.uploadId && progress.phase !== 'verifying' && !ended && (
              <Button size="sm" variant="secondary" data-testid="user-upload-stop" onClick={stop}>멈추기</Button>
            )}
            {!running && !cancelling && !ended && !problem?.mustCancel && (open || problem?.resumeOnly || !progress) && (
              <Button size="sm" data-testid="user-upload-resume"
                onClick={() => void start(file, { uploadId: progress?.uploadId, resumeOnly: problem?.resumeOnly })}>
                {open ? '이어 올리기' : problem?.resumeOnly ? '이전에 올리던 이 파일 이어 올리기' : '다시 시도'}
              </Button>
            )}
            {open && (
              <Button size="sm" variant="danger" data-testid="user-upload-cancel" disabled={cancelling} onClick={() => void cancel()}>
                {cancelling ? '취소하는 중' : '올리기 취소'}
              </Button>
            )}
          </div>
        </div>
      )}

      <div style={{ ...row, justifyContent: 'space-between' }}>
        <h3 style={heading}>서버에 올린 파일</h3>
        <Button size="sm" variant="secondary" data-testid="user-files-refresh" disabled={listState === 'loading'} onClick={() => void loadFiles()}>
          새로고침
        </Button>
      </div>
      {listState === 'loading' && files.length === 0 && <p role="status" style={{ margin: 0 }}>불러오는 중입니다.</p>}
      {listState === 'error' && <p role="alert" data-testid="user-files-error" style={errorText}>목록을 불러오지 못했습니다. {listError}</p>}
      {listState === 'ready' && files.length === 0 && <p data-testid="user-files-empty" style={{ margin: 0 }}>아직 올린 파일이 없습니다.</p>}
      {files.length > 0 && (
        <ul data-testid="user-files-list" style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: '10px' }}>
          {files.map((item) => <li key={item.versionId}><UserFileRow projectId={projectId} file={item} /></li>)}
        </ul>
      )}
      {cursor && (
        <div>
          <Button size="sm" variant="secondary" data-testid="user-files-more" disabled={listState === 'loading'} onClick={() => void loadFiles(cursor)}>더 보기</Button>
        </div>
      )}
    </section>
  );
};
