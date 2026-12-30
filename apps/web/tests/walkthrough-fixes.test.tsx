// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import { createHash } from 'node:crypto';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { RunItem } from '@/contracts/types';
import { ModelCreatePanel } from '@/features/mlops/ModelCreatePanel';
import { RunDetail } from '@/features/runs/RunDetail';
import * as client from '@/shared/api/client';

let box: HTMLDivElement;
let root: Root;
const at = <T extends Element = HTMLElement>(id: string) => box.querySelector<T>(`[data-testid="${id}"]`);
const press = async (id: string) => act(async () => { at(id)!.click(); });
const type = async (id: string, value: string) => act(async () => {
  const input = at<HTMLInputElement>(id)!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
});

beforeEach(() => {
  box = document.body.appendChild(document.createElement('div'));
  root = createRoot(box);
});
afterEach(async () => {
  await act(async () => root.unmount());
  box.remove();
  vi.restoreAllMocks();
});

describe('a finished run in Runs', () => {
  const run = { id: 'run_a', projectId: 'prj_a', state: 'running', attempt: 1 } as RunItem;
  const bytes = 'the result';
  const open = async (state: string, runId = 'run_a') => {
    vi.spyOn(client, 'getAuthToken').mockReturnValue('token-in-memory');
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      if (url.endsWith('/result')) return { runId, projectId: 'prj_a', state } as never;
      if (url.endsWith('/artifacts')) return {
        source: 'execution-kernel', runId: 'run_a', projectId: 'prj_a', count: 1, verifiedCount: 1,
        completedAt: null, absentReason: null,
        artifacts: [{ path: 'outputs/result.txt', byteSize: 10, checksumSha256: 'a'.repeat(64), evidenceId: null }],
      } as never;
      throw new Error('not used');
    });
    await act(async () => root.render(<RunDetail run={run} onBack={() => {}} />));
    await press('tab-artifacts');
  };

  it('shows the ended state although the list still says running', async () => {
    await open('succeeded');
    expect(at('run-detail-status-badge')?.textContent).toBe('SUCCEEDED');
  });

  it('offers the editor only for a run that succeeded or waits to be resumed', async () => {
    const openEditor = vi.fn();
    const show = (state: string) => act(async () => root.render(
      <RunDetail key={state} run={{ ...run, state } as RunItem} onBack={() => {}} onOpenEditor={openEditor} />));
    vi.spyOn(client, 'apiClient').mockRejectedValue(new Error('not used'));
    for (const state of ['running', 'failed', 'cancelled']) {
      await show(state);
      expect(at('run-open-editor')).toBeNull();
    }
    for (const state of ['recovering', 'succeeded']) {
      await show(state);
      await press('run-open-editor');
    }
    expect(openEditor.mock.calls).toEqual([['run_a'], ['run_a']]);
  });

  it('keeps the list state for a run that has not ended and for the answer of another run', async () => {
    await open('verifying');
    expect(at('run-detail-status-badge')?.textContent).toBe('RUNNING');
    await act(async () => root.unmount());
    root = createRoot(box);
    await open('succeeded', 'run_b');
    expect(at('run-detail-status-badge')?.textContent).toBe('RUNNING');
  });

  it('downloads with the login and saves only bytes that match the server hash', async () => {
    await open('succeeded');
    const save = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:x');
    const answer = (sha: string) => new Response(bytes, { headers: { 'X-Content-SHA256': sha } });
    const fetched = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(answer('0'.repeat(64)))
      .mockResolvedValueOnce(answer(createHash('sha256').update(bytes).digest('hex')));
    await press('download-artifact-outputs/result.txt');
    await vi.waitFor(() => expect(at('artifact-download-error')?.textContent).toContain('해시와 달라'));
    expect(save).not.toHaveBeenCalled();
    expect(fetched.mock.calls[0][1]?.headers).toEqual({ Authorization: 'Bearer token-in-memory' });
    await act(async () => {});
    await press('download-artifact-outputs/result.txt');
    await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(at('artifact-download-error')).toBeNull();
  });
});

describe('the first model of a project', () => {
  const model = { projectId: 'prj_a', modelId: 'mdl_a', name: 'first', task: null, description: null, createdAt: 'x' };
  const show = async (canApprove = true) => {
    const onSelect = vi.fn();
    await act(async () => root.render(
      <ModelCreatePanel projectId="prj_a" modelId="" canApprove={canApprove} onSelect={onSelect} />));
    return onSelect;
  };
  const problem = (status: number, code: string) =>
    new client.ApiError({ status, code, title: 'x', detail: 'server words' } as never);

  it('repeats a lost request with the same key, then selects the created model', async () => {
    const onSelect = await show();
    const api = vi.spyOn(client, 'apiClient').mockRejectedValueOnce(problem(503, 'SYS-0001')).mockResolvedValue(model as never);
    await type('model-create-name', 'first');
    await press('model-create-submit');
    expect(at('model-create-error')?.textContent).toContain('SYS-0001');
    await press('model-create-submit');
    expect(api.mock.calls[1]).toEqual(api.mock.calls[0]);
    expect(api.mock.calls[0]).toEqual(['/v1/projects/prj_a/models', expect.objectContaining({
      method: 'POST', body: '{"name":"first"}', idempotencyKey: expect.stringMatching(/^mdl_/),
    })]);
    expect(onSelect).toHaveBeenCalledWith('mdl_a');
    expect(at('model-create-notice')?.textContent).toContain('first');
  });

  it('explains a used name and refuses a name the server cannot store', async () => {
    const onSelect = await show();
    const api = vi.spyOn(client, 'apiClient').mockRejectedValue(problem(409, 'GRAPH-0002'));
    await type('model-create-name', 'a/b');
    await press('model-create-submit');
    expect(at('model-create-error')?.textContent).toContain('공백, @, /');
    expect(api).not.toHaveBeenCalled();
    await type('model-create-name', 'first');
    await press('model-create-submit');
    expect(at('model-create-error')?.textContent).toContain('이미 쓰는 이름');
    expect(onSelect).not.toHaveBeenCalled();
  });

  it('reads every page of the model list and lets one be chosen; creating needs approval permission', async () => {
    const onSelect = await show(false);
    const api = vi.spyOn(client, 'apiClient')
      .mockResolvedValueOnce({ items: [model], nextCursor: 'mdl_a' } as never)
      .mockResolvedValueOnce({ items: [{ ...model, modelId: 'mdl_b', name: 'second' }], nextCursor: null } as never);
    await type('model-create-name', 'third');
    expect(at<HTMLButtonElement>('model-create-submit')!.disabled).toBe(true);
    await press('model-list-load');
    expect(api.mock.calls[1][0]).toBe('/v1/projects/prj_a/models?limit=100&after=mdl_a');
    const list = at<HTMLSelectElement>('model-list')!;
    expect([...list.options].map((o) => o.value)).toEqual(['', 'mdl_a', 'mdl_b']);
    await act(async () => { list.value = 'mdl_b'; list.dispatchEvent(new Event('change', { bubbles: true })); });
    expect(onSelect).toHaveBeenCalledWith('mdl_b');
  });
});
