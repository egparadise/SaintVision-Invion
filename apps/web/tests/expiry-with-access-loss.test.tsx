// @vitest-environment happy-dom
// Two rules meet here: an expired login keeps unsaved edits hidden for the same person, and lost access removes
// what was read. The app, its session and its requests are the real ones; only the network is answered here.
import { createHash } from 'node:crypto';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/app/App';
import * as session from '../src/features/auth/session';
import { clearDrafts } from '../src/features/editor/editorDrafts';
import { forgetEdits, hasSuspendedEdits } from '../src/features/editor/expiryDrafts';
import * as client from '../src/shared/api/client';
import * as projects from '../src/shared/api/projectObservation';
import * as observed from '../src/shared/api/runApprovalObservation';

const PROJECT = 'prj_01ARZ3NDEKTSV4RRFFQ69G5FAV';
const SHA = 'a'.repeat(64);
const hash = (text: string) => createHash('sha256').update(text).digest('hex');
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), {
  status, headers: { 'content-type': status < 400 ? 'application/json' : 'application/problem+json' } });
const refusal = (status: number) => json({
  type: 'about:blank', title: 'refused', status, code: status === 404 ? 'RES-0004' : status === 401 ? 'AUTH-0001' : 'AUTH-0030',
  category: status === 404 ? 'RES' : 'AUTH', detail: 'refused', retryable: false, traceId: '0'.repeat(32),
  causeRef: null, evidenceId: null }, status);
const file = { path: 'a.txt', sha256: hash('a1'), sizeBytes: 2, executable: false, dataBase64: btoa('a1') };
const runPart: Record<string, unknown> = {
  '/result': { source: 'execution-kernel', runId: 'run_1', projectId: PROJECT, state: 'succeeded', version: 1, attemptCount: 1,
    stateUpdatedAt: '2026-12-31T00:00:00Z', sealed: false, executionConfirmed: true, commandId: 'cmd', nodeId: 'nod', stopReceipt: null,
    evidence: null, completedAt: null, output: null, outputAbsentReason: null, resourceReleasePending: false, longRun: null },
  '/logs': { source: 'execution-kernel', runId: 'run_1', completedAt: null, stdout: 'printed before', stderr: '', redacted: false,
    truncated: false, absentReason: null },
  '/artifacts': { source: 'execution-kernel', runId: 'run_1', projectId: PROJECT, count: 1, verifiedCount: 1, completedAt: null,
    absentReason: null, nextCursor: null, artifacts: [{ path: 'before.txt', byteSize: 1, checksumSha256: SHA, evidenceId: null }] },
};

let host: HTMLDivElement;
let root: Root;
/** What the server answers to a read of this project: null while the person may read it. */
let lost: number | null;
let permission: () => Response;
let download: () => Promise<Response>;
let clock: number;
const at = <T extends HTMLElement>(id: string) => host.querySelector<T>(`[data-testid="${id}"]`);
const settle = () => act(async () => { await new Promise((go) => setTimeout(go, 30)); });
const press = async (element: HTMLElement | null | undefined) => { expect(element).toBeTruthy(); await act(async () => element!.click()); await settle(); };
const named = (label: string) => [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === label);
const type = (element: HTMLInputElement | HTMLTextAreaElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')!.set!.call(element, value);
  element.dispatchEvent(new Event('input', { bubbles: true }));
  element.dispatchEvent(new Event('change', { bubbles: true }));
});
const signedIn = (token: string) => ({
  token, user: { id: 'person', name: 'Person', role: 'r', tenantId: 'tenant' }, expiresAt: Math.floor(Date.now() / 1000) + 1800 }) as never;
const openRun = async () => { await press(named('Runs 실행')); await press(at('run-select-btn-run_1')); };
const openTab = (label: string) => press([...host.querySelectorAll('button')].find((b) => b.textContent?.includes(label)));
/** Ask for a file of the Run; its answer is whatever `download` gives. */
const askForFile = async () => {
  await openRun();
  await openTab('실시간 SSE 로그');
  expect(host.textContent).toContain('printed before');
  await openTab('산출물 (Artifacts)');
  await press(at('download-artifact-before.txt'));
};
const openEditor = async () => {
  await press(at('run-open-editor'));
  await type(host.querySelector<HTMLInputElement>('input[placeholder="비우면 현재 차수에서 복원"]')!, 'chk_1');
  await act(async () => host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
  await settle();
};
const buffer = () => at<HTMLTextAreaElement>('workspace-buffer');
/** The login runs out while a file of the Run is asked for, and the server answers that request with 401. */
const expire = async () => {
  download = async () => { clock += 3600_000; return refusal(401); };
  await askForFile();
  expect(host.textContent).toContain('이 탭에 저장 전 편집이 남아 있습니다');
  expect(host.textContent).not.toMatch(/mine|printed before/);
};
const signInAgain = () => press(named('조직 계정으로 로그인'));

beforeEach(async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  Object.assign(window, { __SAINTVISION_CONFIG__: { clientId: 'portal', issuer: 'https://login.example.test/realms/sample' } });
  lost = null;
  clock = 0;
  permission = () => json({ projectId: PROJECT, canRequest: true });
  download = async () => refusal(500);
  const now = Date.now.bind(Date);
  vi.spyOn(Date, 'now').mockImplementation(() => now() + clock);
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const path = String(input).split('?')[0]!;
    if (path.endsWith('/permission')) return permission();
    if (lost && path.includes(PROJECT)) return refusal(lost);
    if (path.endsWith('/checkouts/chk_1/files')) {
      return json({ projectId: PROJECT, runId: 'run_1', checkoutId: 'chk_1', revision: 1, sha256: SHA, readOnly: false,
        snapshot: { format: 'workspace-snapshot:1', workspaceId: 'wsp_1', files: [file] } });
    }
    if (path.includes('/artifacts/')) return download();
    const part = Object.keys(runPart).find((end) => path.endsWith(`/runs/run_1${end}`));
    return part ? json(runPart[part]) : path.includes('/runs/run_1/') ? refusal(503) : json({ items: [] });
  });
  vi.spyOn(session, 'hasLoginCallback').mockReturnValue(true);
  vi.spyOn(session, 'completeLogin').mockImplementation(async () => signedIn('first'));
  vi.spyOn(session, 'signInForDraft').mockImplementation(async () => signedIn('second'));
  vi.spyOn(projects, 'fetchProjects').mockResolvedValue([{ id: PROJECT, name: 'P', tenantId: 'tenant', createdAt: '2026-12-31T00:00:00Z' }] as never);
  vi.spyOn(projects, 'fetchProjectWorkspaces').mockResolvedValue([]);
  vi.spyOn(observed, 'fetchObservedRuns').mockResolvedValue([{ id: 'run_1', projectId: PROJECT, state: 'succeeded', version: 1, title: 'run',
    workspaceId: 'wsp_1', createdAt: '2026-12-31T00:00:00Z', updatedAt: '2026-12-31T00:00:00Z' }] as never);
  vi.spyOn(observed, 'fetchObservedApprovals').mockResolvedValue([]);
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  await act(async () => root.render(<App />));
  await settle();
  vi.mocked(session.hasLoginCallback).mockReturnValue(false); // The address is no longer the sign-in return.
  await openRun();
  await openEditor();
  await type(buffer()!, 'mine');
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  forgetEdits();
  clearDrafts();
  client.clearAuthToken();
  session.clearSessionExpiration();
  sessionStorage.clear();
  vi.restoreAllMocks();
  delete (window as { __SAINTVISION_CONFIG__?: unknown }).__SAINTVISION_CONFIG__;
});

describe('edits hidden by an expired login', () => {
  it('come back to the same person who may still edit, and a late 401 of the old login does not end the new one', async () => {
    let answerLate!: (response: Response) => void;
    download = () => new Promise((go) => { answerLate = go; });
    await askForFile();
    await act(async () => { clock += 3600_000; session.expireIfDue(); });
    await settle();
    await signInAgain();
    await act(async () => answerLate(refusal(401)));
    await settle();
    expect(client.getAuthToken()).toBe('second');
    await openRun();
    await openEditor();
    expect(buffer()!.value).toBe('mine');
  });

  it.each([
    ['403', () => refusal(403), 403],
    ['404', () => refusal(404), 404],
    ['read only', () => json({ projectId: PROJECT, canRequest: false }), null],
  ])('are removed when access was lost meanwhile: %s', async (_name, answer, reads) => {
    await expire();
    permission = answer;
    lost = reads;
    await signInAgain();
    expect(client.getAuthToken()).toBe('second');
    expect(hasSuspendedEdits()).toBe(false);
    expect(host.textContent).toContain('저장 전 편집을 버렸습니다');
    await openRun();
    if (reads) {
      expect(host.textContent).toContain(reads === 403 ? '볼 권한이 없습니다' : '이 실행을 찾을 수 없습니다');
      await openTab('실시간 SSE 로그');
      expect(host.textContent).not.toContain('printed before');
    }
    // Access given back later must not bring the removed text back.
    permission = () => json({ projectId: PROJECT, canRequest: true });
    lost = null;
    await openEditorAgain();
    expect(buffer()!.value).toBe('a1');
    expect(host.textContent).not.toContain('mine');
  });

  it('are removed when access is lost after the login but before the checkout is opened', async () => {
    await expire();
    await signInAgain();
    expect(hasSuspendedEdits()).toBe(false);
    await openRun();
    permission = () => refusal(403);
    await openEditor();
    expect(host.textContent).not.toContain('mine');
    permission = () => json({ projectId: PROJECT, canRequest: true });
    await openEditorAgain();
    expect(buffer()!.value).toBe('a1');
  });
});

async function openEditorAgain() {
  await openRun();
  await openEditor();
}
