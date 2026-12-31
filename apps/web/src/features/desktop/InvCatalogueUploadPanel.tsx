import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import {
  fabricObservation,
  buildProjectDataLocationPayload,
  formatStorageProblemMessage,
  extractInvUriVersion,
  type ProjectDataLocation,
  type ProjectLocationKind,
  type StorageContribution,
} from '@/shared/api/fabricObservation';
import { calculateSha256 } from '@/shared/utils/crypto';

export interface InvCatalogueUploadPanelProps {
  projectId: string;
  defaultRunId?: string;
  catalogueSyncedSeq?: number;
  /** Called right before the file is sent, so that the answer can be told from what was chosen since. */
  onSubmitting?: () => void;
  onCatalogued: (location: ProjectDataLocation) => Promise<{ refreshError?: string }>;
  onRetryCatalogueRefresh: (location: ProjectDataLocation) => Promise<{ refreshError?: string }>;
}

function generateIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    crypto.getRandomValues(bytes);
  }
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

async function readOriginalFileBytes(file: File): Promise<Uint8Array> {
  if (typeof file.arrayBuffer === 'function') {
    return new Uint8Array(await file.arrayBuffer());
  }
  const buf = await new Response(file).arrayBuffer();
  return new Uint8Array(buf);
}

export const InvCatalogueUploadPanel: React.FC<InvCatalogueUploadPanelProps> = ({
  projectId,
  defaultRunId = '',
  catalogueSyncedSeq = 0,
  onSubmitting,
  onCatalogued,
  onRetryCatalogueRefresh,
}) => {
  const [contributions, setContributions] = useState<StorageContribution[]>([]);
  const [contribLoading, setContribLoading] = useState(false);
  const [contribError, setContribError] = useState<string | null>(null);

  const [contributionId, setContributionId] = useState('');
  const [kind, setKind] = useState<ProjectLocationKind>('dataset');
  const [relativePath, setRelativePath] = useState('');
  const [byteSizeInput, setByteSizeInput] = useState('');
  const [name, setName] = useState('');
  const [version, setVersion] = useState('1.0.0');
  const [workspaceId, setWorkspaceId] = useState('');
  const [runId, setRunId] = useState(defaultRunId);
  const [artifactId, setArtifactId] = useState('');
  const [selectedLocalHash, setSelectedLocalHash] = useState<string | null>(null);
  const [selectedFileName, setSelectedFileName] = useState<string | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [refreshRetrying, setRefreshRetrying] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [partialWarning, setPartialWarning] = useState<string | null>(null);
  const [alreadyCommittedNotice, setAlreadyCommittedNotice] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<ProjectDataLocation | null>(null);

  // Track confirmed 201 payload fingerprint so an unchanged committed form NEVER issues a second POST
  const [committedSubmission, setCommittedSubmission] = useState<{
    fingerprint: string;
    location: ProjectDataLocation;
  } | null>(null);

  // Preserve Idempotency-Key across identical pre-commit retries; rotate on change or after 201 commit
  const idempotencyRef = useRef<{ fingerprint: string; key: string }>({
    fingerprint: '',
    key: generateIdempotencyKey(),
  });
  const [lastSubmittedKey, setLastSubmittedKey] = useState<string>('');
  const lastSyncedSeqRef = useRef<number>(catalogueSyncedSeq);

  const loadContributions = useCallback(async (signal?: AbortSignal) => {
    setContribLoading(true);
    setContribError(null);
    try {
      const page = await fabricObservation.contributions(undefined, signal);
      if (signal?.aborted) return;
      const list = Array.isArray(page.items) ? page.items : [];
      setContributions(list);
      const active = list.find((c) => c.status === 'active');
      if (active) {
        setContributionId((prev) => prev || active.contributionId);
      }
    } catch (err) {
      if (signal?.aborted) return;
      setContributions([]);
      setContribError(
        formatStorageProblemMessage(err, '기여 저장소 목록을 불러오지 못했습니다.')
      );
    } finally {
      if (!signal?.aborted) setContribLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadContributions(controller.signal);
    return () => controller.abort();
  }, [projectId, loadContributions]);

  useEffect(() => {
    if (defaultRunId && !runId) {
      setRunId(defaultRunId);
    }
  }, [defaultRunId, runId]);

  // When an external/top-level catalogue GET refresh succeeds, clear any stale post-upload partial warning
  useEffect(() => {
    if (catalogueSyncedSeq > lastSyncedSeqRef.current) {
      lastSyncedSeqRef.current = catalogueSyncedSeq;
      setPartialWarning(null);
    }
  }, [catalogueSyncedSeq]);

  const activeContributions = useMemo(
    () => contributions.filter((c) => c.status === 'active'),
    [contributions]
  );

  const handleFieldEdited = () => {
    setAlreadyCommittedNotice(null);
  };

  const handleFilePick = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    handleFieldEdited();
    setSelectedFileName(file.name);
    setRelativePath(file.name);
    setByteSizeInput(String(file.size));
    setSubmitError(null);
    setPartialWarning(null);
    try {
      const rawBytes = await readOriginalFileBytes(file);
      const digest = await calculateSha256(rawBytes);
      setSelectedLocalHash(digest);
    } catch {
      setSelectedLocalHash(null);
    }
  };

  const handleRetryRefresh = useCallback(
    async (targetLocation: ProjectDataLocation) => {
      setRefreshRetrying(true);
      setSubmitError(null);
      try {
        const outcome = await onRetryCatalogueRefresh(targetLocation);
        if (outcome.refreshError) {
          setPartialWarning(
            `카탈로그 등록(${targetLocation.uri})은 서버에 반영되었으나 목록 새로고침에 실패했습니다: ${outcome.refreshError}`
          );
        } else {
          setPartialWarning(null);
          setAlreadyCommittedNotice(null);
        }
      } finally {
        setRefreshRetrying(false);
      }
    },
    [onRetryCatalogueRefresh]
  );

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setSubmitError(null);
    setAlreadyCommittedNotice(null);

    const parsedBytes = Number(byteSizeInput.trim());
    if (!byteSizeInput.trim() || !Number.isSafeInteger(parsedBytes) || parsedBytes < 0) {
      setSubmitError('파일 크기(bytes)는 0 이상의 정수여야 합니다.');
      return;
    }

    const input = {
      contributionId,
      kind,
      relativePath,
      byteSize: parsedBytes,
      name,
      version,
      workspaceId,
      runId,
      artifactId,
    };

    let validatedPayload: ReturnType<typeof buildProjectDataLocationPayload>;
    try {
      validatedPayload = buildProjectDataLocationPayload(input);
    } catch (err) {
      setSubmitError(formatStorageProblemMessage(err, '입력 값을 확인하세요.'));
      return;
    }

    const fingerprint = JSON.stringify({ projectId, ...validatedPayload });

    // Post-commit guard: an unchanged already-confirmed 201 submission must NEVER issue a second POST.
    // If post-commit list refresh failed, retry ONLY the read-only GET refresh and clear the warning on recovery.
    if (committedSubmission && committedSubmission.fingerprint === fingerprint) {
      if (partialWarning) {
        await handleRetryRefresh(committedSubmission.location);
      } else {
        setAlreadyCommittedNotice(
          `동일한 항목(${committedSubmission.location.uri})은 이미 등록되었습니다. 새 버전을 등록하려면 버전 또는 경로를 변경하세요.`
        );
      }
      return;
    }

    // New/changed submission: clear previous post-commit state and use pre-commit retry key logic
    setPartialWarning(null);
    setCommittedSubmission(null);

    if (idempotencyRef.current.fingerprint !== fingerprint) {
      idempotencyRef.current = {
        fingerprint,
        key: generateIdempotencyKey(),
      };
    }
    const keyToUse = idempotencyRef.current.key;
    setLastSubmittedKey(keyToUse);
    setSubmitting(true);

    onSubmitting?.();
    try {
      const created = await fabricObservation.catalogueProjectLocation(
        projectId,
        input,
        keyToUse
      );
      setReceipt(created);
      setCommittedSubmission({ fingerprint, location: created });
      // Rotate idempotency key after confirmed 201 creation so subsequent new submissions get a fresh key
      idempotencyRef.current = { fingerprint: '', key: generateIdempotencyKey() };

      const refreshOutcome = await onCatalogued(created);
      if (refreshOutcome.refreshError) {
        setPartialWarning(
          `카탈로그 등록(${created.uri})은 서버에 반영되었으나 목록 새로고침에 실패했습니다: ${refreshOutcome.refreshError}`
        );
      } else {
        setPartialWarning(null);
      }
    } catch (err) {
      // Retain idempotency key for safe identical pre-commit retry after transient failure
      setSubmitError(
        formatStorageProblemMessage(err, '프로젝트 저장소 카탈로그 등록에 실패했습니다.')
      );
    } finally {
      setSubmitting(false);
    }
  };

  const inputStyle: React.CSSProperties = {
    padding: '6px 8px',
    fontSize: '0.75rem',
    borderRadius: '4px',
    border: '1px solid var(--color-border-strong)',
    backgroundColor: 'var(--color-bg-surface)',
    color: 'var(--color-text-primary)',
    minWidth: 0,
    maxWidth: '100%',
    width: '100%',
    boxSizing: 'border-box',
  };

  const labelStyle: React.CSSProperties = {
    display: 'flex',
    flexDirection: 'column',
    gap: '4px',
    fontSize: '0.75rem',
    color: 'var(--color-text-secondary)',
    minWidth: 0,
    maxWidth: '100%',
  };

  const selectStyle: React.CSSProperties = {
    ...inputStyle,
    padding: '6px 26px 6px 8px',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
  };

  const selectedContribution = activeContributions.find((c) => c.contributionId === contributionId);
  const selectedContributionLabel = selectedContribution
    ? `${selectedContribution.contributionId} (${selectedContribution.nodeId} · ${selectedContribution.normalizedPath})`
    : '';

  const receiptVersion = receipt ? extractInvUriVersion(receipt.uri) : null;

  return (
    <section
      data-testid="inv-catalogue-upload-panel"
      aria-label="기여 폴더에 있는 파일의 위치 등록"
      style={{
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
      }}
    >
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '8px',
        }}
      >
        <div>
          <h3 style={{ margin: 0, fontSize: '0.875rem', fontWeight: 700, color: 'var(--color-text-primary)' }}>
            이미 있는 파일의 위치 등록
          </h3>
          <p style={{ margin: '2px 0 0 0', fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
            파일을 올리지 않습니다. 기여 폴더에 이미 있는 파일의 경로와 크기를 프로젝트의 <code>inv://</code> 주소로 등록합니다.
          </p>
        </div>
        <button
          type="button"
          data-testid="inv-contributions-retry-btn"
          onClick={() => void loadContributions()}
          disabled={contribLoading}
          style={{
            padding: '4px 10px',
            fontSize: '0.75rem',
            borderRadius: '4px',
            border: '1px solid var(--color-border-strong)',
            backgroundColor: 'var(--color-bg-surface)',
            color: 'var(--color-text-primary)',
            cursor: contribLoading ? 'not-allowed' : 'pointer',
          }}
        >
          {contribLoading ? '기여 폴더 조회 중…' : '기여 폴더 새로고침'}
        </button>
      </div>

      {contribError && (
        <div
          role="alert"
          data-testid="inv-contributions-error"
          style={{
            padding: '8px 10px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-surface)',
            border: '1px solid var(--color-status-lost)',
            color: 'var(--color-status-lost)',
            fontSize: '0.75rem',
          }}
        >
          ⚠️ 기여 저장소 조회 실패: {contribError}
        </div>
      )}

      <form
        onSubmit={handleSubmit}
        data-testid="inv-upload-form"
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))',
          gap: '8px',
          minWidth: 0,
          maxWidth: '100%',
        }}
      >
        <label style={labelStyle}>
          파일에서 이름과 크기만 읽기 (전송하지 않음)
          <input
            type="file"
            data-testid="inv-upload-file-input"
            onChange={handleFilePick}
            style={{ fontSize: '0.75rem', maxWidth: '100%', minWidth: 0 }}
          />
        </label>

        <label style={labelStyle}>
          기여 저장소 (Contribution)
          <select
            className="sv-select-clipped"
            data-testid="inv-upload-contribution-select"
            aria-label="기여 저장소"
            title={selectedContributionLabel || undefined}
            value={contributionId}
            onChange={(e) => {
              handleFieldEdited();
              setContributionId(e.target.value);
            }}
            style={selectStyle}
          >
            <option value="">활성 기여 저장소 선택</option>
            {activeContributions.map((c) => (
              <option key={c.contributionId} value={c.contributionId}>
                {c.contributionId} ({c.nodeId} · {c.normalizedPath})
              </option>
            ))}
          </select>
          {selectedContributionLabel && (
            <span
              data-testid="inv-upload-contribution-selected-label"
              style={{
                fontSize: '0.6875rem',
                color: 'var(--color-text-muted)',
                overflowWrap: 'anywhere',
                wordBreak: 'break-word',
                maxWidth: '100%',
              }}
            >
              {selectedContributionLabel}
            </span>
          )}
        </label>

        <label style={labelStyle}>
          네임스페이스 유형 (Kind)
          <select
            className="sv-select-clipped"
            data-testid="inv-upload-kind-select"
            aria-label="네임스페이스 유형"
            value={kind}
            onChange={(e) => {
              handleFieldEdited();
              setKind(e.target.value as ProjectLocationKind);
            }}
            style={selectStyle}
          >
            <option value="dataset">dataset (inv://datasets/...)</option>
            <option value="model">model (inv://models/...)</option>
            <option value="workspace">workspace (inv://workspaces/...)</option>
            <option value="artifact">artifact (inv://artifacts/...)</option>
          </select>
        </label>

        <label style={labelStyle}>
          상대 경로 (Relative Path)
          <input
            type="text"
            data-testid="inv-upload-path-input"
            value={relativePath}
            onChange={(e) => {
              handleFieldEdited();
              setRelativePath(e.target.value);
            }}
            placeholder="예: splits/train.parquet"
            style={inputStyle}
          />
        </label>

        <label style={labelStyle}>
          파일 크기 (Bytes)
          <input
            type="number"
            min={0}
            step={1}
            data-testid="inv-upload-size-input"
            value={byteSizeInput}
            onChange={(e) => {
              handleFieldEdited();
              setByteSizeInput(e.target.value);
            }}
            placeholder="예: 1024"
            style={inputStyle}
          />
        </label>

        {(kind === 'dataset' || kind === 'model') && (
          <>
            <label style={labelStyle}>
              항목 이름 (Name)
              <input
                type="text"
                data-testid="inv-upload-name-input"
                value={name}
                onChange={(e) => {
                  handleFieldEdited();
                  setName(e.target.value);
                }}
                placeholder="예: chest-xray-qa"
                style={inputStyle}
              />
            </label>
            <label style={labelStyle}>
              버전 (Version)
              <input
                type="text"
                data-testid="inv-upload-version-input"
                value={version}
                onChange={(e) => {
                  handleFieldEdited();
                  setVersion(e.target.value);
                }}
                placeholder="예: 1.0.0"
                style={inputStyle}
              />
            </label>
          </>
        )}

        {kind === 'workspace' && (
          <label style={labelStyle}>
            워크스페이스 ID (workspaceId)
            <input
              type="text"
              data-testid="inv-upload-workspace-id-input"
              value={workspaceId}
              onChange={(e) => {
                handleFieldEdited();
                setWorkspaceId(e.target.value);
              }}
              placeholder="wsp_..."
              style={inputStyle}
            />
          </label>
        )}

        {kind === 'artifact' && (
          <>
            <label style={labelStyle}>
              실행 ID (runId)
              <input
                type="text"
                data-testid="inv-upload-run-id-input"
                value={runId}
                onChange={(e) => {
                  handleFieldEdited();
                  setRunId(e.target.value);
                }}
                placeholder="run_..."
                style={inputStyle}
              />
            </label>
            <label style={labelStyle}>
              아티팩트 ID (artifactId)
              <input
                type="text"
                data-testid="inv-upload-artifact-id-input"
                value={artifactId}
                onChange={(e) => {
                  handleFieldEdited();
                  setArtifactId(e.target.value);
                }}
                placeholder="art_..."
                style={inputStyle}
              />
            </label>
          </>
        )}

        <div style={{ display: 'flex', alignItems: 'flex-end', gap: '8px', flexWrap: 'wrap' }}>
          <button
            type="submit"
            data-testid="inv-upload-submit-btn"
            disabled={submitting || refreshRetrying}
            style={{
              padding: '7px 14px',
              fontSize: '0.75rem',
              fontWeight: 600,
              borderRadius: '6px',
              border: '1px solid transparent',
              backgroundColor: submitting || refreshRetrying ? 'var(--color-bg-surface)' : 'var(--color-brand-primary-bg)',
              color: submitting || refreshRetrying ? 'var(--color-text-muted)' : 'var(--color-brand-primary-fg)',
              cursor: submitting || refreshRetrying ? 'not-allowed' : 'pointer',
            }}
          >
            {submitting ? '등록 중…' : refreshRetrying ? '목록 재조회 중…' : '위치 등록'}
          </button>
        </div>
      </form>

      {selectedFileName && (
        <div
          data-testid="inv-upload-local-preview"
          style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', overflowWrap: 'anywhere' }}
        >
          이름과 크기를 읽은 파일 (올리지 않음): <strong>{selectedFileName}</strong>
          {selectedLocalHash && (
            <>
              {' '}· 클라이언트 원본 바이트 SHA-256 미리보기 (서버 검증 아님):{' '}
              <code data-testid="inv-upload-local-sha256">{selectedLocalHash}</code>
            </>
          )}
        </div>
      )}

      {lastSubmittedKey && (
        <div
          data-testid="inv-upload-idempotency-key"
          style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', overflowWrap: 'anywhere' }}
        >
          Idempotency-Key: <code>{lastSubmittedKey}</code>
        </div>
      )}

      {submitError && (
        <div
          role="alert"
          data-testid="inv-upload-error"
          style={{
            padding: '8px 10px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-surface)',
            border: '1px solid var(--color-status-lost)',
            color: 'var(--color-status-lost)',
            fontSize: '0.75rem',
            overflowWrap: 'anywhere',
          }}
        >
          ❌ 등록 실패: {submitError}
        </div>
      )}

      {partialWarning && (
        <div
          role="alert"
          data-testid="inv-upload-partial-warning"
          style={{
            padding: '8px 10px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-surface)',
            border: '1px solid var(--color-status-degraded)',
            color: 'var(--color-status-degraded)',
            fontSize: '0.75rem',
            overflowWrap: 'anywhere',
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '8px',
          }}
        >
          <span>⚠️ 부분 실패: {partialWarning}</span>
          {committedSubmission && (
            <button
              type="button"
              data-testid="inv-upload-refresh-retry-btn"
              disabled={refreshRetrying}
              onClick={() => void handleRetryRefresh(committedSubmission.location)}
              style={{
                padding: '4px 10px',
                fontSize: '0.75rem',
                borderRadius: '4px',
                border: '1px solid var(--color-status-degraded)',
                backgroundColor: 'var(--color-bg-subtle)',
                color: 'var(--color-status-degraded)',
                cursor: refreshRetrying ? 'not-allowed' : 'pointer',
              }}
            >
              {refreshRetrying ? '재조회 중…' : '목록 다시 불러오기'}
            </button>
          )}
        </div>
      )}

      {alreadyCommittedNotice && (
        <div
          role="status"
          data-testid="inv-upload-already-committed-status"
          style={{
            padding: '8px 10px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-surface)',
            border: '1px solid var(--color-border-strong)',
            color: 'var(--color-text-secondary)',
            fontSize: '0.75rem',
            overflowWrap: 'anywhere',
          }}
        >
          ℹ️ {alreadyCommittedNotice}
        </div>
      )}

      {receipt && (
        <div
          role="status"
          data-testid="inv-upload-success"
          style={{
            padding: '8px 10px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-surface)',
            border: '1px solid var(--color-status-online)',
            color: 'var(--color-status-online)',
            fontSize: '0.75rem',
            overflowWrap: 'anywhere',
          }}
        >
          ✔ 위치 등록 완료 (파일은 올리지 않음): <code>{receipt.uri}</code>
          {receiptVersion ? ` (v${receiptVersion})` : ''} ·{' '}
          {receipt.byteSize} bytes · locationId: <code>{receipt.locationId}</code> (현재 바이트 가용성은 실행 시 재검증 필요)
        </div>
      )}
    </section>
  );
};
