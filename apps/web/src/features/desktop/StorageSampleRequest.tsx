import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { RunItem, StorageObservationView } from '@/contracts/types';
import { onAuthTeardown } from '@/shared/api/client';
import { fetchObservedRuns } from '@/shared/api/runApprovalObservation';
import { fetchStorageObservation, requestStorageSample } from '@/shared/api/storageObservation';
import { getStorageLocations, type StorageContribution } from './fabricControlApi';
import { storageSampleOutcome } from './storageSampleOutcome';
import { oversizedSamples, storageSampleRefusal } from './storageSampleRefusal';

interface Request { runId: string; key: string }

/**
 * Requests without a known result, kept while the page lives. Closing and opening this screen, or
 * pressing twice, must continue the same request instead of starting another check.
 */
const unanswered = new Map<string, Request>();
let forgottenOnLogout = false;

function remember(key: string, request: Request) {
  if (!forgottenOnLogout) {
    onAuthTeardown(() => unanswered.clear());
    forgottenOnLogout = true;
  }
  unanswered.set(key, request);
}

const ENDED = ['succeeded', 'failed', 'cancelled', 'recovering'];
const ANSWER_WAIT_MS = 45_000;

type Shown =
  | { step: 'waiting' }
  | { step: 'recorded'; runId: string; requestId: string; reading: boolean; problem?: string }
  | { step: 'result'; runId: string; view: StorageObservationView }
  | { step: 'refused'; reason: string; code: string | null; earlierUnknown: boolean }
  | { step: 'unknown'; reason: string; code: string | null };

export interface StorageSampleRequestProps {
  projectId?: string;
  /** The Run the app shows; a new one means that the list of Runs has changed. */
  runId?: string;
  contributions: StorageContribution[];
  contributionsState: 'loading' | 'success' | 'error';
}

function newKey(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return `storage-sample-${Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')}`;
}

const control: React.CSSProperties = {
  padding: '6px 10px', fontSize: '0.75rem', borderRadius: '4px', maxWidth: '100%',
  backgroundColor: 'var(--color-bg-surface)', color: 'var(--color-text-primary)', border: '1px solid var(--color-text-muted)',
};

export const StorageSampleRequest: React.FC<StorageSampleRequestProps> = ({ projectId: project, runId, contributions, contributionsState }) => {
  const projectId = project?.trim() ?? '';
  const [runs, setRuns] = useState<RunItem[] | null>(null);
  const [runsProblem, setRunsProblem] = useState<string | null>(null);
  const [chosenFolder, setChosenFolder] = useState('');
  const [chosenRun, setChosenRun] = useState('');
  // Kept with its folder, so that one folder's answer is never shown under another.
  const [shown, setShown] = useState<Record<string, Shown>>({});
  const [busyFolder, setBusyFolder] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mounted = useRef(true);
  const runsRead = useRef(0);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const loadRuns = useCallback(async () => {
    if (!projectId) return;
    const read = ++runsRead.current;
    setRunsProblem(null);
    try {
      const all = await fetchObservedRuns(projectId);
      if (read === runsRead.current) setRuns(all.filter((run) => !ENDED.includes(run.state)).reverse());
    } catch (error) {
      if (read !== runsRead.current) return;
      setRuns(null);
      setRunsProblem(error instanceof Error && error.message ? error.message : '서버와 통신하지 못했습니다.');
    }
  }, [projectId]);

  useEffect(() => { void loadRuns(); }, [loadRuns, runId]);

  const active = contributions.filter((folder) => folder.status === 'active');
  // While a request runs, its own folder stays selected even when the list is read again.
  const folder = busyFolder ?? (active.find((item) => item.contributionId === chosenFolder) ?? active[0])?.contributionId;
  const pendingKey = `${projectId}|${folder}`;
  const pending = folder ? unanswered.get(pendingKey) : undefined;
  const run = pending?.runId ?? (runs?.find((item) => item.id === chosenRun) ?? runs?.[0])?.id;
  const busy = busyFolder !== null;
  const now = folder ? shown[folder] : undefined;

  const blocked = !projectId ? '프로젝트를 먼저 선택하세요.'
    : busy ? null
    : contributionsState === 'loading' ? '폴더 목록을 읽는 중입니다.'
    : contributionsState === 'error' ? '폴더 목록을 읽지 못해 점검할 폴더를 고를 수 없습니다.'
    : contributions.length === 0 ? '내가 등록한 폴더가 없어 요청할 수 없습니다. 점검은 폴더를 등록한 사용자만 요청할 수 있고, 다른 사용자가 등록한 폴더는 여기에 나오지 않습니다.'
    : !folder ? '활성 상태인 폴더가 없어 요청할 수 없습니다. 위 목록에서 폴더를 먼저 활성화하세요.'
    : run ? null
    : runsProblem ? `실행 목록을 읽지 못했습니다: ${runsProblem}`
    : runs === null ? '실행 목록을 읽는 중입니다.'
    : '끝나지 않은 실행이 없어 요청할 수 없습니다. 점검 기록은 진행 중인 실행에 남습니다. 실행을 시작한 뒤 다시 시도하세요.';

  const show = (target: string, next: Shown) => {
    if (mounted.current) setShown((all) => ({ ...all, [target]: next }));
  };

  const readResult = async (target: string, runOf: string, requestId: string) => {
    show(target, { step: 'recorded', runId: runOf, requestId, reading: true });
    try {
      const view = await fetchStorageObservation(projectId, runOf, requestId);
      if (view.contributionId !== target) throw new Error('다른 폴더의 결과가 왔습니다.');
      show(target, { step: 'result', runId: runOf, view });
    } catch (error) {
      const problem = error instanceof Error && error.message ? error.message : '서버와 통신하지 못했습니다.';
      show(target, { step: 'recorded', runId: runOf, requestId, reading: false, problem });
    }
  };

  /** One request at a time, whatever is pressed twice. */
  const whileBusy = async (target: string, work: () => Promise<void>) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusyFolder(target);
    try {
      await work();
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusyFolder(null);
    }
  };

  const ask = () => {
    if (blocked || !folder || !run) return;
    const target = folder;
    return whileBusy(target, async () => {
      const repeated = unanswered.has(pendingKey);
      const request = unanswered.get(pendingKey) ?? { runId: run, key: newKey() };
      const settle = () => { if (unanswered.get(pendingKey) === request) unanswered.delete(pendingKey); };
      remember(pendingKey, request);
      show(target, { step: 'waiting' });
      const wait = new AbortController();
      const timer = setTimeout(() => wait.abort(), ANSWER_WAIT_MS);
      let requestId: string;
      try {
        ({ requestId } = await requestStorageSample(projectId, request.runId, target, request.key, wait.signal));
        settle();
      } catch (error) {
        const refusal = storageSampleRefusal(error, repeated);
        let { reason } = refusal;
        if (refusal.outcomeUnknown) {
          show(target, { step: 'unknown', reason, code: refusal.code });
          return;
        }
        settle();
        if (refusal.filesMayBeTooLarge) {
          const large = await getStorageLocations(target).then((page) => oversizedSamples(page.items), () => []);
          if (large.length > 0) {
            reason = `1 MiB를 넘는 파일이 있어 점검 전체가 거절됐습니다: ${large.map((file) => file.relativePath).join(', ')}. ` +
              '점검은 늘 같은 순서로 앞의 파일 32개까지만 봅니다. 이 파일이 그 안에 있는 동안에는 다시 눌러도 거절되고, 7일 점검 경보도 꺼지지 않을 수 있습니다.';
          } else if (!repeated) {
            reason += ' 큰 파일 때문이라면 다시 눌러도 거절되고, 7일 점검 경보도 꺼지지 않을 수 있습니다.';
          }
        }
        show(target, { step: 'refused', reason, code: refusal.code, earlierUnknown: refusal.earlierUnknown });
        if (refusal.runChanged && mounted.current) void loadRuns();
        return;
      } finally {
        clearTimeout(timer);
      }
      await readResult(target, request.runId, requestId);
    });
  };

  const message = ((): { state: string; color: string; title: string; detail?: string } => {
    if (!now) {
      return pending
        ? { state: 'unknown', color: 'var(--color-status-degraded)', title: '결과를 모름', detail: '앞서 보낸 요청의 결과를 받지 못했습니다. 단추를 누르면 같은 요청으로 이어서 확인합니다.' }
        : { state: 'none', color: 'var(--color-text-muted)', title: '이 화면에서 아직 요청하지 않았습니다.' };
    }
    switch (now.step) {
      case 'waiting':
        return { state: 'waiting', color: 'var(--color-status-degraded)', title: '요청을 보냄, 노드 응답을 기다리는 중', detail: '아직 정상으로 확인된 것이 아닙니다.' };
      case 'recorded':
        return { state: 'recorded', color: 'var(--color-status-degraded)', title: now.reading ? '점검이 기록됨, 결과를 읽는 중' : '점검은 기록됐지만 결과를 읽지 못함',
          detail: `기록됐다는 것이 정상이라는 뜻은 아닙니다.${now.problem ? ` (${now.problem})` : ''}` };
      case 'refused':
        return { state: 'refused', color: 'var(--color-status-offline)', title: now.earlierUnknown ? '거절됨' : '거절됨, 점검이 기록되지 않음',
          detail: `${now.reason}${now.code ? ` [${now.code}]` : ''}${now.earlierUnknown ? ' 앞서 보낸 요청이 기록됐는지는 알 수 없습니다.' : ''}` };
      case 'unknown':
        return { state: 'unknown', color: 'var(--color-status-degraded)', title: '결과를 모름',
          detail: `${now.reason}${now.code ? ` [${now.code}]` : ''} 점검이 기록됐는지 알 수 없습니다. 단추를 누르면 같은 요청으로 이어서 확인합니다.` };
      case 'result': {
        const { observation, status } = now.view;
        if (!observation) {
          return { state: 'unknown', color: 'var(--color-status-degraded)', title: '결과를 모름', detail: `서버에 아직 점검 결과가 없습니다 (status: ${status}).` };
        }
        const outcome = storageSampleOutcome(observation);
        const counts = `비교 ${observation.sampled}개, 불일치 ${observation.mismatches}개, 기준이 없어 비교하지 못함 ${observation.unverifiable}개, 이번에 보지 않음 ${observation.unsampled}개.`;
        if (outcome.sample === 'match') return { state: 'match', color: outcome.color, title: '정상: 비교한 파일이 모두 기준과 같음', detail: counts };
        if (outcome.sample === 'mismatch') return { state: 'mismatch', color: outcome.color, title: '불일치: 기준과 다르거나 없는 파일이 있음', detail: counts };
        return { state: 'unconfirmed', color: outcome.color, title: '점검은 기록됐지만 정상인지 확인되지 않음', detail: counts };
      }
    }
  })();
  const observedAt = now?.step === 'result' ? now.view.observation?.observedAt : undefined;
  const unread = now?.step === 'recorded' && !now.reading ? now : null;

  return (
    <div data-testid="storage-sample-request" style={{ marginBottom: '16px', fontSize: '0.75rem' }}>
      <h4 style={{ fontSize: '0.8125rem', fontWeight: 600, margin: '0 0 4px 0' }}>표본 점검 요청</h4>
      <p style={{ color: 'var(--color-text-muted)', margin: '0 0 8px 0' }}>
        제공 폴더는 7일마다 점검해야 합니다. 노드가 폴더의 파일을 최대 32개까지 읽어 등록된 기준과 비교합니다.
      </p>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'flex-end' }}>
        <label style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: '2px', minWidth: 0, maxWidth: '100%' }}>
          점검할 폴더
          <select data-testid="storage-sample-folder" value={folder ?? ''} disabled={busy || active.length === 0}
            onChange={(event) => setChosenFolder(event.target.value)} style={control}>
            {active.length === 0 && <option value="">없음</option>}
            {active.map((item) => <option key={item.contributionId} value={item.contributionId}>{item.declaredPath} ({item.nodeId})</option>)}
          </select>
        </label>
        <label style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: '2px', minWidth: 0, maxWidth: '100%' }}>
          기록을 남길 실행
          <select data-testid="storage-sample-run" value={run ?? ''} disabled={busy || !!pending || !runs?.length}
            onChange={(event) => setChosenRun(event.target.value)} style={control}>
            {!run && <option value="">없음</option>}
            {run && !runs?.some((item) => item.id === run) && <option value={run}>{run}</option>}
            {runs?.map((item) => <option key={item.id} value={item.id}>{item.id} ({item.state})</option>)}
          </select>
        </label>
        <button type="button" data-testid="storage-sample-request-btn" onClick={ask} disabled={busy || !!blocked}
          aria-describedby={blocked ? 'storage-sample-blocked' : undefined}
          style={{ ...control, fontWeight: 600, cursor: busy || blocked ? 'not-allowed' : 'pointer',
            ...(busy || blocked ? { color: 'var(--color-text-muted)', backgroundColor: 'var(--color-bg-subtle)' }
              : { color: 'var(--color-brand-primary-fg)', backgroundColor: 'var(--color-brand-primary-bg)' }) }}>
          {busy ? '점검 요청 중...' : pending ? '같은 요청으로 다시 확인' : '표본 점검 요청'}
        </button>
        {unread && (
          <button type="button" data-testid="storage-sample-read-btn" disabled={busy} style={{ ...control, cursor: 'pointer' }}
            onClick={() => folder && whileBusy(folder, () => readResult(folder, unread.runId, unread.requestId))}>
            결과 다시 읽기
          </button>
        )}
        <button type="button" data-testid="storage-sample-reload-runs" disabled={busy || !projectId} onClick={() => void loadRuns()}
          style={{ ...control, cursor: 'pointer' }}>
          실행 목록 다시 읽기
        </button>
      </div>
      {blocked && (
        <div id="storage-sample-blocked" data-testid="storage-sample-blocked" style={{ marginTop: '6px', color: 'var(--color-status-degraded)' }}>{blocked}</div>
      )}
      {/* Always mounted, so that a screen reader announces each new state. */}
      <div role="status" aria-live="polite" data-testid="storage-sample-state" data-state={message.state} style={{ marginTop: '8px', overflowWrap: 'anywhere' }}>
        <strong style={{ color: message.color }}>{message.title}</strong>
        {message.detail && <div style={{ marginTop: '2px' }}>{message.detail}</div>}
        {typeof observedAt === 'number' && (
          <div data-testid="storage-sample-observed-at" style={{ marginTop: '2px' }}>
            이번 점검 시각: {new Date(observedAt * 1000).toLocaleString('ko-KR')}
          </div>
        )}
      </div>
    </div>
  );
};
