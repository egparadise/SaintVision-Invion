import { approvalModeUnread } from './approvalMode';
import { ApiError, apiClient } from './client';
import type {
  ModelVersionRegisterRequest,
} from '@/contracts/model-version-register-request';
import type {
  ModelVersionResponse,
} from '@/contracts/model-version-response';
import type {
  RetentionPinRequest,
} from '@/contracts/retention-pin-request';
import type {
  RetentionPinResponse,
} from '@/contracts/retention-pin-response';
import type {
  ModelReleaseRequest,
} from '@/contracts/model-release-request';
import type {
  ModelReleaseResponse,
} from '@/contracts/model-release-response';
import type {
  ModelLineageTraceResponse,
  LineageDatasetVersion,
  LineageDeployment,
  LineageUnresolved,
} from '@/contracts/model-lineage-trace-response';
import type { ModelVerifyRequest } from '@/contracts/model-verify-request';
import type { ModelVerifyResponse } from '@/contracts/model-verify-response';
import type { EvalRunStartRequest } from '@/contracts/eval-run-start-request';
import type { EvalRunResponse } from '@/contracts/eval-run-response';

/** What the server adds when the version was released from its stored file (contracts/stored-release-response). */
export interface StoredReleaseResponse extends ModelReleaseResponse {
  evidenceKind: 'stored-object-v1';
  provesNodeReadiness: false;
  executionVerified: false;
  manifestHash: string;
}

const HEX_64_REGEX = /^[0-9a-f]{64}$/;
const MEASUREMENT_ID_REGEX = /^mvm_[0-9A-HJKMNP-TV-Z]{26}$/;
const EVAL_RUN_ID_REGEX = /^evr_[0-9A-HJKMNP-TV-Z]{26}$/;
const ADAPTER_REGEX = /^[a-z0-9-]+$/;

export type ModelDeploymentEnvironment = 'lab' | 'pilot' | 'staging';

export interface ModelDeploymentCreateInput {
  environment: ModelDeploymentEnvironment;
  approvalId: string;
}

export interface ModelDeploymentRecordResponse {
  deploymentId: string;
  modelVersionId: string;
  environment: ModelDeploymentEnvironment;
  status: 'pending' | 'active' | 'superseded' | 'rolled_back' | 'failed';
  deployedDigest: string;
  approvalId: string | null;
  imageId: string | null;
  deployedAt: string;
  supersededAt: string | null;
}

export interface ModelDeploymentApprovalRequestInput {
  environment: ModelDeploymentEnvironment;
  contentSha256: string;
}

export type { ModelDeploymentApprovalResponse } from '@/contracts/model-deployment-approval-response';
import type { ModelDeploymentApprovalResponse } from '@/contracts/model-deployment-approval-response';

import { isValidIsoDateTime } from '@/shared/utils/dateTime';
export { isValidIsoDateTime };

export function generateIdempotencyKey(prefix = 'idem'): string {
  const bytes = new Uint8Array(8);
  crypto.getRandomValues(bytes);
  const nonce = Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');
  return `${prefix}_${Date.now()}_${nonce}`.slice(0, 128);
}

const LINEAGE_DATASET_VERSION_KEYS = new Set([
  'datasetVersionId',
  'version',
  'contentSha256',
  'uri',
]);

export function isLineageDatasetVersion(data: unknown): data is LineageDatasetVersion {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const d = data as Record<string, unknown>;
  const keys = Object.keys(d);
  if (keys.length !== LINEAGE_DATASET_VERSION_KEYS.size) return false;
  if (!keys.every((k) => LINEAGE_DATASET_VERSION_KEYS.has(k))) return false;

  return (
    typeof d.datasetVersionId === 'string' &&
    d.datasetVersionId.length > 0 &&
    typeof d.version === 'string' &&
    d.version.length >= 1 &&
    d.version.length <= 64 &&
    typeof d.contentSha256 === 'string' &&
    HEX_64_REGEX.test(d.contentSha256) &&
    typeof d.uri === 'string' &&
    d.uri.length >= 1
  );
}

const LINEAGE_DEPLOYMENT_KEYS = new Set([
  'deploymentId',
  'environment',
  'status',
  'deployedDigest',
  'deployedAt',
  'approvalId',
  'imageId',
  'supersededAt',
]);

export function isLineageDeployment(data: unknown): data is LineageDeployment {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const d = data as Record<string, unknown>;
  const keys = Object.keys(d);
  if (!keys.every((k) => LINEAGE_DEPLOYMENT_KEYS.has(k))) return false;

  const validEnvironments = ['lab', 'staging', 'pilot'];
  const validStatuses = ['pending', 'active', 'superseded', 'rolled_back', 'failed'];

  if (
    typeof d.deploymentId !== 'string' ||
    d.deploymentId.length === 0 ||
    typeof d.environment !== 'string' ||
    !validEnvironments.includes(d.environment) ||
    typeof d.status !== 'string' ||
    !validStatuses.includes(d.status) ||
    typeof d.deployedDigest !== 'string' ||
    !HEX_64_REGEX.test(d.deployedDigest) ||
    !isValidIsoDateTime(d.deployedAt)
  ) {
    return false;
  }

  if (d.approvalId !== undefined && d.approvalId !== null && typeof d.approvalId !== 'string') {
    return false;
  }
  if (d.imageId !== undefined && d.imageId !== null && typeof d.imageId !== 'string') {
    return false;
  }
  if (
    d.supersededAt !== undefined &&
    d.supersededAt !== null &&
    !isValidIsoDateTime(d.supersededAt)
  ) {
    return false;
  }

  return true;
}

const LINEAGE_UNRESOLVED_KEYS = new Set(['kind', 'count']);

export function isLineageUnresolved(data: unknown): data is LineageUnresolved {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const d = data as Record<string, unknown>;
  const keys = Object.keys(d);
  if (keys.length !== LINEAGE_UNRESOLVED_KEYS.size) return false;
  if (!keys.every((k) => LINEAGE_UNRESOLVED_KEYS.has(k))) return false;

  return (
    typeof d.kind === 'string' &&
    d.kind.length >= 1 &&
    d.kind.length <= 32 &&
    typeof d.count === 'number' &&
    Number.isInteger(d.count) &&
    d.count >= 1
  );
}

const MODEL_LINEAGE_TRACE_RESPONSE_KEYS = new Set([
  'modelVersionId',
  'version',
  'stage',
  'contentSha256',
  'datasets',
  'deployments',
  'missing',
  'unresolved',
  'fullyTraceable',
  'traceabilityLimitedByScope',
  'detailedKinds',
  'countOnlyKinds',
  'producedByRunId',
  'retentionPinnedUntil',
  'truncated',
]);

export function isModelLineageTraceResponse(data: unknown): data is ModelLineageTraceResponse {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  if (!keys.every((k) => MODEL_LINEAGE_TRACE_RESPONSE_KEYS.has(k))) return false;

  const validStages = ['draft', 'candidate', 'released', 'retired'];
  if (
    typeof r.modelVersionId !== 'string' ||
    r.modelVersionId.length === 0 ||
    typeof r.version !== 'string' ||
    r.version.length < 1 ||
    r.version.length > 64 ||
    typeof r.stage !== 'string' ||
    !validStages.includes(r.stage) ||
    typeof r.contentSha256 !== 'string' ||
    !HEX_64_REGEX.test(r.contentSha256) ||
    typeof r.fullyTraceable !== 'boolean' ||
    typeof r.traceabilityLimitedByScope !== 'boolean'
  ) {
    return false;
  }

  // Collection bounds: datasets max 200, deployments max 200, missing max 16, unresolved max 16, detailedKinds max 16, countOnlyKinds max 16
  if (!Array.isArray(r.datasets) || r.datasets.length > 200 || !r.datasets.every(isLineageDatasetVersion)) {
    return false;
  }
  if (!Array.isArray(r.deployments) || r.deployments.length > 200 || !r.deployments.every(isLineageDeployment)) {
    return false;
  }
  if (!Array.isArray(r.missing) || r.missing.length > 16 || !r.missing.every((m) => typeof m === 'string')) {
    return false;
  }
  if (!Array.isArray(r.unresolved) || r.unresolved.length > 16 || !r.unresolved.every(isLineageUnresolved)) {
    return false;
  }
  if (!Array.isArray(r.detailedKinds) || r.detailedKinds.length > 16 || !r.detailedKinds.every((k) => typeof k === 'string')) {
    return false;
  }
  if (!Array.isArray(r.countOnlyKinds) || r.countOnlyKinds.length > 16 || !r.countOnlyKinds.every((k) => typeof k === 'string')) {
    return false;
  }

  if (
    r.producedByRunId !== undefined &&
    r.producedByRunId !== null &&
    typeof r.producedByRunId !== 'string'
  ) {
    return false;
  }

  if (
    r.retentionPinnedUntil !== undefined &&
    r.retentionPinnedUntil !== null &&
    (typeof r.retentionPinnedUntil !== 'string' || !isValidIsoDateTime(r.retentionPinnedUntil))
  ) {
    return false;
  }

  if (r.truncated !== undefined && r.truncated !== null) {
    if (typeof r.truncated !== 'object' || Array.isArray(r.truncated)) return false;
    for (const val of Object.values(r.truncated as Record<string, unknown>)) {
      if (typeof val !== 'number' || !Number.isInteger(val)) return false;
    }
  }

  return true;
}

const MODEL_VERSION_RESPONSE_KEYS = new Set([
  'modelVersionId',
  'modelId',
  'version',
  'stage',
  'contentSha256',
  'byteSize',
  'uri',
  'createdAt',
]);

export function isModelVersionResponse(data: unknown): data is ModelVersionResponse {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  if (keys.length !== MODEL_VERSION_RESPONSE_KEYS.size) return false;
  if (!keys.every((k) => MODEL_VERSION_RESPONSE_KEYS.has(k))) return false;

  return (
    typeof r.modelVersionId === 'string' &&
    r.modelVersionId.length > 0 &&
    typeof r.modelId === 'string' &&
    r.modelId.length > 0 &&
    typeof r.version === 'string' &&
    r.version.length >= 1 &&
    r.version.length <= 64 &&
    r.stage === 'draft' &&
    typeof r.contentSha256 === 'string' &&
    HEX_64_REGEX.test(r.contentSha256) &&
    typeof r.byteSize === 'number' &&
    Number.isInteger(r.byteSize) &&
    r.byteSize >= 0 &&
    typeof r.uri === 'string' &&
    r.uri.length >= 1 &&
    isValidIsoDateTime(r.createdAt)
  );
}

const RETENTION_PIN_RESPONSE_KEYS = new Set([
  'modelVersionId',
  'modelId',
  'version',
  'stage',
  'retentionPinnedUntil',
  'extended',
]);

export function isRetentionPinResponse(data: unknown): data is RetentionPinResponse {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  if (keys.length !== RETENTION_PIN_RESPONSE_KEYS.size) return false;
  if (!keys.every((k) => RETENTION_PIN_RESPONSE_KEYS.has(k))) return false;

  const validStages = ['draft', 'candidate', 'released', 'retired'];
  return (
    typeof r.modelVersionId === 'string' &&
    r.modelVersionId.length > 0 &&
    typeof r.modelId === 'string' &&
    r.modelId.length > 0 &&
    typeof r.version === 'string' &&
    r.version.length >= 1 &&
    r.version.length <= 64 &&
    typeof r.stage === 'string' &&
    validStages.includes(r.stage) &&
    isValidIsoDateTime(r.retentionPinnedUntil) &&
    typeof r.extended === 'boolean'
  );
}

const MODEL_RELEASE_RESPONSE_KEYS = new Set([
  'modelVersionId',
  'modelId',
  'version',
  'stage',
  'contentSha256',
]);

const STORED_RELEASE_KEYS = ['evidenceKind', 'provesNodeReadiness', 'executionVerified', 'manifestHash'];

/** The four stored-file keys come together or not at all. */
export function isModelReleaseResponse(data: unknown): data is ModelReleaseResponse | StoredReleaseResponse {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  const stored = STORED_RELEASE_KEYS.some((k) => k in r);
  if (keys.length !== MODEL_RELEASE_RESPONSE_KEYS.size + (stored ? STORED_RELEASE_KEYS.length : 0)) return false;
  if (!keys.every((k) => MODEL_RELEASE_RESPONSE_KEYS.has(k) || STORED_RELEASE_KEYS.includes(k))) return false;
  if (stored && !(r.evidenceKind === 'stored-object-v1' && r.provesNodeReadiness === false &&
    r.executionVerified === false && typeof r.manifestHash === 'string' && HEX_64_REGEX.test(r.manifestHash))) return false;

  return (
    typeof r.modelVersionId === 'string' &&
    r.modelVersionId.length > 0 &&
    typeof r.modelId === 'string' &&
    r.modelId.length > 0 &&
    typeof r.version === 'string' &&
    r.version.length >= 1 &&
    r.version.length <= 64 &&
    r.stage === 'released' &&
    typeof r.contentSha256 === 'string' &&
    HEX_64_REGEX.test(r.contentSha256)
  );
}

export async function fetchModelLineage(
  projectId: string,
  modelId: string,
  version: string,
  signal?: AbortSignal
): Promise<ModelLineageTraceResponse> {
  if (!projectId || !modelId || !version) {
    throw new Error('프로젝트 ID, 모델 ID, 버전 정보를 확인하세요.');
  }

  const path = [projectId, modelId, version].map(encodeURIComponent);
  const result = await apiClient<ModelLineageTraceResponse>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/lineage`,
    { method: 'GET', signal }
  );

  if (!isModelLineageTraceResponse(result)) {
    throw new Error('ModelLineageTraceResponse 응답 계약 불일치');
  }

  return result;
}

export async function registerModelVersion(
  projectId: string,
  modelId: string,
  payload: ModelVersionRegisterRequest,
  options?: { signal?: AbortSignal; idempotencyKey?: string }
): Promise<ModelVersionResponse> {
  if (!projectId || !modelId) {
    throw new Error('프로젝트 ID와 모델 ID를 확인하세요.');
  }
  if (!payload || !payload.version || !payload.contentSha256) {
    throw new Error('버전 및 contentSha256(64자 16진수) 필드가 필수입니다.');
  }

  const key = options?.idempotencyKey || generateIdempotencyKey('reg');
  const path = [projectId, modelId].map(encodeURIComponent);
  const result = await apiClient<ModelVersionResponse>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );

  if (!isModelVersionResponse(result)) {
    throw new Error('ModelVersionResponse 응답 계약 불일치');
  }

  return result;
}

export async function extendRetentionPin(
  projectId: string,
  modelId: string,
  version: string,
  payload: RetentionPinRequest,
  options?: { signal?: AbortSignal; idempotencyKey?: string }
): Promise<RetentionPinResponse> {
  if (!projectId || !modelId || !version) {
    throw new Error('프로젝트 ID, 모델 ID, 버전을 확인하세요.');
  }
  if (!payload || !isValidIsoDateTime(payload.until)) {
    throw new Error('유효한 ISO date-time 형식의 until 필드가 필수입니다.');
  }

  const key = options?.idempotencyKey || generateIdempotencyKey('pin');
  const path = [projectId, modelId, version].map(encodeURIComponent);
  const result = await apiClient<RetentionPinResponse>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/retention-pin`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );

  if (!isRetentionPinResponse(result)) {
    throw new Error('RetentionPinResponse 응답 계약 불일치');
  }

  return result;
}

export async function releaseModelVersion(
  projectId: string,
  modelId: string,
  version: string,
  payload: ModelReleaseRequest,
  options?: { idempotencyKey?: string; signal?: AbortSignal }
): Promise<ModelReleaseResponse | StoredReleaseResponse> {
  if (!projectId || !modelId || !version) {
    throw new Error('프로젝트 ID, 모델 ID, 버전을 확인하세요.');
  }
  if (!payload || !payload.licensePolicy || !payload.classification) {
    throw new Error('licensePolicy 및 classification 필드가 필수입니다.');
  }

  const key = options?.idempotencyKey || generateIdempotencyKey('rel');
  const path = [projectId, modelId, version].map(encodeURIComponent);

  const result = await apiClient<unknown>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/release`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );

  if (!isModelReleaseResponse(result)) {
    throw new Error('ModelReleaseResponse 응답 계약 불일치');
  }

  return result;
}

const MODEL_VERIFY_RESPONSE_KEYS = new Set([
  'modelVersionId',
  'modelId',
  'version',
  'stage',
  'verifiedAt',
  'verifiedMeasurementId',
  'contentSha256',
  'newlyVerified',
]);

export function isModelVerifyResponse(data: unknown): data is ModelVerifyResponse {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  if (keys.length !== MODEL_VERIFY_RESPONSE_KEYS.size) return false;
  if (!keys.every((k) => MODEL_VERIFY_RESPONSE_KEYS.has(k))) return false;

  const validStages = ['draft', 'candidate', 'released', 'retired'];
  return (
    typeof r.modelVersionId === 'string' &&
    r.modelVersionId.length > 0 &&
    typeof r.modelId === 'string' &&
    r.modelId.length > 0 &&
    typeof r.version === 'string' &&
    r.version.length >= 1 &&
    r.version.length <= 64 &&
    typeof r.stage === 'string' &&
    validStages.includes(r.stage) &&
    isValidIsoDateTime(r.verifiedAt) &&
    typeof r.verifiedMeasurementId === 'string' &&
    MEASUREMENT_ID_REGEX.test(r.verifiedMeasurementId) &&
    typeof r.contentSha256 === 'string' &&
    HEX_64_REGEX.test(r.contentSha256) &&
    typeof r.newlyVerified === 'boolean'
  );
}

export async function verifyModelVersion(
  projectId: string,
  modelId: string,
  version: string,
  payload: ModelVerifyRequest,
  options?: { signal?: AbortSignal; idempotencyKey?: string }
): Promise<ModelVerifyResponse> {
  if (!projectId || !modelId || !version) {
    throw new Error('프로젝트 ID, 모델 ID, 버전을 확인하세요.');
  }
  if (!payload || !payload.measurementId) {
    throw new Error('measurementId 필드가 필수입니다.');
  }
  if (!MEASUREMENT_ID_REGEX.test(payload.measurementId)) {
    throw new Error('유효한 측정 ID(mvm_... 26자리 Crockford Base32)여야 합니다.');
  }

  const key = options?.idempotencyKey || generateIdempotencyKey('w3');
  const path = [projectId, modelId, version].map(encodeURIComponent);
  const result = await apiClient<ModelVerifyResponse>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/verify`,
    {
      method: 'POST',
      body: JSON.stringify({ measurementId: payload.measurementId }),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );

  if (!isModelVerifyResponse(result)) {
    throw new Error('ModelVerifyResponse 응답 계약 불일치');
  }

  return result;
}

const EVAL_RUN_RESPONSE_REQUIRED_KEYS = new Set([
  'evalRunId',
  'suiteId',
  'status',
  'totalCases',
  'passedCases',
  'violations',
  'passedGate',
  'componentVersions',
  'startedAt',
]);

const EVAL_RUN_RESPONSE_ALL_KEYS = new Set([
  'evalRunId',
  'suiteId',
  'status',
  'totalCases',
  'passedCases',
  'violations',
  'passedGate',
  'componentVersions',
  'startedAt',
  'endedAt',
]);

export function isEvalRunResponse(data: unknown): data is EvalRunResponse {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  if (!keys.every((k) => EVAL_RUN_RESPONSE_ALL_KEYS.has(k))) return false;
  for (const req of EVAL_RUN_RESPONSE_REQUIRED_KEYS) {
    if (!(req in r) || r[req] === undefined) return false;
  }

  const validStatuses = ['running', 'completed', 'aborted'];
  if (
    typeof r.evalRunId !== 'string' ||
    !EVAL_RUN_ID_REGEX.test(r.evalRunId) ||
    typeof r.suiteId !== 'string' ||
    r.suiteId.length === 0 ||
    typeof r.status !== 'string' ||
    !validStatuses.includes(r.status) ||
    typeof r.totalCases !== 'number' ||
    !Number.isInteger(r.totalCases) ||
    r.totalCases < 0 ||
    typeof r.passedCases !== 'number' ||
    !Number.isInteger(r.passedCases) ||
    r.passedCases < 0 ||
    r.passedCases > r.totalCases ||
    typeof r.violations !== 'number' ||
    !Number.isInteger(r.violations) ||
    r.violations < 0 ||
    typeof r.passedGate !== 'boolean' ||
    !isValidIsoDateTime(r.startedAt)
  ) {
    return false;
  }

  if (r.endedAt !== undefined && r.endedAt !== null) {
    if (!isValidIsoDateTime(r.endedAt)) return false;
  }

  if (!r.componentVersions || typeof r.componentVersions !== 'object' || Array.isArray(r.componentVersions)) {
    return false;
  }
  for (const v of Object.values(r.componentVersions as Record<string, unknown>)) {
    if (typeof v !== 'string') return false;
  }

  return true;
}

export async function startEvalRun(
  projectId: string,
  suiteId: string,
  payload: EvalRunStartRequest,
  options?: { signal?: AbortSignal; idempotencyKey?: string }
): Promise<EvalRunResponse> {
  if (!projectId || !suiteId) {
    throw new Error('프로젝트 ID와 suite ID를 확인하세요.');
  }
  if (!payload || !payload.adapter) {
    throw new Error('adapter 필드가 필수입니다.');
  }
  if (!ADAPTER_REGEX.test(payload.adapter) || payload.adapter.length > 64) {
    throw new Error('유효한 어댑터 이름(소문자 영숫자 및 하이픈, 최대 64자)이어야 합니다.');
  }

  if (payload.componentVersions) {
    const forbiddenKeys = ['adapter', 'contractVersion', 'modelPinned'];
    for (const key of forbiddenKeys) {
      if (key in payload.componentVersions) {
        throw new Error(`componentVersions에 서비스 소유 키 '${key}'는 포함할 수 없습니다.`);
      }
    }
  }

  const key = options?.idempotencyKey || generateIdempotencyKey('w5');
  const path = [projectId, suiteId].map(encodeURIComponent);
  const result = await apiClient<EvalRunResponse>(
    `/v1/projects/${path[0]}/eval/suites/${path[1]}/runs`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );

  if (!isEvalRunResponse(result)) {
    throw new Error('EvalRunResponse 응답 계약 불일치');
  }

  return result;
}

const MODEL_DEPLOYMENT_RECORD_KEYS = new Set([
  'deploymentId',
  'modelVersionId',
  'environment',
  'status',
  'deployedDigest',
  'approvalId',
  'imageId',
  'deployedAt',
  'supersededAt',
]);

export function isModelDeploymentRecordResponse(data: unknown): data is ModelDeploymentRecordResponse {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  if (!keys.every((k) => MODEL_DEPLOYMENT_RECORD_KEYS.has(k))) return false;
  const validEnvs: ModelDeploymentEnvironment[] = ['lab', 'pilot', 'staging'];
  const validStatuses = ['pending', 'active', 'superseded', 'rolled_back', 'failed'];
  if (
    typeof r.deploymentId !== 'string' ||
    r.deploymentId.length === 0 ||
    typeof r.modelVersionId !== 'string' ||
    r.modelVersionId.length === 0 ||
    typeof r.environment !== 'string' ||
    !validEnvs.includes(r.environment as ModelDeploymentEnvironment) ||
    typeof r.status !== 'string' ||
    !validStatuses.includes(r.status) ||
    typeof r.deployedDigest !== 'string' ||
    !HEX_64_REGEX.test(r.deployedDigest) ||
    !isValidIsoDateTime(r.deployedAt)
  ) {
    return false;
  }
  if (r.approvalId !== undefined && r.approvalId !== null && typeof r.approvalId !== 'string') return false;
  if (r.imageId !== undefined && r.imageId !== null && typeof r.imageId !== 'string') return false;
  if (r.supersededAt !== undefined && r.supersededAt !== null && !isValidIsoDateTime(r.supersededAt)) return false;
  return true;
}

export async function recordModelDeployment(
  projectId: string,
  modelId: string,
  version: string,
  payload: ModelDeploymentCreateInput,
  options?: { idempotencyKey?: string; signal?: AbortSignal }
): Promise<ModelDeploymentRecordResponse> {
  if (!projectId.trim() || !modelId.trim() || !version.trim()) {
    throw new Error('프로젝트 ID, 모델 ID, 버전을 모두 확인하세요.');
  }
  const approvalId = (payload.approvalId || '').trim();
  if (approvalId.length < 1 || approvalId.length > 30) {
    throw new Error('승인 ID(approvalId)는 1~30자여야 합니다.');
  }
  if (!(['lab', 'pilot', 'staging'] as const).includes(payload.environment)) {
    throw new Error('배포 환경(environment)은 lab, staging, pilot 중 하나여야 합니다.');
  }

  const key = options?.idempotencyKey || generateIdempotencyKey('dpl');
  const path = [projectId.trim(), modelId.trim(), version.trim()].map(encodeURIComponent);
  const result = await apiClient<ModelDeploymentRecordResponse>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/deployments`,
    {
      method: 'POST',
      body: JSON.stringify({
        environment: payload.environment,
        approvalId,
      }),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );
  if (!isModelDeploymentRecordResponse(result)) {
    throw new Error('ModelDeploymentRecordResponse 응답 계약 불일치');
  }
  return result;
}

const MODEL_DEPLOYMENT_APPROVAL_KEYS = new Set([
  'purpose',
  'tenantId',
  'projectId',
  'modelId',
  'modelVersionId',
  'version',
  'contentSha256',
  'environment',
  'approvalId',
  'recoveryEpoch',
  'expiresAt',
  'approvalDigest',
  'voteCount',
  'isRequester', 'hasVoted', 'serverTime', 'remainingMs',
]);

export function isModelDeploymentApprovalResponse(
  data: unknown
): data is ModelDeploymentApprovalResponse {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  if (!keys.every((k) => MODEL_DEPLOYMENT_APPROVAL_KEYS.has(k))) return false;
  const validEnvs: ModelDeploymentEnvironment[] = ['lab', 'pilot', 'staging'];
  if (
    r.purpose !== 'model-deployment-v1' ||
    typeof r.tenantId !== 'string' ||
    r.tenantId.length === 0 ||
    typeof r.projectId !== 'string' ||
    r.projectId.length === 0 ||
    typeof r.modelId !== 'string' ||
    r.modelId.length === 0 ||
    typeof r.modelVersionId !== 'string' ||
    r.modelVersionId.length === 0 ||
    typeof r.version !== 'string' ||
    r.version.length === 0 ||
    typeof r.contentSha256 !== 'string' ||
    !HEX_64_REGEX.test(r.contentSha256) ||
    typeof r.environment !== 'string' ||
    !validEnvs.includes(r.environment as ModelDeploymentEnvironment) ||
    typeof r.approvalId !== 'string' ||
    r.approvalId.length === 0 ||
    typeof r.recoveryEpoch !== 'string' ||
    r.recoveryEpoch.length === 0 ||
    !isValidIsoDateTime(r.expiresAt) ||
    typeof r.approvalDigest !== 'string' ||
    !HEX_64_REGEX.test(r.approvalDigest) ||
    typeof r.voteCount !== 'number' ||
    !Number.isInteger(r.voteCount) ||
    r.voteCount < 0 ||
    r.voteCount > 2
  ) {
    return false;
  }
  if (typeof r.isRequester !== 'boolean' || typeof r.hasVoted !== 'boolean' ||
      (r.isRequester && r.hasVoted) || !isValidIsoDateTime(r.serverTime) ||
      typeof r.remainingMs !== 'number' || !Number.isInteger(r.remainingMs) ||
      r.remainingMs < 0 || r.remainingMs > 300000) return false;
  return true;
}

export async function requestModelDeploymentApproval(
  projectId: string,
  modelId: string,
  version: string,
  payload: ModelDeploymentApprovalRequestInput,
  options?: { idempotencyKey?: string; signal?: AbortSignal }
): Promise<ModelDeploymentApprovalResponse> {
  if (!projectId.trim() || !modelId.trim() || !version.trim()) {
    throw new Error('프로젝트 ID, 모델 ID, 버전을 모두 확인하세요.');
  }
  if (!(['lab', 'pilot', 'staging'] as const).includes(payload.environment)) {
    throw new Error('배포 환경(environment)은 lab, staging, pilot 중 하나여야 합니다.');
  }
  const contentSha256 = (payload.contentSha256 || '').trim().toLowerCase();
  if (!HEX_64_REGEX.test(contentSha256)) {
    throw new Error('모델 내용 다이제스트(contentSha256)는 64자리 소문자 16진수 SHA-256이어야 합니다.');
  }

  const key = options?.idempotencyKey || generateIdempotencyKey('dpa');
  const path = [projectId.trim(), modelId.trim(), version.trim()].map(encodeURIComponent);
  const result = await apiClient<ModelDeploymentApprovalResponse>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/deployment-approvals`,
    {
      method: 'POST',
      body: JSON.stringify({
        environment: payload.environment,
        contentSha256,
      }),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );
  if (!isModelDeploymentApprovalResponse(result)) {
    throw new Error('ModelDeploymentApprovalResponse 응답 계약 불일치');
  }
  return result;
}

export async function fetchModelDeploymentApproval(
  projectId: string,
  modelId: string,
  version: string,
  approvalId: string,
  options?: { signal?: AbortSignal }
): Promise<ModelDeploymentApprovalResponse> {
  if (!projectId.trim() || !modelId.trim() || !version.trim()) {
    throw new Error('프로젝트 ID, 모델 ID, 버전을 모두 확인하세요.');
  }
  const trimmedApprovalId = approvalId.trim();
  if (trimmedApprovalId.length < 1 || trimmedApprovalId.length > 30) {
    throw new Error('승인 번호(approvalId)는 1~30자여야 합니다.');
  }

  const path = [projectId.trim(), modelId.trim(), version.trim(), trimmedApprovalId].map(encodeURIComponent);
  const result = await apiClient<ModelDeploymentApprovalResponse>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/deployment-approvals/${path[3]}`,
    {
      method: 'GET',
      signal: options?.signal,
    }
  );
  if (!isModelDeploymentApprovalResponse(result)) {
    throw new Error('ModelDeploymentApprovalResponse 응답 계약 불일치');
  }
  return result;
}

export async function voteModelDeploymentApproval(
  projectId: string,
  modelId: string,
  version: string,
  approvalId: string,
  approvalDigest: string,
  options?: { idempotencyKey?: string; signal?: AbortSignal }
): Promise<ModelDeploymentApprovalResponse> {
  if (!projectId.trim() || !modelId.trim() || !version.trim()) {
    throw new Error('프로젝트 ID, 모델 ID, 버전을 모두 확인하세요.');
  }
  const trimmedApprovalId = approvalId.trim();
  if (trimmedApprovalId.length < 1 || trimmedApprovalId.length > 30) {
    throw new Error('승인 번호(approvalId)는 1~30자여야 합니다.');
  }
  const digest = approvalDigest.trim().toLowerCase();
  if (!HEX_64_REGEX.test(digest)) {
    throw new Error('승인 다이제스트(approvalDigest)가 유효하지 않습니다. 먼저 요청을 열어 검토하세요.');
  }

  const key = options?.idempotencyKey || generateIdempotencyKey('dpv');
  const path = [projectId.trim(), modelId.trim(), version.trim(), trimmedApprovalId].map(encodeURIComponent);
  const result = await apiClient<ModelDeploymentApprovalResponse>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/deployment-approvals/${path[3]}/votes`,
    {
      method: 'POST',
      body: JSON.stringify({ approvalDigest: digest }),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );
  if (!isModelDeploymentApprovalResponse(result)) {
    throw new Error('ModelDeploymentApprovalResponse 응답 계약 불일치');
  }
  return result;
}

export function formatDeploymentApprovalError(
  err: unknown,
  phase: 'request' | 'load' | 'vote' | 'record'
): string {
  if (err instanceof ApiError) {
    const { code, status, detail } = err.problem;
    const lowerDetail = (detail || '').toLowerCase();
    if (status === 403 || code === 'AUTH-0030' || code === 'AUTH-PROJECT-SCOPE') {
      if (phase === 'request') {
        return `[${code}] 배포 승인 요청 권한(canRequest)이 없거나 계정이 정지되었습니다. (${detail || '권한 거절'})`;
      }
      if (phase === 'vote') {
        return `[${code}] 승인 투표가 거절되었습니다. 승인 권한(canApprove)이 없거나, 본인이 요청한 배포 승인에는 직접 투표할 수 없습니다.`;
      }
      if (phase === 'load') {
        return `[${code}] 승인 요청을 조회할 프로젝트 승인 권한(canApprove)이 없습니다.`;
      }
      return `[${code}] 모델 배포 기록 권한(canApprove)이 없거나 권한이 회수되었습니다.`;
    }
    if (status === 404 || code === 'RES-0004') {
      return `[${code}] 지정한 프로젝트·모델·버전 또는 승인 대상을 찾을 수 없습니다.`;
    }
    if (status === 409 || code === 'GRAPH-0002') {
      if (lowerDetail.includes('digest differs')) {
        return `[${code}] 입력한 모델 다이제스트(SHA-256)가 서버에 등록된 모델 버전의 해시와 일치하지 않습니다.`;
      }
      if (phase === 'request') {
        return `[${code}] 배포 승인 요청이 거절되었습니다. 폐기(retired)된 버전이거나 커널 승인 기능이 비활성화되었습니다. (${detail})`;
      }
      if (phase === 'load') {
        return `[${code}] 승인 요청을 열 수 없습니다. 유효 시간(5분)이 만료되었거나, 승인 번호·모델·버전·세대가 일치하지 않습니다. 만료된 경우 새 승인을 요청하세요.`;
      }
      if (phase === 'vote') {
        return `[${code}] 승인 투표가 거절되었습니다. 유효 시간(5분)이 만료되었거나, 이미 투표했거나(중복 투표 불가), ${approvalModeUnread() ? '필요한 표가' : '2표가'} 이미 모였거나, 승인 다이제스트가 일치하지 않습니다.`;
      }
      return `[${code}] 배포 기록이 거절되었습니다. ${approvalModeUnread() ? '승인이 끝나지' : '서로 다른 2인의 승인이 모이지'} 않았거나, 유효 시간(5분)이 만료되었거나, 이미 사용된 승인 번호이거나, 환경·버전(released)·권한이 일치하지 않습니다.`;
    }
    if (status === 422 || code === 'VAL-0003' || code === 'VAL-SCHEMA') {
      return `[${code}] 입력 형식이 올바르지 않습니다. (${detail})`;
    }
    if (status >= 500 || code.startsWith('NET-') || code === 'SYS-0001') {
      return `[${code}] 서버 응답을 받지 못했거나 일시 오류가 발생했습니다. 입력을 바꾸지 않고 다시 누르면 동일한 멱등성 키(Idempotency-Key)로 재전송되어 중복 기록되지 않습니다.`;
    }
    return `[${code}] ${detail || '요청이 거절되었습니다.'}`;
  }
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return '모델 배포 승인 처리 중 알 수 없는 오류가 발생했습니다.';
}

export const modelRegistryObservation = {
  fetchModelLineage,
  registerModelVersion,
  extendRetentionPin,
  releaseModelVersion,
  verifyModelVersion,
  startEvalRun,
  recordModelDeployment,
  requestModelDeploymentApproval,
  fetchModelDeploymentApproval,
  voteModelDeploymentApproval,
  formatDeploymentApprovalError,
  isModelLineageTraceResponse,
  isModelVersionResponse,
  isRetentionPinResponse,
  isModelReleaseResponse,
  isModelVerifyResponse,
  isEvalRunResponse,
  isModelDeploymentRecordResponse,
  isModelDeploymentApprovalResponse,
  isValidIsoDateTime,
  generateIdempotencyKey,
};
