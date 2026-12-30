/** @vitest-environment happy-dom */
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { performLogout } from '../src/features/auth/session';
import { DeveloperStudio } from '../src/features/studio/DeveloperStudio';
import * as client from '../src/shared/api/client';
import { formatModelRetryProblem } from '../src/shared/api/modelRetry';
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
const reload = async (account?: string) => { act(() => root.unmount()); await open(account); };
const press = (id: string) => act(async () => { at(id).click(); await settle(); });
afterEach(() => { act(() => root?.unmount()); container.remove(); vi.restoreAllMocks(); });

it('offers and sends only sizes the server profile accepts', async () => {
  await open(undefined, 2);
  const values = (id: string) => [...at(id).options].map((option: any) => Number(option.value));
  expect(values('studio-cpu-size')).toEqual([0.25, 0.5, 1]);
  expect(values('studio-memory-size')).toEqual([0.125, 0.25, 0.5]);
  expect([at('studio-cpu-size').value, at('studio-memory-size').value]).toEqual(['1', '0.5']);
  act(() => root.unmount());
  await open();
  await press('studio-run-prepare-button');
  expect(posts[1].body.workload.resources).toMatchObject({ cpuMillis: 1000, memoryBytes: 512 * 1024 ** 2 });
  expect(startSizes({ ...profile, maxCpuMillis: 100 } as any).cores).toEqual([0.1]);
});

it('leaves the Node decision to the server and starts with a runnable file', async () => {
  await open();
  await press('studio-run-prepare-button');
  expect(posts.map((post) => post.url.split('/').pop())).toEqual(['runs', 'prepare']);
  expect(posts[1].body.workload.command).toEqual(['/usr/local/bin/python3', 'scripts/pipeline.py']);
  expect(posts[1].body.targetNodeId).toBe(nodeId);
});

it('warns before the request when no allowed program can run the chosen file', async () => {
  await open();
  const tab = [...document.querySelectorAll('button')].find((item) => item.textContent === '📄 server.ts')!;
  await act(async () => { tab.click(); });
  expect(at('studio-start-program-missing').textContent).toContain('python3');
  expect(at('studio-run-prepare-button').disabled).toBe(true);
  expect(programFor(['/bin/custom-tool'], 'a.bin')).toBe('/bin/custom-tool');
  expect(programFor(['/usr/bin/node', '/usr/bin/python3'], 'a.py')).toBe('/usr/bin/python3');
});

it('repeats a lost request after a reload, and stores only IDs and a hash', async () => {
  refuse = (url) => url.endsWith('/start/prepare') && new TypeError('connection lost');
  await open();
  await press('studio-run-prepare-button');
  const [name] = stored();
  const record = JSON.parse(sessionStorage.getItem(name)!);
  expect(Object.keys(record).sort()).toEqual(['createKey', 'inputHash', 'prepareKey', 'startId', 'workloadId']);
  expect(record.inputHash).toMatch(/^[0-9a-f]{64}$/);
  expect(sessionStorage.getItem(name)).not.toMatch(/PACS|pipeline|import/);
  refuse = undefined;
  await reload();
  await press('studio-run-prepare-button');
  expect([posts[2].key, posts[3].key]).toEqual([posts[0].key, posts[1].key]);
  expect(posts[3].body).toEqual(posts[1].body);
  expect(stored()).toEqual([]);
});

it('does not reuse the IDs for another account or a changed input, and logout removes them', async () => {
  refuse = () => new TypeError('connection lost');
  await open();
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
  await open();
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
  expect(formatModelRetryProblem({ status: 403, code: 'RES-0008', title: '', detail } as any, projectId)).toBe(detail);
  expect(formatModelRetryProblem({ status: 403, code: 'AUTH-0030', title: '', detail: 'no' } as any, projectId)).toContain('권한 거부');
});

it('only enables a PTY with a renewable server grant and repeats the same terminal after a reload', async () => {
  answer = { profile: { ...profile, terminalAvailable: false, terminalBlockedBy: ['renewable_required'] } };
  await open();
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
