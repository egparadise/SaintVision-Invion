import { apiClient, ApiError } from './client';
import { generateIdempotencyKey } from './modelRegistryObservation';

export type DatasetSensitivity = 'synthetic' | 'internal' | 'restricted';
export type StoredModelClassification = 'public' | 'internal' | 'restricted';

export interface DatasetCreateRequest {
  name: string;
  sensitivity: DatasetSensitivity;
  description?: string | null;
}

export interface DatasetCreateResponse {
  datasetId: string;
  projectId: string;
  name: string;
  sensitivity: DatasetSensitivity;
  description?: string | null;
}

export interface DatasetVersionRegisterRequest {
  version: string;
  contentSha256: string;
  byteSize: number;
  recordCount: number;
  uri: string;
}

export interface DatasetVersionRegisterResponse {
  datasetId: string;
  projectId: string;
  datasetVersionId: string;
  version: string;
  contentSha256: string;
  byteSize: number;
  recordCount: number;
  uri: string;
  metadataSource: 'declared';
  storageMetadataMatched: boolean;
}

export interface StoredCommitmentRequest {
  licensePolicy: string;
  classification: StoredModelClassification;
}

export interface StoredCommitmentResponse {
  modelId: string;
  version: string;
  sourceRunId: string;
  manifestHash: string;
  measurementId: string;
  committed: true;
  evidenceKind: 'stored-object-v1';
  provesNodeReadiness: false;
  executionVerified: false;
}

export type DatasetCommitmentErrorCategory =
  | 'permission_denied'
  | 'commitment_unconfirmed'
  | 'content_conflict'
  | 'not_found'
  | 'validation_error'
  | 'network_or_lost_response'
  | 'contract_mismatch'
  | 'unknown_error';

export interface FormattedDatasetCommitmentError {
  category: DatasetCommitmentErrorCategory;
  heading: string;
  detail: string;
  code?: string;
  status?: number;
  retryable: boolean;
  preserveIdempotencyKey: boolean;
}

const DATASET_ID_RE = /^dst_[0-9A-HJKMNP-TV-Z]{26}$/;
const DATASET_VERSION_ID_RE = /^dsv_[0-9A-HJKMNP-TV-Z]{26}$/;
const PROJECT_ID_RE = /^prj_[0-9A-HJKMNP-TV-Z]{26}$/;
const MODEL_ID_RE = /^mdl_[0-9A-HJKMNP-TV-Z]{26}$/;
const RUN_ID_RE = /^run_[0-9A-HJKMNP-TV-Z]{26}$/;
const MEASUREMENT_ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const HEX_64_RE = /^[0-9a-f]{64}$/;
const VALID_SENSITIVITIES = new Set<string>(['synthetic', 'internal', 'restricted']);

const DATASET_CREATE_REQUIRED_KEYS = new Set(['datasetId', 'projectId', 'name', 'sensitivity']);
const DATASET_CREATE_ALLOWED_KEYS = new Set(['datasetId', 'projectId', 'name', 'sensitivity', 'description']);

const DATASET_REGISTER_KEYS = new Set([
  'datasetId',
  'projectId',
  'datasetVersionId',
  'version',
  'contentSha256',
  'byteSize',
  'recordCount',
  'uri',
  'metadataSource',
  'storageMetadataMatched',
]);

const STORED_COMMITMENT_KEYS = new Set([
  'modelId',
  'version',
  'sourceRunId',
  'manifestHash',
  'measurementId',
  'committed',
  'evidenceKind',
  'provesNodeReadiness',
  'executionVerified',
]);

export function createMutationIdempotencyKey(prefix: 'dst' | 'dsv' | 'scm'): string {
  return generateIdempotencyKey(prefix);
}

export function isDatasetCreateResponse(value: unknown): value is DatasetCreateResponse {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record);
  if (!keys.every((k) => DATASET_CREATE_ALLOWED_KEYS.has(k))) return false;
  for (const required of DATASET_CREATE_REQUIRED_KEYS) {
    if (!(required in record)) return false;
  }
  const descValid =
    !('description' in record) ||
    record.description === null ||
    (typeof record.description === 'string' && record.description.length <= 4096);

  return (
    typeof record.datasetId === 'string' &&
    DATASET_ID_RE.test(record.datasetId) &&
    typeof record.projectId === 'string' &&
    PROJECT_ID_RE.test(record.projectId) &&
    typeof record.name === 'string' &&
    record.name.length >= 1 &&
    record.name.length <= 128 &&
    typeof record.sensitivity === 'string' &&
    VALID_SENSITIVITIES.has(record.sensitivity) &&
    descValid
  );
}

export function isDatasetVersionRegisterResponse(value: unknown): value is DatasetVersionRegisterResponse {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record);
  if (keys.length !== DATASET_REGISTER_KEYS.size) return false;
  if (!keys.every((k) => DATASET_REGISTER_KEYS.has(k))) return false;

  return (
    typeof record.datasetId === 'string' &&
    DATASET_ID_RE.test(record.datasetId) &&
    typeof record.projectId === 'string' &&
    PROJECT_ID_RE.test(record.projectId) &&
    typeof record.datasetVersionId === 'string' &&
    DATASET_VERSION_ID_RE.test(record.datasetVersionId) &&
    typeof record.version === 'string' &&
    record.version.length >= 1 &&
    record.version.length <= 64 &&
    typeof record.contentSha256 === 'string' &&
    HEX_64_RE.test(record.contentSha256) &&
    typeof record.byteSize === 'number' &&
    Number.isSafeInteger(record.byteSize) &&
    record.byteSize >= 0 &&
    typeof record.recordCount === 'number' &&
    Number.isSafeInteger(record.recordCount) &&
    record.recordCount >= 0 &&
    typeof record.uri === 'string' &&
    record.uri.length >= 1 &&
    record.uri.length <= 2048 &&
    record.metadataSource === 'declared' &&
    typeof record.storageMetadataMatched === 'boolean'
  );
}

export function isStoredCommitmentResponse(value: unknown): value is StoredCommitmentResponse {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record);
  if (keys.length !== STORED_COMMITMENT_KEYS.size) return false;
  if (!keys.every((k) => STORED_COMMITMENT_KEYS.has(k))) return false;

  return (
    typeof record.modelId === 'string' &&
    MODEL_ID_RE.test(record.modelId) &&
    typeof record.version === 'string' &&
    record.version.length >= 1 &&
    record.version.length <= 64 &&
    typeof record.sourceRunId === 'string' &&
    RUN_ID_RE.test(record.sourceRunId) &&
    typeof record.manifestHash === 'string' &&
    HEX_64_RE.test(record.manifestHash) &&
    typeof record.measurementId === 'string' &&
    MEASUREMENT_ID_RE.test(record.measurementId) &&
    record.committed === true &&
    record.evidenceKind === 'stored-object-v1' &&
    record.provesNodeReadiness === false &&
    record.executionVerified === false
  );
}

export async function createDataset(
  projectId: string,
  payload: DatasetCreateRequest,
  idempotencyKey: string,
): Promise<DatasetCreateResponse> {
  if (!projectId.trim()) throw new Error('프로젝트 ID를 입력해야 합니다.');
  if (!idempotencyKey.trim()) throw new Error('Idempotency-Key가 필요합니다.');

  const body: DatasetCreateRequest = {
    name: payload.name.trim(),
    sensitivity: payload.sensitivity,
    ...(payload.description !== undefined && payload.description !== null && payload.description.trim() !== ''
      ? { description: payload.description.trim() }
      : {}),
  };

  const data = await apiClient<unknown>(
    `/v1/projects/${encodeURIComponent(projectId.trim())}/datasets`,
    {
      method: 'POST',
      body: JSON.stringify(body),
      idempotencyKey,
      expectedStatus: 201,
    },
  );

  if (!isDatasetCreateResponse(data)) {
    throw new Error('계약 불일치: 데이터셋 생성 응답 형식이 서버 스키마와 일치하지 않습니다.');
  }
  return data;
}

export async function registerDatasetVersion(
  projectId: string,
  datasetId: string,
  payload: DatasetVersionRegisterRequest,
  idempotencyKey: string,
): Promise<DatasetVersionRegisterResponse> {
  if (!projectId.trim()) throw new Error('프로젝트 ID를 입력해야 합니다.');
  if (!datasetId.trim()) throw new Error('데이터셋 ID를 입력해야 합니다.');
  if (!idempotencyKey.trim()) throw new Error('Idempotency-Key가 필요합니다.');

  const body: DatasetVersionRegisterRequest = {
    version: payload.version.trim(),
    contentSha256: payload.contentSha256.trim(),
    byteSize: payload.byteSize,
    recordCount: payload.recordCount,
    uri: payload.uri.trim(),
  };

  const data = await apiClient<unknown>(
    `/v1/projects/${encodeURIComponent(projectId.trim())}/datasets/${encodeURIComponent(datasetId.trim())}/versions`,
    {
      method: 'POST',
      body: JSON.stringify(body),
      idempotencyKey,
      expectedStatus: 201,
    },
  );

  if (!isDatasetVersionRegisterResponse(data)) {
    throw new Error('계약 불일치: 데이터셋 버전 등록 응답 형식이 서버 스키마와 일치하지 않습니다.');
  }
  return data;
}

export async function measureStoredModel(
  projectId: string, modelId: string, version: string, fileUri: string, idempotencyKey: string,
): Promise<string> {
  const data = await apiClient<Record<string, unknown>>(
    `/v1/projects/${encodeURIComponent(projectId.trim())}/models/${encodeURIComponent(modelId.trim())}/versions/${encodeURIComponent(version.trim())}/storage-measurement`,
    { method: 'POST', body: JSON.stringify({ fileUri }), idempotencyKey, expectedStatus: 201 },
  );
  if (!data || typeof data.measurementId !== 'string' || !MEASUREMENT_ID_RE.test(data.measurementId) ||
      data.fileUri !== fileUri || data.evidenceKind !== 'stored-object-v1' ||
      data.evidenceScope !== 'stored-bytes-at-measurement' || data.provesNodeReadiness !== false) {
    throw new Error('저장 파일 측정 응답을 확인하지 못했습니다.');
  }
  return data.measurementId;
}

export async function commitStoredModel(
  projectId: string,
  modelId: string,
  version: string,
  payload: StoredCommitmentRequest,
  idempotencyKey: string,
): Promise<StoredCommitmentResponse> {
  if (!projectId.trim()) throw new Error('프로젝트 ID를 입력해야 합니다.');
  if (!modelId.trim()) throw new Error('모델 ID를 입력해야 합니다.');
  if (!version.trim()) throw new Error('모델 버전을 입력해야 합니다.');
  if (!idempotencyKey.trim()) throw new Error('Idempotency-Key가 필요합니다.');

  const body: StoredCommitmentRequest = {
    licensePolicy: payload.licensePolicy.trim(),
    classification: payload.classification,
  };

  const data = await apiClient<unknown>(
    `/v1/projects/${encodeURIComponent(projectId.trim())}/models/${encodeURIComponent(modelId.trim())}/versions/${encodeURIComponent(version.trim())}/storage-commitment`,
    {
      method: 'POST',
      body: JSON.stringify(body),
      idempotencyKey,
      expectedStatus: 201,
    },
  );

  if (!isStoredCommitmentResponse(data)) {
    throw new Error('계약 불일치: 저장 모델 확정 응답 형식이 서버 스키마와 일치하지 않습니다.');
  }
  return data;
}

export function formatDatasetCommitmentError(
  err: unknown,
  context: 'dataset_create' | 'dataset_version' | 'storage_commitment',
): FormattedDatasetCommitmentError {
  const problem = err instanceof ApiError ? err.problem : null;
  if (problem) {
    const code = problem.code;
    const status = problem.status;
    const rawDetail = typeof problem.detail === 'string' ? problem.detail : '';
    const safeDetail = /<[a-z][\s\S]*>/i.test(rawDetail)
      ? '서버 또는 프록시 오류가 발생했습니다. (HTML 응답 수신)'
      : rawDetail;

    if (status === 401 || status === 403) {
      const requiredPerm = context === 'storage_commitment' ? '승인 권한(canApprove)' : '요청 권한(canRequest)';
      return {
        category: 'permission_denied',
        heading: '권한 없음',
        detail: `${requiredPerm}이 없어 요청이 거절되었습니다.${safeDetail ? ` (${safeDetail})` : ''}`,
        code,
        status,
        retryable: false,
        preserveIdempotencyKey: false,
      };
    }

    if (status === 404) {
      return {
        category: 'not_found',
        heading: '대상 없음',
        detail: safeDetail || '지정한 프로젝트, 데이터셋 또는 모델 버전을 찾을 수 없습니다.',
        code,
        status,
        retryable: false,
        preserveIdempotencyKey: false,
      };
    }

    if (status === 409) {
      const lower = safeDetail.toLowerCase();
      if (context === 'storage_commitment' && (lower.includes('verified stored model file required') ||
          code === 'GRAPH-0002')) {
        return {
          category: 'commitment_unconfirmed',
          heading: '저장 모델 확정을 확인할 수 없습니다',
          detail: '저장 파일 측정 기록이 없거나, 이미 확정된 판본이거나, 현재 파일이 측정값과 다를 수 있습니다. 측정 기록과 기존 확정 내역, 원본 실행의 결과 확정을 확인하세요.',
          code,
          status,
          retryable: false,
          preserveIdempotencyKey: false,
        };
      }

      const isIdempConflict = code === 'IDEM-0001' || code === 'IDEMP-CONFLICT' || code === 'IDEMP-0001' || lower.includes('idempotency');
      const isStorageMismatch = lower.includes('stored metadata') || lower.includes('location');
      const detailText = isIdempConflict
        ? `동일한 Idempotency-Key로 서로 다른 요청 본문이 전송되어 충돌했습니다.${safeDetail ? ` (${safeDetail})` : ''}`
        : isStorageMismatch
          ? `신고한 해시·크기 또는 위치가 저장된 파일 메타데이터와 일치하지 않아 충돌했습니다.${safeDetail ? ` (${safeDetail})` : ''}`
          : `이미 등록된 이름·버전이거나 기존 확정 내용과 충돌했습니다.${safeDetail ? ` (${safeDetail})` : ''}`;

      return {
        category: 'content_conflict',
        heading: '내용 충돌',
        detail: detailText,
        code,
        status,
        retryable: false,
        preserveIdempotencyKey: false,
      };
    }

    if (status === 400 || status === 422) {
      return {
        category: 'validation_error',
        heading: '입력 형식 오류',
        detail: safeDetail || '요청 필드 형식이 서버 규칙과 맞지 않습니다.',
        code,
        status,
        retryable: false,
        preserveIdempotencyKey: false,
      };
    }

    if (status >= 500 || problem.category === 'NET') {
      return {
        category: 'network_or_lost_response',
        heading: '서버 오류 또는 응답 유실',
        detail:
          '서버 응답을 받지 못했거나 일시 오류가 발생했습니다. 중복 생성을 막기 위해 같은 Idempotency-Key를 유지한 채 다시 시도할 수 있습니다.' +
          (safeDetail ? ` (${safeDetail})` : ''),
        code,
        status,
        retryable: true,
        preserveIdempotencyKey: true,
      };
    }

    return {
      category: 'unknown_error',
      heading: '요청 실패',
      detail: safeDetail || problem.title || '요청이 거절되었습니다.',
      code,
      status,
      retryable: problem.retryable === true,
      preserveIdempotencyKey: problem.retryable === true,
    };
  }

  const message = err instanceof Error ? err.message : '네트워크 오류가 발생했습니다.';
  if (message.includes('계약 불일치')) {
    return {
      category: 'contract_mismatch',
      heading: '응답 계약 불일치',
      detail: message,
      retryable: false,
      preserveIdempotencyKey: false,
    };
  }

  return {
    category: 'network_or_lost_response',
    heading: '통신 오류 (응답 미수신)',
    detail: `서버 응답을 확인하지 못했습니다. 같은 Idempotency-Key를 유지해 재시도하세요. (${message})`,
    retryable: true,
    preserveIdempotencyKey: true,
  };
}
