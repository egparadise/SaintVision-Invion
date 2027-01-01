// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from '../src/app/App';
import * as fabric from '../src/features/desktop/fabricControlApi';
import * as session from '../src/features/auth/session';
import * as client from '../src/shared/api/client';
import * as kernel from '../src/shared/api/kernelMutations';
import * as projects from '../src/shared/api/projectObservation';
import * as observed from '../src/shared/api/runApprovalObservation';

let host: HTMLDivElement;
let root: Root;
let refuse: (reason: Error) => void;

const project = (id: string) => ({ id, name: id, tenantId: 'ten_a', createdAt: '2026-12-31T00:00:00Z' });
const run = (projectId: string, id: string) => ({
  id, projectId, objective: id, state: 'running', requesterId: 'usr_a', createdAt: '2026-12-31T00:00:00Z', attempt: 1, version: 1,
}) as any;
const at = <T extends HTMLElement>(id: string) => host.querySelector(`[data-testid="${id}"]`) as T | null;
const settle = () => act(async () => { await new Promise((done) => setTimeout(done, 20)); });
const press = async (name: string) => {
  await act(async () => { [...host.querySelectorAll('button')].find((button) => button.textContent!.includes(name))!.click(); });
  await settle();
};
const click = async (id: string) => { await act(async () => { at(id)!.click(); }); await settle(); };
const choose = async (id: string) => {
  const select = [...host.querySelectorAll('select')].find((one) => [...one.options].some((option) => option.value === id))!;
  await act(async () => { select.value = id; select.dispatchEvent(new Event('change', { bubbles: true })); });
  await settle();
};

beforeEach(async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } })));
  vi.spyOn(fabric, 'getDiscoveryCandidates').mockResolvedValue([]);
  vi.spyOn(fabric, 'getStorageContributions').mockResolvedValue([]);
  vi.spyOn(fabric, 'getNodeResourceUsage').mockResolvedValue(null);
  const callback = vi.spyOn(session, 'hasLoginCallback').mockReturnValue(true);
  vi.spyOn(session, 'completeLogin').mockResolvedValue({
    token: 'test-only', user: { id: 'usr_a', name: 'A', role: 'admin', tenantId: 'ten_a' } } as any);
  vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => (path.includes('/nodes') ? { items: [], total: 0 } : {}) as never);
  vi.spyOn(projects, 'fetchProjects').mockResolvedValue([project('prj_a'), project('prj_b')]);
  vi.spyOn(projects, 'fetchProjectWorkspaces').mockResolvedValue([]);
  vi.spyOn(observed, 'fetchObservedApprovals').mockResolvedValue([]);
  vi.spyOn(observed, 'fetchObservedRuns').mockImplementation(async (id: string) =>
    id === 'prj_a' ? [run('prj_a', 'run_1'), run('prj_a', 'run_2')] : [run('prj_b', 'run_9')]);
  vi.spyOn(kernel, 'cancelKernelRun').mockImplementation(() => new Promise((_done, fail) => { refuse = fail; }));
  vi.spyOn(console, 'warn').mockImplementation(() => undefined);
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root.render(<App />); });
  await settle();
  callback.mockReturnValue(false);
  await press('Runs 실행');
  await click('run-select-btn-run_1');
  await press('Run 취소');
  await press('즉시 취소 실행');
  expect(kernel.cancelKernelRun).toHaveBeenCalledTimes(1);
});
afterEach(() => { act(() => root.unmount()); host.remove(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('names the Run whose cancel failed, wherever the alert is read', async () => {
  await act(async () => { refuse(new Error('no answer')); });
  expect(at('app-global-action-error')!.textContent).toContain('Run (run_1) 취소를 확인하지 못했습니다');
});

it('keeps a failed cancel for its Run when another project was chosen before the answer', async () => {
  await choose('prj_b');
  await act(async () => { refuse(new Error('no answer')); });
  expect(host.textContent).not.toContain('취소를 확인하지 못했습니다');
  await choose('prj_a');
  await press('Runs 실행');
  if (!at('run-detail-status-badge')) await click('run-select-btn-run_1');
  await settle();
  expect(host.textContent).toContain('취소를 확인하지 못했습니다');
});
