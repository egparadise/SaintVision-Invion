// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { RunDetail } from '@/features/runs/RunDetail';
import { RunList } from '@/features/runs/RunList';
import { fetchObservedRuns } from '@/shared/api/runApprovalObservation';

const id = (last: string) => `run_01ARZ3NDEKTSV4RRFFQ69G5FA${last}`;
const view = (runId: string, state: string, retryOfRunId: string | null) => ({
  runId, tenantId: '00000000-0000-4000-8000-000000000041', projectId: 'prj_1', state, version: 1, attempt: 0,
  createdAt: '2026-12-31T00:00:00+00:00', retryOfRunId,
});
let host: HTMLDivElement;
let root: Root;
const at = (name: string) => host.querySelector(`[data-testid="${name}"]`);

beforeEach(() => {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: any) => {
    const list = String(input).split('?')[0] === '/v1/projects/prj_1/runs';
    return new Response(JSON.stringify(list
      ? { items: [view(id('A'), 'failed', null), view(id('B'), 'planned', id('A'))], nextCursor: null }
      : { title: 'x', status: 404, code: 'RES-0004', detail: 'none' }), {
      status: list ? 200 : 404, headers: { 'Content-Type': list ? 'application/json' : 'application/problem+json' } });
  });
});
afterEach(() => { act(() => root.unmount()); host.remove(); vi.restoreAllMocks(); });

it('names the Run a retry came from, and when each was created, as the server says', async () => {
  const runs = await fetchObservedRuns('prj_1');
  await act(async () => { root.render(<RunList runs={runs} />); });
  expect(at(`run-retry-of-${id('B')}`)!.textContent).toBe(`↳ 재시도 (원래 실행: ${id('A')})`);
  expect(at(`run-retry-of-${id('A')}`)).toBeNull();
  const created = new Date('2026-12-31T00:00:00Z').toLocaleString('ko-KR');
  expect(at(`run-created-at-${id('A')}`)!.textContent).toBe(`생성: ${created}`);

  await act(async () => { root.render(<RunDetail run={runs[1]!} onBack={() => {}} />); });
  expect(at('run-detail-retry-of')!.textContent).toBe(`재시도 (원래 실행: ${id('A')})`);
  expect(at('run-detail-created-at')!.textContent).toBe(`생성: ${created}`);
  await act(async () => { root.render(<RunDetail run={runs[0]!} onBack={() => {}} />); });
  expect(at('run-detail-retry-of')).toBeNull();
});
