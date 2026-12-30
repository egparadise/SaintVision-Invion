/**
 * Files whose bytes are stored by the server (migration 0084).
 *
 * This is separate from the storage *locations* in `fabricObservation`: a location only records
 * where a file already sits on a contributed folder, while these calls move the bytes.
 */
import {
  ApiError,
  apiClient,
  generateSpanId,
  generateTraceId,
  getAuthToken,
  isProblemDetails,
  isRouteNotFoundError,
} from './client';
import { calculateSha256 } from '@/shared/utils/crypto';
import { Sha256Stream } from '@/shared/utils/sha256Stream';

export interface UploadLimits {
  maxFileBytes: number;
  partBytes: number;
  maxParts: number;
  availableBytes: number;
  availableUploads: number;
}

export type UploadState = 'uploading' | 'verifying' | 'ready' | 'cancelled' | 'expired' | 'failed';

export interface UploadPart {
  index: number;
  sizeBytes: number;
  sha256: string;
}

export interface UserFile {
  objectId: string;
  versionId: string;
  name: string;
  sizeBytes: number;
  sha256: string;
  uri: string;
}

export interface UploadStatus {
  uploadId: string;
  name: string;
  sizeBytes: number;
  state: UploadState;
  expiresAt: string;
  verifiedBytes: number;
  parts: UploadPart[];
  file: UserFile | null;
}

const STATES: readonly UploadState[] = ['uploading', 'verifying', 'ready', 'cancelled', 'expired', 'failed'];
const UUID = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
const SHA256 = /^[0-9a-f]{64}$/;
const isCount = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;

function contract<T>(ok: boolean, value: unknown, what: string): T {
  if (!ok) throw new Error(`서버의 ${what} 응답이 약속한 형식과 다릅니다.`);
  return value as T;
}

function isUserFile(v: any): v is UserFile {
  return Boolean(v) && UUID.test(v.objectId) && UUID.test(v.versionId) && typeof v.name === 'string' &&
    isCount(v.sizeBytes) && v.sizeBytes > 0 && SHA256.test(v.sha256) &&
    v.uri === `inv://files/${v.objectId}/${v.versionId}`;
}

const isPart = (p: any): p is UploadPart =>
  Boolean(p) && isCount(p.index) && isCount(p.sizeBytes) && SHA256.test(p.sha256);

const root = (projectId: string) => `/v1/projects/${encodeURIComponent(projectId)}/storage`;
const uploadPath = (projectId: string, uploadId: string) => `${root(projectId)}/uploads/${encodeURIComponent(uploadId)}`;

export const isUserFileUri = (uri: string) => uri.startsWith('inv://files/');

export async function fetchUploadLimits(projectId: string, signal?: AbortSignal): Promise<UploadLimits> {
  const v = await apiClient<UploadLimits>(`${root(projectId)}/uploads/limits`, { cache: 'no-store', signal });
  const ok = Boolean(v) && [v.maxFileBytes, v.partBytes, v.maxParts, v.availableBytes, v.availableUploads].every(isCount) &&
    v.partBytes > 0;
  return contract(ok, v, '올리기 한도');
}

async function beginUpload(
  projectId: string, name: string, sizeBytes: number, key: string, signal?: AbortSignal,
): Promise<{ uploadId: string; state: UploadState; partBytes: number }> {
  const v = await apiClient<{ uploadId: string; state: UploadState; partBytes: number }>(`${root(projectId)}/uploads`, {
    method: 'POST', body: JSON.stringify({ name, sizeBytes }), idempotencyKey: key, expectedStatus: 201, signal,
  });
  return contract(Boolean(v) && UUID.test(v.uploadId) && STATES.includes(v.state) && isCount(v.partBytes) && v.partBytes > 0,
    v, '올리기 시작');
}

export async function fetchUpload(projectId: string, uploadId: string, signal?: AbortSignal): Promise<UploadStatus> {
  const v = await apiClient<UploadStatus>(uploadPath(projectId, uploadId), { cache: 'no-store', signal });
  const ok = Boolean(v) && v.uploadId === uploadId && typeof v.name === 'string' && isCount(v.sizeBytes) &&
    STATES.includes(v.state) && isCount(v.verifiedBytes) && Array.isArray(v.parts) && v.parts.every(isPart) &&
    (v.state === 'ready' ? isUserFile(v.file) && v.file.sizeBytes === v.sizeBytes : v.file === null);
  return contract(ok, v, '올리기 상태');
}

async function putPart(
  projectId: string, uploadId: string, index: number, body: Uint8Array, signal?: AbortSignal,
): Promise<UploadPart> {
  const v = await apiClient<UploadPart>(`${uploadPath(projectId, uploadId)}/parts/${index}`, {
    method: 'PUT', body: body as unknown as BodyInit, headers: { 'Content-Type': 'application/octet-stream' },
    expectedStatus: 200, signal,
  });
  return contract(isPart(v) && v.index === index, v, '조각 저장');
}

const completeUpload = (projectId: string, uploadId: string, signal?: AbortSignal) =>
  apiClient<{ state: UploadState }>(`${uploadPath(projectId, uploadId)}/complete`, {
    method: 'POST', body: '{}', expectedStatus: [200, 202], signal,
  });

/** Cancels, or reports the state that won when completion happened first. */
export async function cancelUpload(projectId: string, uploadId: string): Promise<UploadStatus> {
  try {
    await apiClient(uploadPath(projectId, uploadId), { method: 'DELETE', expectedStatus: 200 });
  } catch (error) {
    if (statusOf(error) !== 409) throw error;
  }
  return fetchUpload(projectId, uploadId);
}

export async function fetchUserFiles(
  projectId: string, cursor?: string | null, signal?: AbortSignal,
): Promise<{ items: UserFile[]; nextCursor: string | null }> {
  const query = cursor ? `?${new URLSearchParams({ cursor })}` : '';
  const v = await apiClient<{ items: UserFile[]; nextCursor: string | null }>(`${root(projectId)}/files${query}`, { cache: 'no-store', signal });
  return contract(Boolean(v) && Array.isArray(v.items) && v.items.every(isUserFile) &&
    (v.nextCursor === null || UUID.test(v.nextCursor)), v, '파일 목록');
}

export async function resolveUserFile(projectId: string, uri: string, signal?: AbortSignal): Promise<UserFile> {
  const v = await apiClient<UserFile>(`${root(projectId)}/files/resolve?${new URLSearchParams({ uri })}`, { cache: 'no-store', signal });
  return contract(isUserFile(v) && v.uri === uri, v, '파일 주소');
}

/** Hands over the bytes as they arrive; resolves only if the length and the SHA-256 match the record. */
async function receiveUserFile(
  projectId: string, file: UserFile, write: (bytes: Uint8Array) => void | Promise<void>,
  onProgress: (bytes: number) => void, signal?: AbortSignal,
): Promise<void> {
  const traceId = generateTraceId();
  const response = await fetch(
    `${root(projectId)}/files/${file.objectId}/versions/${file.versionId}/content`,
    {
      cache: 'no-store', signal,
      headers: { traceparent: `00-${traceId}-${generateSpanId()}-01`, Authorization: `Bearer ${getAuthToken() ?? ''}` },
    },
  );
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    if (isProblemDetails(body, response.status)) throw new ApiError(body);
    throw new Error(`서버가 내려받기를 거절했습니다. (HTTP ${response.status})`);
  }
  if (!response.body) throw new Error('서버가 파일 내용을 보내지 않았습니다.');
  const reader = response.body.getReader();
  const hash = new Sha256Stream();
  let received = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    received += value.length;
    if (received > file.sizeBytes) {
      await reader.cancel();
      break;
    }
    hash.update(value);
    await write(value);
    onProgress(received);
  }
  if (received !== file.sizeBytes || hash.hex() !== file.sha256) {
    throw new Error('받은 내용의 크기나 SHA-256이 등록된 값과 달라 저장하지 않았습니다.');
  }
}

/** Keeps the whole file in memory; only for browsers that cannot write to a chosen folder. */
export async function downloadUserFile(
  projectId: string, file: UserFile, onProgress: (bytes: number) => void, signal?: AbortSignal,
): Promise<Blob> {
  const pieces: BlobPart[] = [];
  await receiveUserFile(projectId, file, (bytes) => { pieces.push(bytes as unknown as BlobPart); }, onProgress, signal);
  return new Blob(pieces, { type: 'application/octet-stream' });
}

interface FileHandle {
  createWritable(): Promise<{ write(bytes: Uint8Array): Promise<void>; close(): Promise<void>; abort(): Promise<void> }>;
}
/** The part of FileSystemDirectoryHandle used here. */
export interface SaveFolder {
  getFileHandle(name: string, options?: { create?: boolean }): Promise<FileHandle>;
  removeEntry(name: string): Promise<void>;
}
type FolderPicker = (options: { mode: 'readwrite' }) => Promise<SaveFolder>;
const folderPicker = () => (window as unknown as { showDirectoryPicker?: FolderPicker }).showDirectoryPicker;

export const canSaveDirectly = (): boolean => typeof folderPicker() === 'function';

/**
 * Must run directly in the click. `cancelled`: the person closed the dialog. Null: use memory instead.
 *
 * A folder and not a file is asked for: showSaveFilePicker empties an existing file as soon as it is
 * chosen, so a download that fails afterwards would have destroyed it.
 */
export async function chooseSaveFolder(): Promise<SaveFolder | 'cancelled' | null> {
  try {
    return await folderPicker()?.call(window, { mode: 'readwrite' }) ?? null;
  } catch (error) {
    return error instanceof DOMException && error.name === 'AbortError' ? 'cancelled' : null;
  }
}

const MAX_NAME_TRIES = 1000;

/** The file's own name, or `name (1).ext` and so on: a name that exists is never opened for writing. */
async function unusedName(folder: SaveFolder, wanted: string): Promise<string> {
  // eslint-disable-next-line no-control-regex
  const name = wanted.replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_').replace(/[. ]+$/, '') || 'download';
  const dot = name.lastIndexOf('.');
  const [stem, extension] = dot > 0 ? [name.slice(0, dot), name.slice(dot)] : [name, ''];
  for (let n = 0; n < MAX_NAME_TRIES; n += 1) {
    const candidate = n === 0 ? name : `${stem} (${n})${extension}`;
    try {
      await folder.getFileHandle(candidate);
    } catch (error) {
      if (error instanceof DOMException && error.name === 'NotFoundError') return candidate;
      // A folder of that name is taken as well; anything else is a real failure.
      if (!(error instanceof DOMException && error.name === 'TypeMismatchError')) throw error;
    }
  }
  throw new Error('같은 이름의 파일이 너무 많습니다. 다른 폴더를 고르세요.');
}

/**
 * Writes straight to a new file in the chosen folder and returns its name. The browser keeps the
 * bytes in a temporary file until `close`, so a stopped, short or altered download leaves nothing.
 */
export async function saveUserFile(
  projectId: string, file: UserFile, folder: SaveFolder, onProgress: (bytes: number) => void, signal?: AbortSignal,
): Promise<string> {
  const name = await unusedName(folder, file.name);
  const target = await folder.getFileHandle(name, { create: true });
  let writable: Awaited<ReturnType<FileHandle['createWritable']>> | null = null;
  try {
    writable = await target.createWritable();
    const output = writable;
    await receiveUserFile(projectId, file, (bytes) => output.write(bytes), onProgress, signal);
    signal?.throwIfAborted();
    await writable.close();
    return name;
  } catch (error) {
    await writable?.abort().catch(() => undefined);
    // Only the empty file created above; no existing file was opened.
    await folder.removeEntry(name).catch(() => undefined);
    throw error;
  }
}

// ---------------------------------------------------------------------------
// Upload transfer
// ---------------------------------------------------------------------------

export const formatFileSize = (bytes: number): string => {
  const units = ['바이트', 'KiB', 'MiB', 'GiB', 'TiB'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? value : Number(value.toFixed(1))} ${units[unit]}`;
};

/** The file was not sent. `mayResume`: an earlier upload of this same file may already hold the space. */
export class UploadRefusedError extends Error {
  constructor(message: string, readonly mayResume: boolean) {
    super(message);
    this.name = 'UploadRefusedError';
  }
}

/** An unfinished upload with the same name, size and date holds different bytes. */
export class UploadContentChangedError extends Error {
  constructor() {
    super('이전에 올리던 내용과 지금 고른 파일의 내용이 다릅니다. 이전 올리기를 취소한 뒤 새로 올리세요.');
    this.name = 'UploadContentChangedError';
  }
}

export function uploadRefusal(limits: UploadLimits, sizeBytes: number): UploadRefusedError | null {
  const max = Math.min(limits.maxFileBytes, limits.partBytes * limits.maxParts);
  if (sizeBytes < 1) return new UploadRefusedError('빈 파일은 올릴 수 없습니다.', false);
  if (sizeBytes > max) {
    return new UploadRefusedError(
      `파일이 ${formatFileSize(sizeBytes)}라서 서버가 허용하는 최대 ${formatFileSize(max)}를 넘습니다.`, false);
  }
  if (limits.availableUploads < 1) {
    return new UploadRefusedError('동시에 올릴 수 있는 건수를 모두 쓰고 있습니다. 진행 중인 올리기가 끝난 뒤 다시 시도하세요.', true);
  }
  if (sizeBytes > limits.availableBytes) {
    return new UploadRefusedError(
      `남은 저장 공간이 ${formatFileSize(limits.availableBytes)}라서 ${formatFileSize(sizeBytes)} 파일을 올릴 수 없습니다.`, true);
  }
  return null;
}

function statusOf(error: unknown): number | null {
  return error instanceof ApiError ? error.problem.status : null;
}

/** No answer, or an answer that says to come back later. */
function isTransient(error: unknown): boolean {
  const status = statusOf(error);
  return status === null ? error instanceof TypeError : status === 408 || status === 429 || status >= 500;
}

export function userFileProblem(error: unknown): string {
  if (isRouteNotFoundError(error)) return '연결된 서버에는 파일 올리기 기능이 없습니다.';
  if (error instanceof ApiError) {
    const { status, code, detail, title } = error.problem;
    // A proxy answers with an HTML page, which is not a reason a person can use.
    if (code === 'NET-0413') return '서버 앞의 프록시가 조각 크기를 거절했습니다. 운영자에게 업로드 크기 설정을 확인해 달라고 하세요.';
    return `[${status} ${code}] ${detail || title}`;
  }
  if (error instanceof TypeError) return '서버에 연결하지 못했습니다.';
  return error instanceof Error && error.message ? error.message : '알 수 없는 오류입니다.';
}

export interface UploadProgress {
  phase: 'preparing' | 'uploading' | 'waiting' | UploadState;
  uploadId: string | null;
  sentBytes: number;
  verifiedBytes: number;
  note: string | null;
  file: UserFile | null;
}

export interface UploadOptions {
  projectId: string;
  file: File;
  /** Continue this upload; otherwise start, or find the unfinished one of the same file. */
  uploadId?: string | null;
  /** The person asked to look for an unfinished upload although nothing new may start. */
  resumeOnly?: boolean;
  signal: AbortSignal;
  onProgress: (progress: UploadProgress) => void;
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
}

const pause = (ms: number, signal: AbortSignal) => new Promise<void>((resolve, reject) => {
  const stop = () => { clearTimeout(timer); reject(new DOMException('중단했습니다.', 'AbortError')); };
  const timer = setTimeout(() => { signal.removeEventListener('abort', stop); resolve(); }, ms);
  if (signal.aborted) stop();
  else signal.addEventListener('abort', stop, { once: true });
});

// A failed attempt is freed by a maintenance job after two 2-minute steps. The server answers 503
// STORE-0001 with Retry-After of at least 30 seconds meanwhile, so waiting covers about 7 minutes.
const RETRY_SECONDS = [2, 5, 10, 20, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30];
const SETTLING_SECONDS = 30;
const VERIFY_LEASE_MS = 130_000;
const MAX_POLL_FAILURES = 30;

/**
 * Sends a file part by part and waits until the server has read it back.
 *
 * The request key is derived from the file itself, so choosing the same file again after a reload
 * finds the unfinished upload without keeping anything in browser storage.
 */
export async function runUpload(options: UploadOptions): Promise<UploadProgress> {
  const { projectId, file, signal, sleep = pause } = options;
  let progress: UploadProgress = {
    phase: 'preparing', uploadId: options.uploadId ?? null, sentBytes: 0, verifiedBytes: 0, note: null, file: null,
  };
  const report = (change: Partial<UploadProgress>) => {
    progress = { ...progress, ...change };
    if (!signal.aborted) options.onProgress(progress);
    return progress;
  };
  const settled = (status: UploadStatus) =>
    report({ phase: status.state, verifiedBytes: status.verifiedBytes, note: null, file: status.file });

  const limits = await fetchUploadLimits(projectId, signal);
  const refusal = progress.uploadId ? null : uploadRefusal(limits, file.size);
  if (refusal && !(refusal.mayResume && options.resumeOnly)) throw refusal;
  const partBytes = limits.partBytes;
  const partCount = Math.ceil(file.size / partBytes);
  const read = async (index: number) => {
    const bytes = new Uint8Array(await file.slice(index * partBytes, (index + 1) * partBytes).arrayBuffer());
    return { bytes, sha256: await calculateSha256(bytes) };
  };

  // Starting is safe to repeat: the same key always names the same upload.
  const begin = async (key: string) => {
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await beginUpload(projectId, file.name, file.size, key, signal);
      } catch (error) {
        if (signal.aborted || !isTransient(error) || attempt >= 4) throw error;
        report({ note: `${userFileProblem(error)} 잠시 뒤 자동으로 다시 시작합니다.` });
        await sleep(RETRY_SECONDS[attempt] * 1000, signal);
      }
    }
  };

  let status: UploadStatus | null = null;
  if (progress.uploadId) {
    status = await fetchUpload(projectId, progress.uploadId, signal);
  } else {
    const identity = await calculateSha256(JSON.stringify([projectId, file.name, file.size, file.lastModified]));
    for (let turn = 0; !status; turn += 1) {
      const started = await begin(`web-${identity}-${turn}`);
      const found = await fetchUpload(projectId, started.uploadId, signal);
      if (found.state === 'uploading' || found.state === 'verifying') status = found;
      else if (found.state === 'ready') {
        // Already stored under this key: reuse it only if the bytes are really the same.
        let same = found.parts.length === partCount;
        for (let i = 0; same && i < partCount; i += 1) same = (await read(i)).sha256 === found.parts[i].sha256;
        if (same) {
          report({ uploadId: found.uploadId, sentBytes: file.size });
          return report({ ...settled(found), note: '같은 내용의 파일이 이미 올라가 있어 다시 보내지 않았습니다.' });
        }
      }
    }
    report({ uploadId: status.uploadId });
  }

  const sendPart = async (uploadId: string, index: number, part: { bytes: Uint8Array; sha256: string }): Promise<UploadStatus | null> => {
    for (let attempt = 0; ; attempt += 1) {
      try {
        const saved = await putPart(projectId, uploadId, index, part.bytes, signal);
        if (saved.sha256 !== part.sha256 || saved.sizeBytes !== part.bytes.length) {
          throw new Error('서버에 저장된 조각이 보낸 내용과 다릅니다. 이 올리기를 취소하고 새로 올리세요.');
        }
        return null;
      } catch (error) {
        const conflict = statusOf(error) === 409;
        if (signal.aborted || (!conflict && !isTransient(error)) || attempt >= RETRY_SECONDS.length) throw error;
        // The answer may have been lost after the part was stored, or the upload may have ended.
        const current = await fetchUpload(projectId, uploadId, signal).catch((e) => {
          if (signal.aborted || !isTransient(e)) throw e;
          return null;
        });
        if (current && current.state !== 'uploading') return current;
        const stored = current?.parts.find((p) => p.index === index);
        if (stored?.sha256 === part.sha256) return null;
        // An unsettled attempt with the same bytes answers 503; a repeated 409 means other bytes.
        if (stored || (conflict && attempt > 0)) throw new UploadContentChangedError();
        const settling = error instanceof ApiError && error.problem.code === 'STORE-0001';
        report({
          phase: 'waiting',
          note: settling
            ? '저장소가 아직 이 조각을 받지 못합니다. 이전 저장 시도를 정리하는 중이면 몇 분 걸릴 수 있으며 자동으로 다시 보냅니다.'
            : `${userFileProblem(error)} 잠시 뒤 자동으로 다시 보냅니다.`,
        });
        await sleep(Math.max(RETRY_SECONDS[attempt], settling ? SETTLING_SECONDS : 0) * 1000, signal);
      }
    }
  };

  const uploadId = status.uploadId;
  if (status.sizeBytes !== file.size || status.name !== file.name) throw new UploadContentChangedError();
  if (status.state === 'uploading') {
    const stored = new Map(status.parts.map((p) => [p.index, p.sha256]));
    let sent = 0;
    report({ phase: 'uploading', sentBytes: 0 });
    for (let index = 0; index < partCount; index += 1) {
      signal.throwIfAborted();
      const part = await read(index);
      const existing = stored.get(index);
      if (existing && existing !== part.sha256) throw new UploadContentChangedError();
      if (!existing) {
        const ended = await sendPart(uploadId, index, part);
        if (ended) return settled(ended);
      }
      sent += part.bytes.length;
      report({ phase: 'uploading', sentBytes: sent, note: null });
    }
    try {
      await completeUpload(projectId, uploadId, signal);
    } catch (error) {
      // Lost answers and races are decided by the state read below.
      if (signal.aborted || (statusOf(error) !== 409 && !isTransient(error))) throw error;
    }
  } else {
    report({ sentBytes: file.size });
  }

  let failures = 0;
  let quietMs = 0;
  let verified = -1;
  for (let turn = 0; ; turn += 1) {
    try {
      status = await fetchUpload(projectId, uploadId, signal);
      failures = 0;
    } catch (error) {
      failures += 1;
      if (signal.aborted || !isTransient(error) || failures > MAX_POLL_FAILURES) throw error;
      report({ note: `${userFileProblem(error)} 확인 결과를 다시 묻고 있습니다.` });
    }
    if (failures === 0) {
      if (status.state !== 'verifying' && status.state !== 'uploading') return settled(status);
      if (status.state === 'uploading') throw new Error('서버가 완료 요청을 받지 못했습니다. 이어 올리기를 눌러 주세요.');
      quietMs = status.verifiedBytes === verified ? quietMs : 0;
      verified = status.verifiedBytes;
      report({ phase: 'verifying', verifiedBytes: verified, note: null });
      if (quietMs >= VERIFY_LEASE_MS) {
        // The server process that was checking is gone; asking again hands the check to a new one.
        quietMs = 0;
        await completeUpload(projectId, uploadId, signal).catch(() => undefined);
      }
    }
    const wait = turn < 3 ? 1000 : 2000;
    quietMs += wait;
    await sleep(wait, signal);
  }
}
