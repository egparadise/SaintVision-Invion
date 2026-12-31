import React, { useState, useEffect, useRef } from 'react';
import { Button } from '@/shared/ui/Button';
import {
  createDataset,
  registerDatasetVersion,
  commitStoredModel,
  measureStoredModel,
  createMutationIdempotencyKey,
  formatDatasetCommitmentError,
  type DatasetSensitivity,
  type StoredModelClassification,
  type DatasetCreateResponse,
  type DatasetVersionRegisterResponse,
  type StoredCommitmentResponse,
  type FormattedDatasetCommitmentError,
} from '@/shared/api/datasetStorageCommitment';

export interface DatasetAndStorageCommitmentPanelProps {
  projectId: string;
  initialModelId?: string;
  initialVersion?: string;
  canRequest: boolean;
  canApprove: boolean;
}

const INPUT_STYLE: React.CSSProperties = {
  padding: '6px 8px',
  borderRadius: '4px',
  border: '1px solid var(--color-border-strong)',
  backgroundColor: 'var(--color-bg-base)',
  color: 'var(--color-text-primary)',
  fontSize: '12px',
};

const LABEL_STYLE: React.CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: '4px',
  fontSize: '11px',
  fontWeight: 600,
  color: 'var(--color-text-secondary)',
};

const CARD_STYLE: React.CSSProperties = {
  border: '1px solid var(--color-border-strong)',
  borderRadius: '8px',
  padding: '14px',
  backgroundColor: 'var(--color-bg-surface)',
  display: 'flex',
  flexDirection: 'column',
  gap: '10px',
};

function renderErrorBox(err: FormattedDatasetCommitmentError, testId: string): React.ReactNode {
  return (
    <div
      role="alert"
      data-testid={testId}
      data-error-category={err.category}
      style={{
        padding: '10px 12px',
        borderRadius: '6px',
        border: '1px solid var(--color-status-offline)',
        backgroundColor: 'var(--color-bg-subtle)',
        color: 'var(--color-status-offline)',
        fontSize: '12px',
        display: 'flex',
        flexDirection: 'column',
        gap: '4px',
      }}
    >
      <div style={{ fontWeight: 700 }}>
        {err.heading}
        {err.code ? ` [${err.code}]` : ''}
        {err.status ? ` (HTTP ${err.status})` : ''}
      </div>
      <div>{err.detail}</div>
      {err.preserveIdempotencyKey && (
        <div style={{ fontSize: '11px', color: 'var(--color-text-muted)' }}>
          중복 방지를 위해 같은 Idempotency-Key가 유지됩니다. 입력값을 바꾸지 않고 다시 요청할 수 있습니다.
        </div>
      )}
    </div>
  );
}

// A project owns its form state, outstanding requests and retry keys. Late
// responses can only update the unmounted form from the previous project.
export function DatasetAndStorageCommitmentPanel(props: DatasetAndStorageCommitmentPanelProps) {
  return <ProjectForm key={props.projectId} {...props} />;
}

const ProjectForm: React.FC<DatasetAndStorageCommitmentPanelProps> = ({
  projectId,
  initialModelId = '',
  initialVersion = '',
  canRequest,
  canApprove,
}) => {
  const effectiveCanRequest = canRequest === true;
  const effectiveCanApprove = canApprove === true;

  // 1) Dataset creation (POST /v1/projects/{project_id}/datasets)
  const [dsName, setDsName] = useState('');
  const [dsSensitivity, setDsSensitivity] = useState<DatasetSensitivity>('internal');
  const [dsDescription, setDsDescription] = useState('');
  const [dsLoading, setDsLoading] = useState(false);
  const [dsError, setDsError] = useState<FormattedDatasetCommitmentError | null>(null);
  const [dsResult, setDsResult] = useState<DatasetCreateResponse | null>(null);
  const dsIdempRef = useRef<{ signature: string; key: string } | null>(null);

  // 2) Dataset version registration (POST /v1/projects/{project_id}/datasets/{dataset_id}/versions)
  const [verDatasetId, setVerDatasetId] = useState('');
  const [verTag, setVerTag] = useState('');
  const [verSha256, setVerSha256] = useState('');
  const [verByteSize, setVerByteSize] = useState('');
  const [verRecordCount, setVerRecordCount] = useState('');
  const [verUri, setVerUri] = useState('');
  const [verLoading, setVerLoading] = useState(false);
  const [verError, setVerError] = useState<FormattedDatasetCommitmentError | null>(null);
  const [verResult, setVerResult] = useState<DatasetVersionRegisterResponse | null>(null);
  const verIdempRef = useRef<{ signature: string; key: string } | null>(null);

  // 3) Model storage commitment (POST /v1/projects/{project_id}/models/{model_id}/versions/{version}/storage-commitment)
  const [commitModelId, setCommitModelId] = useState(initialModelId);
  const [commitVersion, setCommitVersion] = useState(initialVersion);
  const [commitLicensePolicy, setCommitLicensePolicy] = useState('');
  const [commitClassification, setCommitClassification] = useState<StoredModelClassification>('internal');
  const [commitLoading, setCommitLoading] = useState(false);
  const [commitError, setCommitError] = useState<FormattedDatasetCommitmentError | null>(null);
  const [commitResult, setCommitResult] = useState<StoredCommitmentResponse | null>(null);
  const commitIdempRef = useRef<{ signature: string; key: string } | null>(null);

  useEffect(() => {
    if (initialModelId && !commitModelId) {
      setCommitModelId(initialModelId);
    }
  }, [initialModelId, commitModelId]);

  useEffect(() => {
    if (initialVersion && !commitVersion) {
      setCommitVersion(initialVersion);
    }
  }, [initialVersion, commitVersion]);

  const handleCreateDataset = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!effectiveCanRequest) {
      setDsError({
        category: 'permission_denied',
        heading: '권한 없음',
        detail: '요청 권한(canRequest)이 없어 데이터셋을 등록할 수 없습니다.',
        retryable: false,
        preserveIdempotencyKey: false,
      });
      return;
    }
    if (!projectId.trim() || !dsName.trim()) {
      setDsError({
        category: 'validation_error',
        heading: '입력 형식 오류',
        detail: '프로젝트 ID와 데이터셋 이름을 모두 입력해야 합니다.',
        retryable: false,
        preserveIdempotencyKey: false,
      });
      return;
    }

    const signature = JSON.stringify({
      projectId: projectId.trim(),
      name: dsName.trim(),
      sensitivity: dsSensitivity,
      description: dsDescription.trim(),
    });
    if (!dsIdempRef.current || dsIdempRef.current.signature !== signature) {
      dsIdempRef.current = { signature, key: createMutationIdempotencyKey('dst') };
    }
    const idempotencyKey = dsIdempRef.current.key;

    setDsResult(null);
    setDsLoading(true);
    setDsError(null);
    try {
      const created = await createDataset(
        projectId.trim(),
        {
          name: dsName.trim(),
          sensitivity: dsSensitivity,
          ...(dsDescription.trim() ? { description: dsDescription.trim() } : {}),
        },
        idempotencyKey,
      );
      setDsResult(created);
      setVerDatasetId(created.datasetId);
      dsIdempRef.current = null;
    } catch (err) {
      const formatted = formatDatasetCommitmentError(err, 'dataset_create');
      setDsError(formatted);
      if (!formatted.preserveIdempotencyKey) {
        dsIdempRef.current = null;
      }
    } finally {
      setDsLoading(false);
    }
  };

  const handleRegisterDatasetVersion = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!effectiveCanRequest) {
      setVerError({
        category: 'permission_denied',
        heading: '권한 없음',
        detail: '요청 권한(canRequest)이 없어 데이터셋 버전을 등록할 수 없습니다.',
        retryable: false,
        preserveIdempotencyKey: false,
      });
      return;
    }
    const parsedBytes = Number(verByteSize.trim());
    const parsedRecords = Number(verRecordCount.trim());
    if (
      !projectId.trim() ||
      !verDatasetId.trim() ||
      !verTag.trim() ||
      !verSha256.trim() ||
      !verUri.trim() ||
      verByteSize.trim() === '' ||
      verRecordCount.trim() === '' ||
      !Number.isSafeInteger(parsedBytes) ||
      parsedBytes < 0 ||
      !Number.isSafeInteger(parsedRecords) ||
      parsedRecords < 0
    ) {
      setVerError({
        category: 'validation_error',
        heading: '입력 형식 오류',
        detail: '데이터셋 ID, 버전, SHA-256(64자), 0 이상 정수인 바이트 크기·레코드 수, URI를 모두 입력해야 합니다.',
        retryable: false,
        preserveIdempotencyKey: false,
      });
      return;
    }

    const signature = JSON.stringify({
      projectId: projectId.trim(),
      datasetId: verDatasetId.trim(),
      version: verTag.trim(),
      contentSha256: verSha256.trim(),
      byteSize: parsedBytes,
      recordCount: parsedRecords,
      uri: verUri.trim(),
    });
    if (!verIdempRef.current || verIdempRef.current.signature !== signature) {
      verIdempRef.current = { signature, key: createMutationIdempotencyKey('dsv') };
    }
    const idempotencyKey = verIdempRef.current.key;

    setVerResult(null);
    setVerLoading(true);
    setVerError(null);
    try {
      const registered = await registerDatasetVersion(
        projectId.trim(),
        verDatasetId.trim(),
        {
          version: verTag.trim(),
          contentSha256: verSha256.trim(),
          byteSize: parsedBytes,
          recordCount: parsedRecords,
          uri: verUri.trim(),
        },
        idempotencyKey,
      );
      setVerResult(registered);
      verIdempRef.current = null;
    } catch (err) {
      const formatted = formatDatasetCommitmentError(err, 'dataset_version');
      setVerError(formatted);
      if (!formatted.preserveIdempotencyKey) {
        verIdempRef.current = null;
      }
    } finally {
      setVerLoading(false);
    }
  };

  const [fileUri, setFileUri] = useState('');
  const [measurement, setMeasurement] = useState('');
  const [measuring, setMeasuring] = useState(false);
  const [measureError, setMeasureError] = useState<FormattedDatasetCommitmentError | null>(null);
  const measureKey = useRef<{ signature: string; key: string } | null>(null);
  const resetMeasurement = () => {
    setMeasurement('');
    setMeasureError(null);
    setCommitError(null);
    setCommitResult(null);
  };
  const handleMeasure = async () => {
    if (measuring || commitLoading || !effectiveCanApprove) return;
    resetMeasurement();
    setMeasuring(true);
    const signature = JSON.stringify([projectId, commitModelId.trim(), commitVersion.trim(), fileUri.trim()]);
    try {
      if (measureKey.current?.signature !== signature) {
        measureKey.current = { signature, key: createMutationIdempotencyKey('scm') };
      }
      setMeasurement(await measureStoredModel(projectId, commitModelId, commitVersion, fileUri.trim(), measureKey.current.key));
      measureKey.current = null;
    } catch (err) {
      const formatted = formatDatasetCommitmentError(err, 'storage_commitment');
      setMeasureError(formatted.category === 'commitment_unconfirmed' ? {
        ...formatted, heading: '저장 파일을 측정할 수 없습니다',
        detail: '파일 URI와 판본을 확인하고 등록된 모델의 크기와 해시가 파일과 일치하는지 확인하세요.',
      } : formatted);
      if (!formatted.preserveIdempotencyKey) measureKey.current = null;
    } finally {
      setMeasuring(false);
    }
  };

  const handleCommitStoredModel = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!effectiveCanApprove) {
      setCommitError({
        category: 'permission_denied',
        heading: '권한 없음',
        detail: '승인 권한(canApprove)이 없어 저장 모델 확정을 기록할 수 없습니다.',
        retryable: false,
        preserveIdempotencyKey: false,
      });
      return;
    }
    if (
      !projectId.trim() ||
      !commitModelId.trim() ||
      !commitVersion.trim() ||
      !commitLicensePolicy.trim()
    ) {
      setCommitError({
        category: 'validation_error',
        heading: '입력 형식 오류',
        detail: '프로젝트 ID, 모델 ID, 버전, 라이선스 정책을 모두 입력해야 합니다.',
        retryable: false,
        preserveIdempotencyKey: false,
      });
      return;
    }

    const signature = JSON.stringify({
      projectId: projectId.trim(),
      modelId: commitModelId.trim(),
      version: commitVersion.trim(),
      licensePolicy: commitLicensePolicy.trim(),
      classification: commitClassification,
    });
    if (!commitIdempRef.current || commitIdempRef.current.signature !== signature) {
      commitIdempRef.current = { signature, key: createMutationIdempotencyKey('scm') };
    }
    const idempotencyKey = commitIdempRef.current.key;

    setCommitResult(null);
    setCommitLoading(true);
    setCommitError(null);
    try {
      const committed = await commitStoredModel(
        projectId.trim(),
        commitModelId.trim(),
        commitVersion.trim(),
        {
          licensePolicy: commitLicensePolicy.trim(),
          classification: commitClassification,
        },
        idempotencyKey,
      );
      setCommitResult(committed);
      commitIdempRef.current = null;
    } catch (err) {
      const formatted = formatDatasetCommitmentError(err, 'storage_commitment');
      setCommitError(formatted);
      if (!formatted.preserveIdempotencyKey) {
        commitIdempRef.current = null;
      }
    } finally {
      setCommitLoading(false);
    }
  };

  return (
    <div
      data-testid="dataset-storage-commitment-panel"
      style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}
    >
      {/* Section 1: Dataset Creation */}
      <section aria-labelledby="dataset-create-heading" style={CARD_STYLE}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
          <h4 id="dataset-create-heading" style={{ margin: 0, fontSize: '13px', color: 'var(--color-text-primary)' }}>
            1. 데이터셋 등록 (POST /datasets)
          </h4>
          <span style={{ fontSize: '11px', color: 'var(--color-text-muted)' }}>
            필요 권한: <code>canRequest</code>
          </span>
        </div>

        {!effectiveCanRequest && (
          <div
            data-testid="dataset-create-permission-banner"
            style={{
              fontSize: '12px',
              padding: '8px 10px',
              borderRadius: '6px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-strong)',
              color: 'var(--color-text-secondary)',
            }}
          >
            요청 권한(canRequest)이 없어 데이터셋 및 버전 등록을 실행할 수 없습니다.
          </div>
        )}

        <form onSubmit={handleCreateDataset} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '10px' }}>
          <label style={LABEL_STYLE}>
            데이터셋 이름 (name)
            <input
              type="text"
              data-testid="input-dataset-name"
              value={dsName}
              onChange={(e) => setDsName(e.target.value)}
              placeholder="예: training-corpus-v1"
              style={INPUT_STYLE}
            />
          </label>
          <label style={LABEL_STYLE}>
            민감도 (sensitivity)
            <select
              data-testid="select-dataset-sensitivity"
              value={dsSensitivity}
              onChange={(e) => setDsSensitivity(e.target.value as DatasetSensitivity)}
              style={INPUT_STYLE}
            >
              <option value="synthetic">synthetic (합성)</option>
              <option value="internal">internal (내부)</option>
              <option value="restricted">restricted (제한)</option>
            </select>
          </label>
          <label style={{ ...LABEL_STYLE, gridColumn: '1 / -1' }}>
            설명 (description · 선택)
            <input
              type="text"
              data-testid="input-dataset-description"
              value={dsDescription}
              onChange={(e) => setDsDescription(e.target.value)}
              placeholder="선택 입력 (최대 4096자)"
              style={INPUT_STYLE}
            />
          </label>
          <div style={{ gridColumn: '1 / -1', display: 'flex', alignItems: 'center', gap: '10px' }}>
            <Button
              type="submit"
              size="sm"
              variant="primary"
              data-testid="btn-create-dataset"
              disabled={dsLoading || !effectiveCanRequest || !projectId.trim() || !dsName.trim()}
              aria-disabled={dsLoading || !effectiveCanRequest || !projectId.trim() || !dsName.trim()}
            >
              {dsLoading ? '데이터셋 등록 중...' : '데이터셋 생성'}
            </Button>
            <span style={{ fontSize: '11px', color: 'var(--color-text-muted)' }}>
              <code>/v1/projects/{projectId || '{project_id}'}/datasets</code>
            </span>
          </div>
        </form>

        {dsError && renderErrorBox(dsError, 'dataset-create-error')}

        {dsResult && (
          <div
            data-testid="dataset-create-result"
            style={{
              padding: '10px 12px',
              borderRadius: '6px',
              border: '1px solid var(--color-border-strong)',
              backgroundColor: 'var(--color-bg-subtle)',
              fontSize: '12px',
              display: 'flex',
              flexDirection: 'column',
              gap: '4px',
            }}
          >
            <div style={{ fontWeight: 700, color: 'var(--color-text-primary)' }}>데이터셋이 등록되었습니다.</div>
            <div>데이터셋 ID: <code data-testid="created-dataset-id">{dsResult.datasetId}</code></div>
            <div>프로젝트 ID: <code>{dsResult.projectId}</code></div>
            <div>이름 / 민감도: <code>{dsResult.name}</code> / <code>{dsResult.sensitivity}</code></div>
            {dsResult.description !== undefined && dsResult.description !== null && (
              <div>설명: {dsResult.description}</div>
            )}
          </div>
        )}
      </section>

      {/* Section 2: Dataset Version Registration */}
      <section aria-labelledby="dataset-version-heading" style={CARD_STYLE}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
          <h4 id="dataset-version-heading" style={{ margin: 0, fontSize: '13px', color: 'var(--color-text-primary)' }}>
            2. 데이터셋 버전 등록 (POST /datasets/{'{dataset_id}'}/versions)
          </h4>
          <span style={{ fontSize: '11px', color: 'var(--color-text-muted)' }}>
            필요 권한: <code>canRequest</code>
          </span>
        </div>

        <div
          data-testid="dataset-declared-guidance"
          style={{
            padding: '8px 10px',
            borderRadius: '6px',
            border: '1px solid var(--color-border-strong)',
            backgroundColor: 'var(--color-bg-subtle)',
            fontSize: '12px',
            color: 'var(--color-text-secondary)',
          }}
        >
          안내: 데이터셋 버전의 크기·건수·해시는 <strong>등록한 사람이 신고한 값(metadataSource=declared)</strong>으로 기록되며,
          서버 응답의 <code>storageMetadataMatched</code> 값은 저장소에 기록된 해시·크기와 일치하는지만 나타내며, 저장된 파일을 읽어 확인한 결과가 아닙니다.
        </div>

        <form onSubmit={handleRegisterDatasetVersion} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '10px' }}>
          <label style={LABEL_STYLE}>
            데이터셋 ID (datasetId)
            <input
              type="text"
              data-testid="input-dataset-version-dataset-id"
              value={verDatasetId}
              onChange={(e) => setVerDatasetId(e.target.value)}
              placeholder="dst_..."
              style={INPUT_STYLE}
            />
          </label>
          <label style={LABEL_STYLE}>
            버전 (version)
            <input
              type="text"
              data-testid="input-dataset-version-tag"
              value={verTag}
              onChange={(e) => setVerTag(e.target.value)}
              placeholder="예: 1.0.0"
              style={INPUT_STYLE}
            />
          </label>
          <label style={LABEL_STYLE}>
            바이트 크기 (byteSize)
            <input
              type="number"
              min={0}
              step={1}
              data-testid="input-dataset-version-bytes"
              value={verByteSize}
              onChange={(e) => setVerByteSize(e.target.value)}
              placeholder="예: 1024"
              style={INPUT_STYLE}
            />
          </label>
          <label style={LABEL_STYLE}>
            레코드 수 (recordCount)
            <input
              type="number"
              min={0}
              step={1}
              data-testid="input-dataset-version-records"
              value={verRecordCount}
              onChange={(e) => setVerRecordCount(e.target.value)}
              placeholder="예: 500"
              style={INPUT_STYLE}
            />
          </label>
          <label style={{ ...LABEL_STYLE, gridColumn: '1 / -1' }}>
            내용 SHA-256 (contentSha256)
            <input
              type="text"
              data-testid="input-dataset-version-sha256"
              value={verSha256}
              onChange={(e) => setVerSha256(e.target.value)}
              placeholder="64자리 소문자 16진수"
              style={INPUT_STYLE}
            />
          </label>
          <label style={{ ...LABEL_STYLE, gridColumn: '1 / -1' }}>
            저장 위치 URI (uri)
            <span>업로드한 데이터셋은 파일 화면에서 파일 번호와 판본 번호가 포함된 URI를 복사하세요.</span>
            <input
              type="text"
              data-testid="input-dataset-version-uri"
              value={verUri}
              onChange={(e) => setVerUri(e.target.value)}
              placeholder="예: inv://files/<파일 번호>/<판본 번호> 또는 s3://bucket/path"
              style={INPUT_STYLE}
            />
          </label>
          <div style={{ gridColumn: '1 / -1', display: 'flex', alignItems: 'center', gap: '10px' }}>
            <Button
              type="submit"
              size="sm"
              variant="primary"
              data-testid="btn-register-dataset-version"
              disabled={
                verLoading ||
                !effectiveCanRequest ||
                !projectId.trim() ||
                !verDatasetId.trim() ||
                !verTag.trim() ||
                !verSha256.trim() ||
                !verUri.trim() ||
                verByteSize.trim() === '' ||
                verRecordCount.trim() === ''
              }
              aria-disabled={
                verLoading ||
                !effectiveCanRequest ||
                !projectId.trim() ||
                !verDatasetId.trim() ||
                !verTag.trim() ||
                !verSha256.trim() ||
                !verUri.trim() ||
                verByteSize.trim() === '' ||
                verRecordCount.trim() === ''
              }
            >
              {verLoading ? '버전 등록 중...' : '데이터셋 버전 등록'}
            </Button>
          </div>
        </form>

        {verError && renderErrorBox(verError, 'dataset-version-error')}

        {verResult && (
          <div
            data-testid="dataset-version-result"
            style={{
              padding: '10px 12px',
              borderRadius: '6px',
              border: '1px solid var(--color-border-strong)',
              backgroundColor: 'var(--color-bg-subtle)',
              fontSize: '12px',
              display: 'flex',
              flexDirection: 'column',
              gap: '4px',
            }}
          >
            <div style={{ fontWeight: 700, color: 'var(--color-text-primary)' }}>
              데이터셋 버전이 등록되었습니다.
            </div>
            <div
              data-testid="dataset-version-declared-notice"
              style={{ fontWeight: 600, color: 'var(--color-text-secondary)' }}
            >
              출처 구분: 등록한 사람이 신고한 값입니다 (metadataSource={verResult.metadataSource})
            </div>
            <div>데이터셋 버전 ID: <code data-testid="created-dataset-version-id">{verResult.datasetVersionId}</code></div>
            <div>데이터셋 ID / 버전: <code>{verResult.datasetId}</code> / <code>{verResult.version}</code></div>
            <div>SHA-256: <code>{verResult.contentSha256}</code></div>
            <div>바이트 크기 / 레코드 수: <code>{verResult.byteSize}</code> / <code>{verResult.recordCount}</code></div>
            <div>URI: <code>{verResult.uri}</code></div>
            <div data-testid="dataset-version-storage-matched">
              저장소 메타데이터 대조(storageMetadataMatched):{' '}
              <code>{String(verResult.storageMetadataMatched)}</code>{' '}
              ({verResult.storageMetadataMatched ? '저장소 객체 메타데이터와 일치함' : '저장소 객체 메타데이터 미대조 또는 외부 위치'})
            </div>
          </div>
        )}
      </section>

      {/* Section 3: Model Storage Commitment */}
      <section aria-labelledby="storage-commitment-heading" style={CARD_STYLE}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
          <h4 id="storage-commitment-heading" style={{ margin: 0, fontSize: '13px', color: 'var(--color-text-primary)' }}>
            3. 저장 모델 확정 (POST /models/{'{model_id}'}/versions/{'{version}'}/storage-commitment)
          </h4>
          <span style={{ fontSize: '11px', color: 'var(--color-text-muted)' }}>
            필요 권한: <code>canApprove</code>
          </span>
        </div>

        <div
          data-testid="storage-commitment-scope-notice"
          style={{
            padding: '8px 10px',
            borderRadius: '6px',
            border: '1px solid var(--color-border-strong)',
            backgroundColor: 'var(--color-bg-subtle)',
            fontSize: '12px',
            color: 'var(--color-text-secondary)',
          }}
        >
          중요: 저장 모델 확정은 <strong>저장된 파일 확인일 뿐 기기 설치나 실행 확인이 아닙니다</strong>{' '}
          (<code>evidenceKind=stored-object-v1</code>, <code>provesNodeReadiness=false</code>,{' '}
          <code>executionVerified=false</code>).
        </div>

        {!effectiveCanApprove && (
          <div
            data-testid="storage-commitment-permission-banner"
            style={{
              fontSize: '12px',
              padding: '8px 10px',
              borderRadius: '6px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-status-offline)',
              color: 'var(--color-status-offline)',
            }}
          >
            승인 권한(canApprove)이 없어 저장 모델 확정을 실행할 수 없습니다.
          </div>
        )}

        <form onSubmit={handleCommitStoredModel} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '10px' }}>
          <label style={LABEL_STYLE}>
            모델 ID (modelId)
            <input
              type="text"
              data-testid="input-commitment-model-id"
              value={commitModelId}
              disabled={measuring || commitLoading}
              onChange={(e) => { resetMeasurement(); setCommitModelId(e.target.value); }}
              placeholder="mdl_..."
              style={INPUT_STYLE}
            />
          </label>
          <label style={LABEL_STYLE}>
            모델 버전 (version)
            <input
              type="text"
              data-testid="input-commitment-version"
              value={commitVersion}
              disabled={measuring || commitLoading}
              onChange={(e) => { resetMeasurement(); setCommitVersion(e.target.value); }}
              placeholder="예: 1.0.0"
              style={INPUT_STYLE}
            />
          </label>
          <label style={LABEL_STYLE}>
            모델 파일 URI
            <input data-testid="input-measurement-uri" value={fileUri} style={INPUT_STYLE}
              disabled={measuring || commitLoading}
              onChange={(e) => { resetMeasurement(); setFileUri(e.target.value); }}
              placeholder="inv://files/<파일 번호>/<판본 번호>" />
          </label>
          <div style={{ gridColumn: '1 / -1' }}>
            <p>파일 화면에서 모델 파일의 URI를 복사하세요. 서버가 파일을 읽고 등록된 크기와 해시를 확인합니다.</p>
            <Button type="button" size="sm" data-testid="btn-measure-stored-model" onClick={handleMeasure}
              disabled={!effectiveCanApprove || measuring || commitLoading || !projectId.trim() ||
                !commitModelId.trim() || !commitVersion.trim() || !fileUri.trim()}>
              {measuring ? '측정 중…' : '저장 파일 측정'}
            </Button>
            {measurement && <p role="status">측정 완료 <code data-testid="stored-measurement-id">{measurement}</code></p>}
            {measureError && renderErrorBox(measureError, 'storage-measurement-error')}
          </div>
          <label style={LABEL_STYLE}>
            라이선스 정책 (licensePolicy)
            <input
              type="text"
              data-testid="input-commitment-license"
              value={commitLicensePolicy}
              onChange={(e) => setCommitLicensePolicy(e.target.value)}
              placeholder="예: Apache-2.0"
              style={INPUT_STYLE}
            />
          </label>
          <label style={LABEL_STYLE}>
            분류 등급 (classification)
            <select
              data-testid="select-commitment-classification"
              value={commitClassification}
              onChange={(e) => setCommitClassification(e.target.value as StoredModelClassification)}
              style={INPUT_STYLE}
            >
              <option value="public">public (공개)</option>
              <option value="internal">internal (내부)</option>
              <option value="restricted">restricted (제한)</option>
            </select>
          </label>
          <div style={{ gridColumn: '1 / -1', display: 'flex', alignItems: 'center', gap: '10px' }}>
            <Button
              type="submit"
              size="sm"
              variant="primary"
              data-testid="btn-commit-stored-model"
              disabled={
                measuring || commitLoading ||
                !effectiveCanApprove ||
                !projectId.trim() ||
                !commitModelId.trim() ||
                !commitVersion.trim() ||
                !commitLicensePolicy.trim()
              }
              aria-disabled={
                measuring || commitLoading ||
                !effectiveCanApprove ||
                !projectId.trim() ||
                !commitModelId.trim() ||
                !commitVersion.trim() ||
                !commitLicensePolicy.trim()
              }
            >
              {commitLoading ? '저장 모델 확정 중...' : '저장 모델 확정 기록'}
            </Button>
          </div>
        </form>

        {commitError && renderErrorBox(commitError, 'storage-commitment-error')}

        {commitResult && (
          <div
            data-testid="storage-commitment-result"
            style={{
              padding: '10px 12px',
              borderRadius: '6px',
              border: '1px solid var(--color-border-strong)',
              backgroundColor: 'var(--color-bg-subtle)',
              fontSize: '12px',
              display: 'flex',
              flexDirection: 'column',
              gap: '4px',
            }}
          >
            <div style={{ fontWeight: 700, color: 'var(--color-text-primary)' }}>
              저장 모델 확정이 기록되었습니다 (committed={String(commitResult.committed)}).
            </div>
            <div
              data-testid="storage-commitment-truth-warning"
              style={{ fontWeight: 600, color: 'var(--color-text-secondary)' }}
            >
              증거 범위: 저장된 파일 확인일 뿐 기기 설치나 실행 확인이 아닙니다 (evidenceKind={commitResult.evidenceKind}, provesNodeReadiness={String(commitResult.provesNodeReadiness)}, executionVerified={String(commitResult.executionVerified)})
            </div>
            <div>모델 ID / 버전: <code>{commitResult.modelId}</code> / <code>{commitResult.version}</code></div>
            <div>원천 실행 ID (sourceRunId): <code>{commitResult.sourceRunId}</code></div>
            <div>계측 ID (measurementId): <code data-testid="commitment-measurement-id">{commitResult.measurementId}</code></div>
            <div>매니페스트 해시 (manifestHash): <code>{commitResult.manifestHash}</code></div>
          </div>
        )}
      </section>
    </div>
  );
};
