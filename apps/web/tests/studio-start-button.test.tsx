/** @vitest-environment happy-dom */
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { performLogout } from '../src/features/auth/session';
import { DeveloperStudio } from '../src/features/studio/DeveloperStudio';
import * as client from '../src/shared/api/client';
import { modelRunRefusal } from '../src/shared/api/modelRuns';
import { programFor, startSizes } from '../src/shared/api/workspaceStart';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const projectId = 'prj_0123456789ABCDEFGHJKMNPQRS';
const workspaceId = 'wsp_0123456789ABCDEFGHJKMNPQRS';
const runId = 'run_0123456789ABCDEFGHJKMNPQRS';
const nodeId = 'nod_0123456789ABCDEFGHJKMNPQRS';
const tenantId = '123e4567-e89b-42d3-a456-426614174000';
const profile = {
  name: 'restricted:test:1', nodeId, imageDigests: ['sha256:' + 'a'.repeat(64)],
  commands: ['/usr/local/bin/python3'], maxCpuMillis: 1000, maxMemoryBytes: 512 * 1024 ** 2,
  maxTimeoutSeconds: 15, renewable: false, maxSnapshotBytes: 65536, maxContentBytes: 32768,
};
const PREFIX = 'inv.start-request:';
const at = (id: string) => document.querySelector(`[data-testid="${id}"]`) as any;
const stored = () => Object.keys(sessionStorage).filter((name) => name.startsWith(PREFIX));

let container: HTMLDivElement;
let root: Root;
let posts: Array<{ url: string; key: string; body: any }>;
let answer: Record<string, unknown>;
let refuse: ((url: string) => unknown) | undefined;
let observed: number;

beforeEach(() => {
  sessionStorage.clear();
  posts = []; answer = {}; refuse = undefined; observed = 0;
  vi.spyOn(client, 'apiClient').mockImplementation(async (url: string, options: any = {}) => {
    if (url.includes('/start-readiness')) return {
      projectId, workspaceId, canPrepare: true, scope: 'prepare-request-only-not-execution-approval', blockedBy: [],
      requiredApprovals: 2, objectiveRequired: true, profile,
      observedAt: new Date(Date.UTC(2026, 11, 30, 0, 0, observed++)).toISOString(), ...answer,
    } as any;
    if (options.method === 'POST') {
      const body = JSON.parse(options.body);
      posts.push({ url, key: options.idempotencyKey, body });
      const error = refuse?.(url);
      if (error) throw error;
      const run = { runId, tenantId, projectId, state: 'draft', version: 1, attempt: 0 };
      if (url.endsWith('/runs')) return run as any;
      return { startId: body.startId, workload: body.workload, run: { ...run, state: 'awaiting_approval', version: 4 },
        approval: { approvalId: 'apr_0123456789ABCDEFGHJKMNPQRS', status: 'pending' } } as any;
    }
    if (url.endsWith('/workspaces')) return { projectId, workspaces: [], count: 0 } as any;
    if (url.includes('/execution-readiness')) return { checks: [], blockedBy: [] } as any;
    return { shards: [] } as any;
  });
  container = document.createElement('div');
  document.body.appendChild(container);
});

const settle = async () => { for (let i = 0; i < 12; i += 1) await new Promise((done) => setTimeout(done, 0)); };
async function open(account = 'oidc:' + 'a'.repeat(64), step: 2 | 3 = 3) {
  root = createRoot(container);
  await act(async () => {
    root.render(<DeveloperStudio
      project={{ id: projectId, name: 'Start', createdAt: '2026-12-30T00:00:00Z' }}
      // What the current server sends: no observationOnly field, which the mapper reads as true.
      nodes={[{ id: nodeId, hostname: 'node', status: 'online', os: 'linux', observationOnly: true } as any]}
      runs={[]} currentUser={{ id: account, name: 'Requester', role: 'requester', tenantId }}
      initialStep={step} initialWorkspaceId={workspaceId} />);
    await settle();
  });
}
const reload = async (account?: string) => { act(() => root.unmount()); await openWritten(account); };
const type = (element: HTMLInputElement | HTMLTextAreaElement, value: string) => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')!.set!.call(element, value);
  element.dispatchEvent(new Event('input', { bubbles: true }));
};
// The Studio starts empty, so every test provides its own file the way a person would.
async function write(path: string, content: string) {
  await act(async () => { type(at('studio-new-file-path'), path); });
  await act(async () => { at('studio-new-file').click(); });
  await act(async () => { type(document.querySelector('textarea')!, content); });
}
async function openWritten(account?: string) {
  await open(account);
  await write('scripts/pipeline.py', 'print("actual")\n');
  await act(async () => { type(at('studio-run-objective-input'), '입력 확인'); });
}
const press = (id: string) => act(async () => { at(id).click(); await settle(); });
afterEach(() => { act(() => root?.unmount()); container.remove(); vi.restoreAllMocks(); });

it('starts with no file, sends only what the person wrote or opened, and cannot start without one', async () => {
  await open();
  expect(at('studio-no-files')).not.toBeNull();
  expect(document.querySelector('textarea')).toBeNull();
  expect(at('studio-run-prepare-button').disabled).toBe(true);
  await act(async () => { type(at('studio-new-file-path'), '../outside.py'); });
  await act(async () => { at('studio-new-file').click(); });
  expect(at('studio-file-error').textContent).toContain('유효하지 않은');
  await write('main.py', 'print(1)\n');
  await act(async () => { type(at('studio-run-objective-input'), '입력 확인'); });
  const chosen = at('studio-open-file');
  const choose = async (file: File) => {
    Object.defineProperty(chosen, 'files', { configurable: true, value: [file] });
    await act(async () => { chosen.dispatchEvent(new Event('change', { bubbles: true })); await settle(); });
  };
  await choose(new File([new Uint8Array([0xff, 0xfe, 0x00])], 'image.bin'));
  expect(at('studio-file-error').textContent).toContain('image.bin');
  await choose(new File(['{"rows": 3}'], 'data.json'));
  expect(at('studio-file-error')).toBeNull();
  await choose(new File(['other'], 'main.py'));
  expect(at('studio-file-error').textContent).toContain('이미 있습니다');
  const main = [...document.querySelectorAll('button')].find((item) => item.textContent === '📄 main.py')!;
  await act(async () => { main.click(); });
  await press('studio-run-prepare-button');
  const { snapshotBase64, workload } = posts[1].body;
  const sent = JSON.parse(atob(snapshotBase64)).files.map((file: any) => [file.path, atob(file.dataBase64)]);
  expect(sent).toEqual([['data.json', '{"rows": 3}'], ['main.py', 'print(1)\n']]);
  expect(workload.command.at(-1)).toBe('main.py');
});

it('offers and sends only sizes the server profile accepts', async () => {
  await open(undefined, 2);
  const values = (id: string) => [...at(id).options].map((option: any) => Number(option.value));
  expect(values('studio-cpu-size')).toEqual([0.25, 0.5, 1]);
  expect(values('studio-memory-size')).toEqual([0.125, 0.25, 0.5]);
  expect([at('studio-cpu-size').value, at('studio-memory-size').value]).toEqual(['1', '0.5']);
  act(() => root.unmount());
  await openWritten();
  await press('studio-run-prepare-button');
  expect(posts[1].body.workload.resources).toMatchObject({ cpuMillis: 1000, memoryBytes: 512 * 1024 ** 2 });
  expect(startSizes({ ...profile, maxCpuMillis: 100 } as any).cores).toEqual([0.1]);
});

it('leaves the Node decision to the server and runs the file the person wrote', async () => {
  await openWritten();
  await press('studio-run-prepare-button');
  expect(posts.map((post) => post.url.split('/').pop())).toEqual(['runs', 'prepare']);
  expect(posts[1].body.workload.command).toEqual(['/usr/local/bin/python3', 'scripts/pipeline.py']);
  expect(posts[1].body.targetNodeId).toBe(nodeId);
});

it('warns before the request when no allowed program can run the chosen file', async () => {
  await openWritten();
  await write('src/server.ts', 'console.log(1)\n');
  expect(at('studio-start-program-missing').textContent).toContain('python3');
  expect(at('studio-run-prepare-button').disabled).toBe(true);
  expect(programFor(['/bin/custom-tool'], 'a.bin')).toBe('/bin/custom-tool');
  expect(programFor(['/usr/bin/node', '/usr/bin/python3'], 'a.py')).toBe('/usr/bin/python3');
});

it('repeats a lost request after a reload, and stores only IDs and a hash', async () => {
  refuse = (url) => url.endsWith('/start/prepare') && new TypeError('connection lost');
  await openWritten();
  await press('studio-run-prepare-button');
  const [name] = stored();
  const record = JSON.parse(sessionStorage.getItem(name)!);
  expect(Object.keys(record).sort()).toEqual(['createKey', 'inputHash', 'prepareKey', 'startId', 'workloadId']);
  expect(record.inputHash).toMatch(/^[0-9a-f]{64}$/);
  expect(sessionStorage.getItem(name)).not.toMatch(/pipeline|actual/);
  refuse = undefined;
  await reload();
  await press('studio-run-prepare-button');
  expect([posts[2].key, posts[3].key]).toEqual([posts[0].key, posts[1].key]);
  expect(posts[3].body).toEqual(posts[1].body);
  expect(stored()).toEqual([]);
});

it('does not reuse the IDs for another account or a changed input, and logout removes them', async () => {
  refuse = () => new TypeError('connection lost');
  await openWritten();
  await press('studio-run-prepare-button');
  await reload('oidc:' + 'b'.repeat(64));
  await press('studio-run-prepare-button');
  expect(posts[1].key).not.toBe(posts[0].key);
  expect(stored()).toHaveLength(2);
  await reload();
  const objective = at('studio-run-objective-input');
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(objective, '다른 목적');
    objective.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await press('studio-run-prepare-button');
  expect(posts[2].key).not.toBe(posts[0].key);
  sessionStorage.setItem('unrelated', 'kept');
  performLogout();
  expect(stored()).toEqual([]);
  expect(sessionStorage.getItem('unrelated')).toBe('kept');
});

it('reads the readiness again on request and after a refusal, and names the operator command', async () => {
  answer = { canPrepare: false, blockedBy: ['node_not_in_project'], operatorCommand: 'provision_project_execution' };
  await openWritten();
  expect(at('studio-start-operator-command').textContent).toContain('provision_project_execution');
  expect(at('studio-run-prepare-button').disabled).toBe(true);
  answer = {};
  await press('studio-start-readiness-refresh');
  expect(at('studio-start-operator-command')).toBeNull();
  expect(at('studio-run-prepare-button').disabled).toBe(false);
  refuse = () => {
    answer = { canPrepare: false, blockedBy: ['node_draining'] };
    return new client.ApiError({ status: 409, code: 'NODE-0001', title: 'refused', detail: 'refused' } as any);
  };
  await press('studio-run-prepare-button');
  expect(at('studio-start-readiness-blocked').textContent).toContain('node_draining');
});

it('shows the server sentence when a project has no resource ceiling', () => {
  const detail = 'Project resource ceilings are not set; an operator sets them with provision_project_execution';
  expect(modelRunRefusal({ problem: { status: 403, code: 'RES-0008', title: '', detail } }, 'prepare').detail).toBe(`[403 RES-0008] ${detail}`);
  expect(modelRunRefusal({ problem: { status: 403, code: 'AUTH-0030', title: '', detail: 'no' } }, 'prepare').title).toContain('권한이 없습니다');
});

it('only enables a PTY with a renewable server grant and repeats the same terminal after a reload', async () => {
  answer = { profile: { ...profile, terminalAvailable: false, terminalBlockedBy: ['renewable_required'] } };
  await openWritten();
  expect(at('studio-start-terminal').disabled).toBe(true);
  expect(at('studio-terminal-reason').textContent).toContain('갱신');
  answer = { profile: { ...profile, renewable: true, terminalAvailable: true, terminalBlockedBy: [] } };
  await reload();
  refuse = (url) => url.endsWith('/start/prepare') && new TypeError('connection lost');
  await press('studio-start-terminal');
  await press('studio-run-prepare-button');
  const body = posts[1].body;
  expect(body.workload.terminal.sessionId).toEqual(body.startId);
  await reload();
  await press('studio-start-terminal');
  await press('studio-run-prepare-button');
  expect(posts[3].body).toEqual(body);
  await reload();
  await press('studio-run-prepare-button');
  expect(posts[5].body.startId).not.toEqual(body.startId);
  expect(posts[5].body.workload.terminal).toBeUndefined();
});
