import { ApiError, apiClient, isProblemDetails } from './client';
import type { ProblemDetails } from '@/contracts/types';
import { isValidIsoDateTime } from './modelRegistryObservation';

const SHA256_HEX_REGEX = /^[0-9a-f]{64}$/;
const LOCATION_ID_REGEX = /^dtl_[0-9A-HJKMNP-TV-Z]{26}$/;
const NODE_ID_REGEX = /^nod_[0-9A-HJKMNP-TV-Z]{26}$/;
const MODEL_VERSION_REGEX = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const CLASSIFICATIONS = new Set(['public', 'internal', 'restricted']);
const REPAIR_CLASSIFICATIONS = new Set(['under_replicated', 'at_risk', 'unreplicated']);

export interface ModelExecutionShard {
  index: number;
  offset: number;
  byteLength: number;
  sha256: string;
}

export interface ModelShardLocationObservation {
  shardIndex: number;
  locationId: string;
  locationVersion: number;
  readyNodes: string[];
  materialisable: boolean;
}

export interface ModelExecutionManifestObservation {
  projectId: string;
  modelId: string;
  version: string;
  manifestHash: string;
  observedAt: string;
  shards: ModelExecutionShard[];
  shardLocations: ModelShardLocationObservation[];
  licensePolicy: string;
  classification: 'public' | 'internal' | 'restricted';
  materialisable: boolean;
  executionAuthorized: false;
  requiresExecutionRevalidation: true;
}

export interface ReplicaRepairItem {
  locationId: string;
  ready: number;
  desired: number;
  deficit: number;
  classification: 'under_replicated' | 'at_risk' | 'unreplicated';
  sourceNodes?: string[];
  unusable?: Record<string, number>;
}

export interface ReplicaRepairPlanResponse {
  projectId: string;
  observedAt: string;
  replicaFactor: number;
  locations: number;
  healthy: number;
  underReplicated: number;
  atRisk: number;
  unreplicated: number;
  items: ReplicaRepairItem[];
  truncated: boolean;
  repairPerformed: false;
}

const EXECUTION_MANIFEST_KEYS = new Set([
  'projectId',
  'modelId',
  'version',
  'manifestHash',
  'observedAt',
  'shards',
  'shardLocations',
  'licensePolicy',
  'classification',
  'materialisable',
  'executionAuthorized',
  'requiresExecutionRevalidation',
]);

const MODEL_SHARD_KEYS = new Set(['index', 'offset', 'byteLength', 'sha256']);
const SHARD_LOCATION_KEYS = new Set([
  'shardIndex',
  'locationId',
  'locationVersion',
  'readyNodes',
  'materialisable',
]);

const REPAIR_PLAN_KEYS = new Set([
  'projectId',
  'observedAt',
  'replicaFactor',
  'locations',
  'healthy',
  'underReplicated',
  'atRisk',
  'unreplicated',
  'items',
  'truncated',
  'repairPerformed',
]);

const REPAIR_ITEM_REQUIRED_KEYS = [
  'locationId',
  'ready',
  'desired',
  'deficit',
  'classification',
] as const;

const REPAIR_ITEM_ALL_KEYS = new Set([
  'locationId',
  'ready',
  'desired',
  'deficit',
  'classification',
  'sourceNodes',
  'unusable',
]);

function isNonNegativeInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0;
}

export function isModelExecutionManifestObservation(
  data: unknown,
  expected?: { projectId?: string; modelId?: string; version?: string }
): data is ModelExecutionManifestObservation {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  if (keys.length !== EXECUTION_MANIFEST_KEYS.size) return false;
  if (!keys.every((k) => EXECUTION_MANIFEST_KEYS.has(k))) return false;

  if (
    typeof r.projectId !== 'string' ||
    r.projectId.length === 0 ||
    typeof r.modelId !== 'string' ||
    r.modelId.length === 0 ||
    typeof r.version !== 'string' ||
    !MODEL_VERSION_REGEX.test(r.version) ||
    typeof r.manifestHash !== 'string' ||
    !SHA256_HEX_REGEX.test(r.manifestHash) ||
    !isValidIsoDateTime(r.observedAt) ||
    typeof r.licensePolicy !== 'string' ||
    r.licensePolicy.length < 1 ||
    r.licensePolicy.length > 200 ||
    typeof r.classification !== 'string' ||
    !CLASSIFICATIONS.has(r.classification) ||
    typeof r.materialisable !== 'boolean' ||
    r.executionAuthorized !== false ||
    r.requiresExecutionRevalidation !== true
  ) {
    return false;
  }

  if (expected?.projectId && r.projectId !== expected.projectId) return false;
  if (expected?.modelId && r.modelId !== expected.modelId) return false;
  if (expected?.version && r.version !== expected.version) return false;

  if (!Array.isArray(r.shards) || r.shards.length < 1 || r.shards.length > 1024) {
    return false;
  }

  const shardIndexes = new Set<number>();
  for (const shard of r.shards) {
    if (!shard || typeof shard !== 'object' || Array.isArray(shard)) return false;
    const s = shard as Record<string, unknown>;
    const sKeys = Object.keys(s);
    if (sKeys.length !== MODEL_SHARD_KEYS.size || !sKeys.every((k) => MODEL_SHARD_KEYS.has(k))) {
      return false;
    }
    if (
      !isNonNegativeInt(s.index) ||
      s.index > 1023 ||
      !isNonNegativeInt(s.offset) ||
      !isNonNegativeInt(s.byteLength) ||
      s.byteLength < 1 ||
      typeof s.sha256 !== 'string' ||
      !SHA256_HEX_REGEX.test(s.sha256)
    ) {
      return false;
    }
    shardIndexes.add(s.index);
  }

  if (!Array.isArray(r.shardLocations) || r.shardLocations.length < 1 || r.shardLocations.length > 4096) {
    return false;
  }

  const materialisableShards = new Set<number>();
  const locationShards = new Set<number>();
  for (const loc of r.shardLocations) {
    if (!loc || typeof loc !== 'object' || Array.isArray(loc)) return false;
    const l = loc as Record<string, unknown>;
    const lKeys = Object.keys(l);
    if (lKeys.length !== SHARD_LOCATION_KEYS.size || !lKeys.every((k) => SHARD_LOCATION_KEYS.has(k))) {
      return false;
    }
    if (
      !isNonNegativeInt(l.shardIndex) ||
      l.shardIndex > 1023 ||
      typeof l.locationId !== 'string' ||
      !LOCATION_ID_REGEX.test(l.locationId) ||
      !isNonNegativeInt(l.locationVersion) ||
      l.locationVersion < 1 ||
      typeof l.materialisable !== 'boolean' ||
      !Array.isArray(l.readyNodes) ||
      l.readyNodes.length > 128
    ) {
      return false;
    }
    const seenNodes = new Set<string>();
    for (const node of l.readyNodes) {
      if (typeof node !== 'string' || !NODE_ID_REGEX.test(node) || seenNodes.has(node)) {
        return false;
      }
      seenNodes.add(node);
    }
    // Core schema allOf invariant: materialisable === (readyNodes.length >= 1)
    if (l.materialisable && l.readyNodes.length === 0) return false;
    if (!l.materialisable && l.readyNodes.length > 0) return false;
    locationShards.add(l.shardIndex);
    if (l.materialisable) {
      materialisableShards.add(l.shardIndex);
    }
  }

  if (locationShards.size !== shardIndexes.size) return false;
  for (const idx of shardIndexes) {
    if (!locationShards.has(idx)) return false;
  }

  const expectedMaterialisable = materialisableShards.size === shardIndexes.size;
  if (r.materialisable !== expectedMaterialisable) return false;

  return true;
}

export function isReplicaRepairPlanResponse(
  data: unknown,
  expectedProjectId?: string
): data is ReplicaRepairPlanResponse {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
  const r = data as Record<string, unknown>;
  const keys = Object.keys(r);
  if (keys.length !== REPAIR_PLAN_KEYS.size) return false;
  if (!keys.every((k) => REPAIR_PLAN_KEYS.has(k))) return false;

  if (
    typeof r.projectId !== 'string' ||
    r.projectId.length === 0 ||
    !isValidIsoDateTime(r.observedAt) ||
    !isNonNegativeInt(r.replicaFactor) ||
    r.replicaFactor < 1 ||
    !isNonNegativeInt(r.locations) ||
    !isNonNegativeInt(r.healthy) ||
    !isNonNegativeInt(r.underReplicated) ||
    !isNonNegativeInt(r.atRisk) ||
    !isNonNegativeInt(r.unreplicated) ||
    typeof r.truncated !== 'boolean' ||
    r.repairPerformed !== false ||
    !Array.isArray(r.items) ||
    r.items.length > 200
  ) {
    return false;
  }

  if (expectedProjectId && r.projectId !== expectedProjectId) return false;

  if (
    (r.healthy as number) +
      (r.underReplicated as number) +
      (r.atRisk as number) +
      (r.unreplicated as number) !==
    (r.locations as number)
  ) {
    return false;
  }

  for (const item of r.items) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return false;
    const it = item as Record<string, unknown>;
    const iKeys = Object.keys(it);
    if (!iKeys.every((k) => REPAIR_ITEM_ALL_KEYS.has(k))) return false;
    for (const req of REPAIR_ITEM_REQUIRED_KEYS) {
      if (!(req in it) || it[req] === undefined) return false;
    }
    if (
      typeof it.locationId !== 'string' ||
      it.locationId.length === 0 ||
      !isNonNegativeInt(it.ready) ||
      !isNonNegativeInt(it.desired) ||
      it.desired < 1 ||
      !isNonNegativeInt(it.deficit) ||
      it.deficit !== Math.max(0, (it.desired as number) - (it.ready as number)) ||
      typeof it.classification !== 'string' ||
      !REPAIR_CLASSIFICATIONS.has(it.classification)
    ) {
      return false;
    }
    if (it.sourceNodes !== undefined) {
      if (
        !Array.isArray(it.sourceNodes) ||
        it.sourceNodes.length > 64 ||
        !it.sourceNodes.every((n) => typeof n === 'string' && n.length > 0)
      ) {
        return false;
      }
    }
    let unusableTotal = 0;
    if (it.unusable !== undefined) {
      if (!it.unusable || typeof it.unusable !== 'object' || Array.isArray(it.unusable)) {
        return false;
      }
      for (const count of Object.values(it.unusable as Record<string, unknown>)) {
        if (!isNonNegativeInt(count)) return false;
        unusableTotal += count;
      }
    }
    // Enforce VF-CL-04 replica_repair._classify consistency:
    // ready > 0 (< desired) -> under_replicated; ready == 0 && total > 0 -> at_risk; total == 0 -> unreplicated
    const readyCount = it.ready as number;
    const desiredCount = it.desired as number;
    if (readyCount >= desiredCount) return false;
    const expectedClass =
      readyCount > 0 ? 'under_replicated' : unusableTotal > 0 ? 'at_risk' : 'unreplicated';
    if (it.classification !== expectedClass) return false;
  }

  return true;
}

export async function fetchModelExecutionManifest(
  projectId: string,
  modelId: string,
  version: string,
  signal?: AbortSignal
): Promise<ModelExecutionManifestObservation> {
  if (!projectId.trim() || !modelId.trim() || !version.trim()) {
    throw new Error('프로젝트 ID, 모델 ID, 버전을 확인하세요.');
  }
  const path = [projectId.trim(), modelId.trim(), version.trim()].map(encodeURIComponent);
  const result = await apiClient<ModelExecutionManifestObservation>(
    `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/execution-manifest`,
    { method: 'GET', cache: 'no-store', signal }
  );

  if (
    !isModelExecutionManifestObservation(result, {
      projectId: projectId.trim(),
      modelId: modelId.trim(),
      version: version.trim(),
    })
  ) {
    throw new Error('ModelExecutionManifestObservation 응답 계약 불일치');
  }

  return result;
}

export async function fetchReplicaRepairPlan(
  projectId: string,
  options?: { replicaFactor?: number; limit?: number; signal?: AbortSignal }
): Promise<ReplicaRepairPlanResponse> {
  if (!projectId.trim()) {
    throw new Error('프로젝트 ID를 확인하세요.');
  }
  const params = new URLSearchParams();
  if (options?.replicaFactor !== undefined) {
    if (!Number.isInteger(options.replicaFactor) || options.replicaFactor < 1 || options.replicaFactor > 16) {
      throw new Error('복제 계수(replicaFactor)는 1 이상 16 이하 정수여야 합니다.');
    }
    params.set('replicaFactor', String(options.replicaFactor));
  }
  if (options?.limit !== undefined) {
    if (!Number.isInteger(options.limit) || options.limit < 1 || options.limit > 200) {
      throw new Error('조회 한도(limit)는 1 이상 200 이하 정수여야 합니다.');
    }
    params.set('limit', String(options.limit));
  }
  const qs = params.toString();
  const result = await apiClient<ReplicaRepairPlanResponse>(
    `/v1/projects/${encodeURIComponent(projectId.trim())}/storage/replica-repair-plan${qs ? `?${qs}` : ''}`,
    { method: 'GET', cache: 'no-store', signal: options?.signal }
  );

  if (!isReplicaRepairPlanResponse(result, projectId.trim())) {
    throw new Error('ReplicaRepairPlanResponse 응답 계약 불일치');
  }

  return result;
}

export async function computeBinarySha256Hex(source: File | Blob | Uint8Array): Promise<string> {
  const bytes =
    source instanceof Uint8Array
      ? new Uint8Array(source.buffer, source.byteOffset, source.byteLength)
      : new Uint8Array(await source.arrayBuffer());
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const digest = await globalThis.crypto.subtle.digest('SHA-256', copy.buffer);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');
}

export function extractProblemDetails(err: unknown): ProblemDetails | null {
  if (err instanceof ApiError && err.problem) {
    return err.problem;
  }
  if (isProblemDetails(err)) {
    return err;
  }
  if (err && typeof err === 'object' && 'problem' in err) {
    const candidate = (err as { problem?: unknown }).problem;
    if (isProblemDetails(candidate)) {
      return candidate;
    }
  }
  return null;
}

export function formatModelStudioProblem(err: unknown, fallbackLabel: string): string {
  const problem = extractProblemDetails(err);
  if (problem) {
    const codePart = problem.code ? ` ${problem.code}` : '';
    const detail = problem.detail || problem.title || '요청 실패';
    return `${fallbackLabel} (${problem.status}${codePart}): ${detail}`;
  }
  if (err instanceof Error && err.message) {
    return `${fallbackLabel}: ${err.message}`;
  }
  return `${fallbackLabel}: 알 수 없는 오류가 발생했습니다.`;
}
