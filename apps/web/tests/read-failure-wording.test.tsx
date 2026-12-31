// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/app/App';
import * as session from '../src/features/auth/session';
import * as client from '../src/shared/api/client';
import * as projects from '../src/shared/api/projectObservation';
import * as runs from '../src/shared/api/runApprovalObservation';
import * as fabric from '../src/features/desktop/fabricControlApi';
import { ResourceExplorer } from '../src/features/desktop/ResourceExplorer';
import * as storage from '../src/shared/api/storageObservation';
import { readFailure, readFailureText } from '../src/shared/api/readFailure';

const projectId = 'prj_01ARZ3NDEKTSV4RRFFQ69G5FAV';
const refused = (status: number, code: string, detail: string) => new client.ApiError({
  type: 'about:blank', title: 'Refused', status, code, detail, traceId: 'trace-1',
} as ConstructorParameters<typeof client.ApiError>[0]);
const forbidden = () => refused(403, 'AUTH-0030', 'Project permission is unavailable');
const broken = () => refused(503, 'STORE-0001', 'Try again later');
const noAnswer = () => new TypeError('Failed to fetch');

describe('Why a list could not be read', () => {
  it('calls only a missing answer a connection problem', () => {
    expect(readFailure(forbidden())).toBe('forbidden');
    expect(readFailure(broken())).toBe('answered');
    expect(readFailure(new Error('Run 응답 형식 불일치'))).toBe('answered');
    expect(readFailure(noAnswer())).toBe('unreachable');
    expect(readFailure(new DOMException('aborted', 'AbortError'), true)).toBe('unreachable');
    expect(readFailureText('answered', '목록을', null)).not.toContain('통신할 수 없');
  });
});

describe('App tells a refusal from a lost connection on every screen that reads a list', () => {
  let root: Root;
  let container: HTMLDivElement;
  let failure: () => Error;

  beforeEach(() => {
    vi.useFakeTimers();
    localStorage.clear();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    vi.spyOn(session, 'hasLoginCallback').mockReturnValue(true);
    vi.spyOn(session, 'completeLogin').mockImplementation(async () => ({
      token: 'test-token',
      user: { id: 'usr_test', name: 'Viewer', role: 'developer', tenantId: 'ten_test' },
      expiresAt: Math.floor(Date.now() / 1000) + 1800,
    }));
    vi.spyOn(session, 'commitSession').mockImplementation(() => {});
    vi.spyOn(projects, 'fetchProjects').mockResolvedValue([{
      id: projectId, name: 'project', tenantId: 'ten_test', createdAt: new Date().toISOString(),
    }]);
    vi.spyOn(projects, 'fetchProjectWorkspaces').mockResolvedValue([]);
    vi.spyOn(runs, 'fetchObservedRuns').mockImplementation(async () => { throw failure(); });
    vi.spyOn(runs, 'fetchObservedApprovals').mockImplementation(async () => { throw failure(); });
    vi.spyOn(fabric, 'getDiscoveryCandidates').mockImplementation(async () => { throw failure(); });
    vi.spyOn(fabric, 'getStorageContributions').mockResolvedValue([]);
    vi.spyOn(fabric, 'getNodeResourceUsage').mockResolvedValue(null);
    vi.spyOn(storage, 'fetchStorageObservation').mockResolvedValue(null);
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => {
      if (path.endsWith('/nodes')) throw failure();
      return {};
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(0); });
  async function open(tab: string) {
    const button = container.querySelector<HTMLButtonElement>(`[data-testid="header-tab-${tab}"]`);
    expect(button, tab).not.toBeNull();
    await act(async () => button!.click());
    await settle();
    return container.textContent ?? '';
  }
  async function start(next: () => Error) {
    failure = next;
    await act(async () => root.render(<App />));
    await settle();
  }

  it('names the missing permission after a 403', async () => {
    await start(forbidden);
    for (const [tab, title] of [
      ['runs', 'Run 작업 목록을 볼 권한 없음'], ['approvals', '승인 안건을 볼 권한 없음'],
      ['dashboard', '클러스터 노드를 볼 권한 없음'],
    ]) {
      const text = await open(tab);
      expect(text).toContain(title);
      expect(text).toContain('볼 권한이 없습니다. 서버와의 연결 문제가 아닙니다.');
      expect(text).toContain('[AUTH-0030] Project permission is unavailable');
      expect(text).not.toContain('통신할 수 없');
      expect(text).not.toContain('서버 연결 상태를 확인');
    }
    const nodes = await open('nodes');
    expect(nodes).toContain('권한');
    expect(nodes).not.toContain('통신');
    const pool = await open('fabric');
    expect(pool).toContain('(GET /v1/nodes) 조회 권한 없음');
    expect(pool).not.toContain('(GET /v1/nodes) 통신 오류');
  });

  it('does not blame the connection when the server answered with an error', async () => {
    await start(broken);
    for (const tab of ['runs', 'approvals', 'dashboard']) {
      const text = await open(tab);
      expect(text).toContain('서버가 요청을 처리하지 못해');
      expect(text).toContain('[STORE-0001] Try again later');
      expect(text).not.toContain('통신할 수 없');
      expect(text).not.toContain('권한이 없습니다');
    }
  });

  it('keeps the connection wording when no answer came', async () => {
    await start(noAnswer);
    for (const tab of ['runs', 'approvals', 'dashboard']) {
      const text = await open(tab);
      expect(text).toContain('서버와 통신할 수 없어');
      expect(text).not.toContain('권한이 없습니다');
    }
    expect(await open('fabric')).toContain('(GET /v1/nodes) 통신 오류');
  });

  it.each([
    [forbidden, '조회 권한 없음'], [broken, '조회 오류'], [noAnswer, '연결 오류'],
  ])('names the reason the discovery list gives (%#)', async (next, word) => {
    failure = next;
    await act(async () => root.render(<ResourceExplorer nodes={[]} initialTab="discovery" tenantId="ten_test" />));
    await settle();
    expect(container.querySelector('[data-testid="discovery-error-banner"]')?.textContent)
      .toContain(`디스커버리 서비스 ${word}`);
  });
});
