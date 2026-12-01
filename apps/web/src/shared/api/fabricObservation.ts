import { ApiError, apiClient } from './client';
import type { ModelCommitObservation } from '../../../../../packages/contracts-ts/src';
import type { DataLocationPageResponse, DataLocationResponse } from '@/contracts/data-location-page-response';
import type { ContributionPageResponse, ContributionResponse } from '@/contracts/contribution-page-response';

export type Location = DataLocationResponse;
export type StorageContribution = ContributionResponse;
export type ProjectLocationKind = 'model' | 'dataset' | 'workspace' | 'artifact';

export interface ProjectDataLocation extends DataLocationResponse {
  projectId: string;
  kind: ProjectLocationKind;
}

export interface ProjectDataLocationPage {
  items: ProjectDataLocation[];
  nextCursor: string | null;
}

export interface ProjectDataLocationInput {
  contributionId: string;
  kind: ProjectLocationKind;
  relativePath: string;
  byteSize: number;
  name?: string;
  version?: string;
  runId?: string;
  artifactId?: string;
  workspaceId?: string;
}

export type ProjectDataLocationRequestBody =
  | {
      contributionId: string;
      kind: 'model' | 'dataset';
      relativePath: string;
      byteSize: number;
      name: string;
      version: string;
    }
  | {
      contributionId: string;
      kind: 'workspace';
      relativePath: string;
      byteSize: number;
      workspaceId: string;
    }
  | {
      contributionId: string;
      kind: 'artifact';
      relativePath: string;
      byteSize: number;
      runId: string;
      artifactId: string;
    };

export const replicaStates = ['ready', 'transferring', 'stale', 'corrupt', 'evicted'] as const;

export interface ReplicaObservation {
  locationId: string;
  locationVersion?: number;
  observedAt: string;
  recordedStates: Record<(typeof replicaStates)[number], number>;
  totalRecords: number;
  currentAvailability: 'unknown';
  requiresExecutionRevalidation: true;
}

const VALID_LOCATION_KINDS = new Set<string>(['model', 'dataset', 'workspace', 'artifact']);

function assertValidReplicaObservation(
  locationId: string,
  observation: ReplicaObservation | undefined
): ReplicaObservation {
  if (
    !observation ||
    observation.locationId !== locationId ||
    observation.currentAvailability !== 'unknown' ||
    observation.requiresExecutionRevalidation !== true ||
    !replicaStates.every(
      (state) =>
        Number.isSafeInteger(observation.recordedStates?.[state]) &&
        observation.recordedStates[state] >= 0
    ) ||
    replicaStates.reduce((sum, state) => sum + observation.recordedStates[state], 0) !==
      observation.totalRecords
  ) {
    throw new Error('Replica observation mismatch');
  }
  return observation;
}

function assertValidProjectLocation(
  expectedProjectId: string,
  location: ProjectDataLocation | undefined
): ProjectDataLocation {
  if (
    !location ||
    location.projectId !== expectedProjectId ||
    typeof location.locationId !== 'string' ||
    !location.locationId.trim() ||
    typeof location.contributionId !== 'string' ||
    !location.contributionId.trim() ||
    typeof location.uri !== 'string' ||
    !location.uri.startsWith('inv://') ||
    !VALID_LOCATION_KINDS.has(location.kind) ||
    typeof location.relativePath !== 'string' ||
    !location.relativePath.trim() ||
    !Number.isSafeInteger(location.byteSize) ||
    location.byteSize < 0 ||
    typeof location.ready !== 'boolean'
  ) {
    throw new Error('Project data location response contract mismatch');
  }
  return location;
}

/**
 * Build a strict ProjectDataLocationRequest body matching contracts/project-data-location-request.schema.json.
 * Deliberately excludes projectId (bound via URL path only) and enforces per-kind oneOf fields.
 */
export function buildProjectDataLocationPayload(
  input: ProjectDataLocationInput
): ProjectDataLocationRequestBody {
  const contributionId = input.contributionId.trim();
  const relativePath = input.relativePath.trim();
  if (!contributionId) {
    throw new Error('기여 저장소(contributionId)를 선택하세요.');
  }
  if (!relativePath) {
    throw new Error('상대 경로(relativePath)를 입력하세요.');
  }
  if (!Number.isSafeInteger(input.byteSize) || input.byteSize < 0) {
    throw new Error('파일 크기(byteSize)는 0 이상의 정수여야 합니다.');
  }

  if (input.kind === 'model' || input.kind === 'dataset') {
    const name = (input.name ?? '').trim();
    const version = (input.version ?? '').trim();
    if (!name || name.includes('@') || name.includes('/')) {
      throw new Error('이름(name)을 입력하세요 ("@"와 "/"는 허용되지 않습니다).');
    }
    if (!version || version.includes('/')) {
      throw new Error('버전(version)을 입력하세요 ("/"는 허용되지 않습니다).');
    }
    return {
      contributionId,
      kind: input.kind,
      relativePath,
      byteSize: input.byteSize,
      name,
      version,
    };
  }

  if (input.kind === 'workspace') {
    const workspaceId = (input.workspaceId ?? '').trim();
    if (!workspaceId) {
      throw new Error('워크스페이스 ID(workspaceId)를 입력하세요.');
    }
    return {
      contributionId,
      kind: 'workspace',
      relativePath,
      byteSize: input.byteSize,
      workspaceId,
    };
  }

  const runId = (input.runId ?? '').trim();
  const artifactId = (input.artifactId ?? '').trim();
  if (!runId || !artifactId) {
    throw new Error('실행 ID(runId)와 아티팩트 ID(artifactId)를 모두 입력하세요.');
  }
  return {
    contributionId,
    kind: 'artifact',
    relativePath,
    byteSize: input.byteSize,
    runId,
    artifactId,
  };
}

/**
 * Extract canonical version from VF-CL-01 inv:// URIs produced by pathsafe.build_uri:
 *   inv://datasets/<name>@<version>[/<relativePath>]
 *   inv://models/<name>@<version>[/<relativePath>]
 * Returns null for non-versioned namespaces (workspaces, artifacts) or malformed URIs.
 */
export function extractInvUriVersion(uri: string): string | null {
  if (typeof uri !== 'string' || !uri.startsWith('inv://')) return null;
  const body = uri.slice('inv://'.length);
  const firstSlash = body.indexOf('/');
  if (firstSlash <= 0) return null;
  const namespace = body.slice(0, firstSlash);
  const rest = body.slice(firstSlash + 1);
  if (!rest || (namespace !== 'datasets' && namespace !== 'models')) return null;

  const secondSlash = rest.indexOf('/');
  const head = secondSlash === -1 ? rest : rest.slice(0, secondSlash);
  if (secondSlash !== -1) {
    const relative = rest.slice(secondSlash + 1);
    if (!relative) return null;
  }

  const atIndex = head.indexOf('@');
  if (atIndex <= 0) return null;
  const name = head.slice(0, atIndex);
  const version = head.slice(atIndex + 1);
  if (!name || !version || name.includes('@') || version.includes('/')) return null;
  return version;
}

export function formatStorageProblemMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.problem) {
    const { status, code, detail, title } = err.problem;
    const msg = detail || title || fallback;
    return `[${status} ${code}] ${msg}`;
  }
  if (err instanceof Error && err.message.trim()) {
    return err.message;
  }
  return fallback;
}

const get = <T>(path: string, signal?: AbortSignal) =>
  apiClient<T>(path, { method: 'GET', cache: 'no-store', signal });

export const fabricObservation = {
  locations(cursor?: string, signal?: AbortSignal) {
    const query = new URLSearchParams({ limit: '50' });
    if (cursor) query.set('cursor', cursor);
    const qs = query.toString();
    return get<DataLocationPageResponse>(`/v1/storage/locations${qs ? '?' + qs : ''}`, signal);
  },
  async resolve(uri: string, signal?: AbortSignal) {
    const qs = new URLSearchParams({ uri }).toString();
    const result = await get<{ location: Location }>(`/v1/storage/resolve${qs ? '?' + qs : ''}`, signal);
    if (result.location?.uri !== uri) throw new Error('URI response mismatch');
    return result.location;
  },
  async replicas(location: Location, signal?: AbortSignal) {
    const qs = new URLSearchParams({ uri: location.uri }).toString();
    const { observation } = await get<{ observation: ReplicaObservation }>(
      `/v1/storage/replica-status${qs ? '?' + qs : ''}`,
      signal
    );
    return assertValidReplicaObservation(location.locationId, observation);
  },
  contributions(cursor?: string, signal?: AbortSignal) {
    const query = new URLSearchParams({ limit: '50' });
    if (cursor) query.set('cursor', cursor);
    const qs = query.toString();
    return get<ContributionPageResponse>(`/v1/storage/contributions${qs ? '?' + qs : ''}`, signal);
  },
  async projectLocations(
    projectId: string,
    opts?: { kind?: ProjectLocationKind; cursor?: string },
    signal?: AbortSignal
  ): Promise<ProjectDataLocationPage> {
    const query = new URLSearchParams({ limit: '50' });
    if (opts?.kind) query.set('kind', opts.kind);
    if (opts?.cursor) query.set('cursor', opts.cursor);
    const qs = query.toString();
    const page = await get<ProjectDataLocationPage>(
      `/v1/projects/${encodeURIComponent(projectId)}/storage/locations${qs ? '?' + qs : ''}`,
      signal
    );
    if (!page || !Array.isArray(page.items)) {
      throw new Error('Project data location page contract mismatch');
    }
    return {
      items: page.items.map((item) => assertValidProjectLocation(projectId, item)),
      nextCursor: page.nextCursor ?? null,
    };
  },
  async catalogueProjectLocation(
    projectId: string,
    input: ProjectDataLocationInput,
    idempotencyKey: string,
    signal?: AbortSignal
  ): Promise<ProjectDataLocation> {
    const key = idempotencyKey.trim();
    if (!key) {
      throw new Error('Idempotency-Key가 누락되었습니다.');
    }
    const payload = buildProjectDataLocationPayload(input);
    const created = await apiClient<ProjectDataLocation>(
      `/v1/projects/${encodeURIComponent(projectId)}/storage/locations`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
        idempotencyKey: key,
        signal,
      }
    );
    const valid = assertValidProjectLocation(projectId, created);
    if (valid.contributionId !== payload.contributionId || valid.kind !== payload.kind) {
      throw new Error('Catalogued location mismatch');
    }
    return valid;
  },
  async resolveProjectLocation(
    projectId: string,
    uri: string,
    signal?: AbortSignal
  ): Promise<ProjectDataLocation> {
    const qs = new URLSearchParams({ uri }).toString();
    const result = await get<{ location: ProjectDataLocation }>(
      `/v1/projects/${encodeURIComponent(projectId)}/storage/locations/resolve${qs ? '?' + qs : ''}`,
      signal
    );
    const valid = assertValidProjectLocation(projectId, result?.location);
    if (valid.uri !== uri) {
      throw new Error('URI response mismatch');
    }
    return valid;
  },
  async projectReplicas(
    projectId: string,
    location: ProjectDataLocation,
    signal?: AbortSignal
  ): Promise<ReplicaObservation> {
    const qs = new URLSearchParams({ uri: location.uri }).toString();
    const raw = await get<ReplicaObservation | { observation: ReplicaObservation }>(
      `/v1/projects/${encodeURIComponent(projectId)}/storage/locations/replica-status${qs ? '?' + qs : ''}`,
      signal
    );
    const observation =
      raw && typeof raw === 'object' && 'observation' in raw
        ? raw.observation
        : (raw as ReplicaObservation);
    return assertValidReplicaObservation(location.locationId, observation);
  },
  async model(projectId: string, modelId: string, version: string, signal?: AbortSignal) {
    const path = [projectId, modelId, version].map(encodeURIComponent);
    const result = await get<ModelCommitObservation>(
      `/v1/projects/${path[0]}/models/${path[1]}/versions/${path[2]}/commitment`,
      signal
    );
    if (
      result.projectId !== projectId ||
      result.modelId !== modelId ||
      result.version !== version ||
      result.committed !== true ||
      result.currentAvailability !== 'unknown' ||
      result.requiresExecutionRevalidation !== true
    )
      throw new Error('Model observation mismatch');
    return result;
  },
};
