// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AdminSecurityConsole } from '../src/features/admin/AdminSecurityConsole';
import { isContainmentApproval, isValidContainmentResult, isValidContainmentView } from '../src/shared/api/containment';
import { observedNode } from '../src/shared/api/nodeObservation';
import type { NodeItem } from '../src/contracts/types';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const NODE = 'nod_01ARZ3NDEKTSV4RRFFQ69G5FAV';
const APPROVAL = '11111111-2222-4333-8444-555555555555';
const REQUEST = 'c0000000-0000-4000-8000-000000000001';
const DIGEST = 'd'.repeat(64);
const NONCE = 'e'.repeat(64);
const CERTIFICATE = 'a'.repeat(64);
const LIST = '/v1/operations/containment-approvals';
const PATH = `${LIST}/${APPROVAL}`;
const SOURCE = `GET /v1/nodes/${NODE}/quarantine-source`;
const ASKER = `oidc:${'7'.repeat(64)}`;
const nodes = [{
  id: NODE, hostname: 'worker-1', os: 'linux', status: 'online', cpuCores: 1, cpuUsagePercent: 0,
  memoryTotalBytes: 1, memoryUsedBytes: 0, gpuCount: 0, storageTotalBytes: 1, storageUsedBytes: 0, heartbeatAt: '',
}] as NodeItem[];

const view = (over: object = {}) => ({
  nodeId: null, version: 3, killSwitchActive: false, nodeStatus: null,
  activeLeases: 0, pendingDeliveries: 0, unsettledRuns: 0, settled: true, ...over,
});
const nodeView = (over: object = {}) => view({ nodeId: NODE, version: 7, nodeStatus: 'online', ...over });
const approval = (over: object = {}) => ({
  approvalId: APPROVAL, operation: 'kill', nodeId: null, expectedVersion: 3, gateVersion: 3,
  reasonCode: 'maintenance', contentDigest: DIGEST, status: 'pending',
  expiresAt: new Date(Date.now() + 240_000).toISOString(), requiredApprovals: 2, ...over,
});
const problem = (status: number, code: string, detail: string) => ({
  status, body: {
    type: 'about:blank', title: 'Request rejected', status, code, category: code.split('-')[0], detail,
    retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null,
  },
});

type Reply = { status: number; body: unknown } | Error;
type Route = Reply | ((body: any, headers: Headers) => Reply);

describe('운영 조작 2인 승인', () => {
  let container: HTMLDivElement;
  let root: Root;
  let routes: Record<string, Route>;
  let sent: Array<{ route: string; body: any; key: string | null }>;

  beforeEach(() => {
    container = document.body.appendChild(document.createElement('div'));
    root = createRoot(container);
    sent = [];
    routes = {
      'GET /v1/operations/kill-switch': { status: 200, body: view() },
      [`GET /v1/nodes/${NODE}/control`]: { status: 200, body: nodeView() },
      [`GET ${LIST}`]: { status: 200, body: { items: [], truncated: false } },
      [SOURCE]: { status: 200, body: {
        nodeId: NODE, mode: 'quarantine-before-revoke', certificate: CERTIFICATE, channelVersion: 2,
      } },
    };
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const route = `${init?.method ?? 'GET'} ${String(input)}`;
      const headers = new Headers(init?.headers);
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      if (init?.method === 'POST') sent.push({ route, body, key: headers.get('Idempotency-Key') });
      const found = routes[route];
      if (!found) throw new Error(`unexpected request ${route}`);
      const reply = typeof found === 'function' ? found(body, headers) : found;
      if (reply instanceof Error) throw reply;
      return new Response(JSON.stringify(reply.body), { status: reply.status, headers: { 'Content-Type': 'application/json' } });
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  const at = <T extends HTMLElement = HTMLElement>(id: string) => container.querySelector<T>(`[data-testid="${id}"]`);
  const text = (id: string) => at(id)?.textContent ?? '';
  const mount = () => act(async () => {
    root.render(<AdminSecurityConsole nodes={nodes} currentUser={{ id: 'subject-1', name: 'Operator', role: 'admin' }} />);
  });
  const click = async (id: string) => {
    const button = at<HTMLButtonElement>(id);
    expect(button, id).not.toBeNull();
    expect(button!.disabled, `${id} disabled`).toBe(false);
    await act(async () => { button!.click(); });
  };
  const fill = (id: string, value: string) => act(async () => {
    const element = at<HTMLInputElement | HTMLSelectElement>(id)!;
    const prototype = element instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(prototype, 'value')!.set!.call(element, value);
    element.dispatchEvent(new Event(element instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
  });
  const load = async () => { await fill('containment-lookup-id', APPROVAL); await click('containment-lookup'); };
  const openNodes = () => act(async () => {
    Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('노드 Drain 통제'))!.click();
  });
  const posts = (suffix: string) => sent.filter((item) => item.route.endsWith(suffix));

  it('현재 버전으로 승인을 요청하고, 요청한 사람에게는 승인 단추를 주지 않는다', async () => {
    routes['POST /v1/operations/containment-approvals'] = { status: 201, body: approval() };
    await mount();
    await click('containment-propose');
    expect(sent).toHaveLength(1);
    expect(sent[0].body).toEqual({ operation: 'kill', nodeId: null, expectedVersion: 3, reasonCode: 'maintenance' });
    expect(sent[0].key).toMatch(/^containment_request_[0-9a-f]{32}$/);
    expect(text('containment-approval-id')).toBe(APPROVAL);
    expect(text('containment-own-request')).toContain('직접 승인할 수 없습니다');
    expect(at('containment-challenge')).toBeNull();
    expect(at('containment-execute')).toBeNull();
  });

  it('승인 요청을 서버가 거절하면 서버의 코드와 이유를 그대로 보여 준다', async () => {
    routes['POST /v1/operations/containment-approvals'] = problem(403, 'AUTH-0062', 'Current operator permission required');
    await mount();
    await click('containment-propose');
    expect(text('containment-error')).toBe('[AUTH-0062 (403)] Current operator permission required');
    expect(at('containment-review')).toBeNull();
  });

  it('응답을 잃은 승인 요청은 같은 번호로 다시 보내고, 사유가 바뀌면 새 번호를 쓴다', async () => {
    routes['POST /v1/operations/containment-approvals'] = new TypeError('network lost');
    await mount();
    await click('containment-propose');
    await click('containment-propose');
    await fill('containment-reason', 'incident');
    await click('containment-propose');
    expect(sent[1].key).toBe(sent[0].key);
    expect(sent[2].key).not.toBe(sent[0].key);
  });

  it('다른 사람은 대상·영향·만료를 보고 확인한 뒤 보이는 내용 그대로 승인한다', async () => {
    routes[`GET ${PATH}`] = { status: 200, body: approval({ operation: 'drain', nodeId: NODE, expectedVersion: 7 }) };
    routes[`GET /v1/nodes/${NODE}/control`] = { status: 200, body: nodeView({ activeLeases: 2, settled: false }) };
    routes[`POST ${PATH}/challenge`] = { status: 200, body: { nonce: NONCE, contentDigest: DIGEST } };
    routes[`POST ${PATH}/decision`] = routes[`GET ${PATH}`];
    await mount();
    await load();
    expect(text('containment-target')).toContain('worker-1');
    expect(text('containment-review')).toContain('새 작업을 배정하지 않고');
    expect(text('containment-current-work')).toContain('자원 점유 2건');
    expect(text('containment-expiry')).toContain('남음');
    expect(at('containment-approve')).toBeNull();
    await click('containment-challenge');
    await click('containment-approve');
    expect(posts('/decision')[0].body).toEqual({ decision: 'approve', contentDigest: DIGEST, nonce: NONCE });
    expect(text('containment-decided')).toContain('다른 한 명의 승인이 더 필요합니다');
    expect(at('containment-execute')).toBeNull();
  });

  it('자기 요청을 승인하려 하면 서버의 거절 이유를 그대로 보여 주고 결정을 막는다', async () => {
    routes[`GET ${PATH}`] = { status: 200, body: approval() };
    routes[`POST ${PATH}/challenge`] = problem(403, 'AUTH-0063', 'A distinct current approver is required');
    await mount();
    await load();
    await click('containment-challenge');
    expect(text('containment-error')).toBe('[AUTH-0063 (403)] A distinct current approver is required');
    expect(at('containment-approve')).toBeNull();
  });

  it('확인 응답의 내용이 화면과 다르면 결정하지 못한다', async () => {
    routes[`GET ${PATH}`] = { status: 200, body: approval() };
    routes[`POST ${PATH}/challenge`] = { status: 200, body: { nonce: NONCE, contentDigest: 'f'.repeat(64) } };
    await mount();
    await load();
    await click('containment-challenge');
    expect(text('containment-error')).toContain('화면에 보이는 내용과 서버의 승인 내용이 다릅니다');
    expect(at('containment-approve')).toBeNull();
  });

  it('승인된 비상 정지를 승인 내용 그대로 실행하고, 접수와 완료를 구분한다', async () => {
    vi.useFakeTimers();
    routes[`GET ${PATH}`] = { status: 200, body: approval({ status: 'approved' }) };
    routes['POST /v1/operations/kill-switch'] = { status: 202, body: {
      requestId: REQUEST, operation: 'kill', approvalId: APPROVAL,
      control: view({ version: 4, killSwitchActive: true, unsettledRuns: 1, settled: false }),
    } };
    await mount();
    await load();
    await click('containment-execute');
    expect(posts('/kill-switch')[0]).toEqual({
      route: 'POST /v1/operations/kill-switch', key: `containment_use_${APPROVAL}`,
      body: { expectedVersion: 3, reasonCode: 'maintenance', approvalId: APPROVAL },
    });
    expect(at('containment-progress')?.dataset.state).toBe('accepted');
    expect(text('containment-progress')).toContain('아직 끝나지 않았습니다');
    expect(text('backend-kill-switch-status')).toContain('ACTIVE (v4)');
    expect(at('containment-execute')).toBeNull();

    routes['GET /v1/operations/kill-switch'] = { status: 200, body: view({ version: 4, killSwitchActive: true }) };
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(at('containment-progress')?.dataset.state).toBe('done');
    expect(text('containment-progress')).toContain('기기의 실제 정지까지 확인한 것은 아닙니다');
  });

  it.each([
    ['대상 버전', { control: { version: 8 } }, '대상 상태가 바뀌었습니다'],
    ['비상 정지 버전', { gate: { version: 4 } }, '비상 정지 상태가 바뀌었습니다'],
  ])('승인 뒤 %s이 달라지면 실행하지 못한다', async (_name, change, message) => {
    const drain = approval({ operation: 'drain', nodeId: NODE, expectedVersion: 7, status: 'approved' });
    routes[`GET ${PATH}`] = { status: 200, body: drain };
    await mount();
    await load();
    expect(at('containment-execute')).not.toBeNull();
    const { control, gate } = change as { control?: object; gate?: object };
    if (control) routes[`GET /v1/nodes/${NODE}/control`] = { status: 200, body: nodeView(control) };
    if (gate) routes['GET /v1/operations/kill-switch'] = { status: 200, body: view(gate) };
    await click('containment-execute');
    expect(sent).toHaveLength(0);
    expect(text('containment-unusable')).toContain(message);
    expect(at('containment-execute')).toBeNull();
  });

  it('승인 내용이 화면과 달라졌거나 상태를 읽지 못하면 실행 요청을 보내지 않는다', async () => {
    const original = approval({ status: 'approved' });
    routes[`GET ${PATH}`] = { status: 200, body: original };
    await mount();
    await load();
    routes[`GET ${PATH}`] = { status: 200, body: { ...original, reasonCode: 'incident', contentDigest: 'f'.repeat(64) } };
    await click('containment-execute');
    expect(text('containment-error')).toContain('달라졌습니다');
    routes[`GET ${PATH}`] = { status: 200, body: original };
    routes['GET /v1/operations/kill-switch'] = problem(503, 'AUTH-0060', 'Tenant containment control unavailable');
    await click('containment-execute');
    expect(sent).toHaveLength(0);
    expect(at('containment-execute')).toBeNull();
  });

  it.each([
    ['rejected', {}, '거절된 승인'],
    ['consumed', {}, '이미 한 번 사용된 승인'],
    ['approved', { expiresAt: '2020-01-01T00:00:00+00:00' }, '유효 시간이 지났습니다'],
  ])('%s 승인은 쓸 수 없는 이유를 말하고 실행 단추를 주지 않는다', async (status, over, message) => {
    routes[`GET ${PATH}`] = { status: 200, body: approval({ status, ...over }) };
    await mount();
    await load();
    expect(text('containment-unusable')).toContain(message);
    expect(at('containment-execute')).toBeNull();
    expect(at('containment-challenge')).toBeNull();
  });

  it('실행 응답을 잃으면 같은 요청으로 결과만 다시 확인한다', async () => {
    routes[`GET ${PATH}`] = { status: 200, body: approval({ status: 'approved' }) };
    routes['POST /v1/operations/kill-switch'] = new TypeError('network lost');
    await mount();
    await load();
    await click('containment-execute');
    expect(text('containment-execute')).toContain('결과 다시 확인');
    expect(at('containment-progress')).toBeNull();
    routes['POST /v1/operations/kill-switch'] = { status: 202, body: {
      requestId: REQUEST, operation: 'kill', approvalId: APPROVAL, control: view({ version: 4, killSwitchActive: true }),
    } };
    await click('containment-execute');
    expect(sent[1]).toEqual(sent[0]);
    expect(at('containment-progress')?.dataset.state).toBe('done');
  });

  it('비우기 접수(202)를 오류로 표시하지 않고 접수로 표시하며, 끝나면 목록도 완료로 바뀐다', async () => {
    vi.useFakeTimers();
    routes[`POST /v1/nodes/${NODE}/drain`] = { status: 202, body: {
      requestId: REQUEST, operation: 'drain', approvalId: APPROVAL,
      control: nodeView({ version: 8, nodeStatus: 'draining', activeLeases: 1, settled: false }),
    } };
    await mount();
    await openNodes();
    await fill('drain-approval-id-input', APPROVAL);
    await click(`drain-node-btn-${NODE}`);
    expect(at('admin-drain-error-banner')).toBeNull();
    expect(at('containment-progress')?.dataset.state).toBe('accepted');
    expect(text(`node-control-state-${NODE}`)).toBe('비우는 중 (남은 작업 있음)');
    routes[`GET /v1/nodes/${NODE}/control`] = { status: 200, body: nodeView({ version: 8, nodeStatus: 'draining' }) };
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(at('containment-progress')?.dataset.state).toBe('done');
    expect(text(`node-control-state-${NODE}`)).toBe('비우기 완료 (남은 작업 없음)');
  });

  it('직접 넣은 승인 번호가 이 화면에서 읽은 승인과 다른 조작이면 보내지 않는다', async () => {
    routes[`GET ${PATH}`] = { status: 200, body: approval({ status: 'approved' }) };
    await mount();
    await load();
    await openNodes();
    await fill('drain-approval-id-input', APPROVAL);
    await click(`drain-node-btn-${NODE}`);
    expect(text('admin-drain-error-banner')).toContain('승인받은 조작과 다릅니다');
    expect(sent).toHaveLength(0);
  });

  it('기기 격리의 뜻과 푸는 방법을 설명하고, 근거를 갖춘 격리 승인을 요청·실행한다', async () => {
    const quarantine = {
      mode: 'quarantine-before-revoke', certificate: CERTIFICATE, channelVersion: 2,
      stoppedInterval: 'after-container-stop-without-floor',
    };
    const fixed = approval({ operation: 'quarantine', nodeId: NODE, expectedVersion: 7, quarantine });
    routes['POST /v1/operations/containment-approvals'] = { status: 201, body: fixed };
    await mount();
    expect(text('quarantine-explanation')).toBe('');
    await openNodes();
    expect(text('quarantine-explanation')).toContain('재개 승인을 새로 받아야');
    await click(`request-quarantine-btn-${NODE}`);
    expect(text('containment-impact')).toContain('믿을 수 없는 상태');
    expect(text('quarantine-guide')).toContain('푸는 방법');
    expect(text('quarantine-certificate')).toBe(CERTIFICATE);
    expect(text('quarantine-channel-version')).toBe('2');
    // 미리 골라 둔 값이 없다. 사람이 고르기 전에는 요청하지 못한다.
    expect(at<HTMLSelectElement>('quarantine-interval')!.value).toBe('');
    expect(at<HTMLButtonElement>('containment-propose')!.disabled).toBe(true);
    await fill('quarantine-interval', 'after-container-stop-without-floor');
    await click('containment-propose');
    expect(sent[0].body).toEqual({ operation: 'quarantine', nodeId: NODE, expectedVersion: 7, reasonCode: 'maintenance', quarantine });

    routes[`GET ${PATH}`] = { status: 200, body: { ...fixed, status: 'approved' } };
    routes[`POST /v1/nodes/${NODE}/quarantine`] = { status: 202, body: {
      requestId: REQUEST, operation: 'quarantine', approvalId: APPROVAL,
      control: nodeView({ version: 8, nodeStatus: 'quarantined' }),
      quarantineReceipt: {
        receiptId: REQUEST, recordedAt: '2026-12-31T00:00:00+00:00', approvalDigest: DIGEST,
        previousStatus: 'online', nodeId: NODE, reasonCode: 'maintenance', evidence: quarantine,
      },
    } };
    await load();
    await click('containment-execute');
    expect(posts('/quarantine')[0].body).toEqual({ expectedVersion: 7, reasonCode: 'maintenance', approvalId: APPROVAL, quarantine });
    expect(text('quarantine-receipt')).toContain(REQUEST);
  });

  it.each([
    ['no-renewal-in-progress', '멈췄다는 뜻은 아님'],
    ['stop-not-confirmed', '멈춤을 확인하지 못함'],
  ])('멈춤을 말하지 않는 값(%s)도 바로 격리되고, 승인자와 접수 기록에 멈춘 것처럼 보이지 않는다', async (stoppedInterval, shownAs) => {
    const quarantine = { mode: 'quarantine-before-revoke', certificate: CERTIFICATE, channelVersion: 2, stoppedInterval };
    const fixed = approval({ operation: 'quarantine', nodeId: NODE, expectedVersion: 7, quarantine });
    routes[`POST ${LIST}`] = { status: 201, body: fixed };
    await mount();
    await openNodes();
    await click(`request-quarantine-btn-${NODE}`);
    expect(text('quarantine-interval-note')).toContain('바로 요청하세요');
    await fill('quarantine-interval', stoppedInterval);
    await click('containment-propose');
    expect(sent[0].body.quarantine).toEqual(quarantine);
    expect(at('containment-stop')!.dataset.value).toBe(stoppedInterval);
    expect(text('containment-stop')).toContain(shownAs);
    expect(text('containment-stop')).not.toContain('멈춘 뒤');

    routes[`GET ${PATH}`] = { status: 200, body: { ...fixed, status: 'approved' } };
    routes[`POST /v1/nodes/${NODE}/quarantine`] = { status: 202, body: {
      requestId: REQUEST, operation: 'quarantine', approvalId: APPROVAL,
      control: nodeView({ version: 8, nodeStatus: 'quarantined' }),
      quarantineReceipt: {
        receiptId: REQUEST, recordedAt: '2026-12-31T00:00:00+00:00', approvalDigest: DIGEST,
        previousStatus: 'online', nodeId: NODE, reasonCode: 'maintenance', evidence: quarantine,
      },
    } };
    await load();
    await click('containment-execute');
    expect(posts('/quarantine')[0].body.quarantine).toEqual(quarantine);
    expect(text('quarantine-receipt')).toContain(shownAs);
  });

  it('조작을 바꾸면 고른 멈춤 값이 남지 않는다', async () => {
    await mount();
    await fill('containment-operation', 'quarantine');
    await fill('containment-node', NODE);
    await fill('quarantine-interval', 'after-container-stop-without-floor');
    await fill('containment-operation', 'drain');
    await fill('containment-operation', 'quarantine');
    expect(at<HTMLSelectElement>('quarantine-interval')!.value).toBe('');
    expect(at<HTMLButtonElement>('containment-propose')!.disabled).toBe(true);
  });

  it('격리에 필요한 값을 서버 기록에서 읽어 그대로 보내고, 읽지 못하면 요청하지 못한다', async () => {
    const revokedAt = '2026-12-30T01:02:03.456789+00:00';
    const facts = { mode: 'already-revoked', certificate: CERTIFICATE, channelVersion: 3, revokedAt };
    routes[SOURCE] = { status: 200, body: { nodeId: NODE, ...facts } };
    routes[`POST ${LIST}`] = problem(409, 'AUTH-0063', 'Quarantine evidence differs from the current channel');
    await mount();
    await fill('containment-operation', 'quarantine');
    expect(at<HTMLButtonElement>('containment-propose')!.disabled).toBe(true);
    await fill('containment-node', NODE);
    expect(at('quarantine-source')!.dataset.mode).toBe('already-revoked');
    expect(at('quarantine-revoked-at')).not.toBeNull();
    expect(text('containment-node-report')).toContain('아직 상태를 보고한 적이 없음');

    // The record moved on: the server refuses the old values and the screen shows the new ones.
    routes[SOURCE] = { status: 200, body: { nodeId: NODE, mode: 'quarantine-before-revoke', certificate: 'b'.repeat(64), channelVersion: 4 } };
    await fill('quarantine-interval', 'stop-not-confirmed');
    await click('containment-propose');
    expect(sent[0].body.quarantine).toEqual({ ...facts, stoppedInterval: 'stop-not-confirmed' });
    expect(text('containment-error')).toContain('[AUTH-0063 (409)]');
    expect(text('quarantine-channel-version')).toBe('4');
    expect(text('quarantine-certificate')).toBe('b'.repeat(64));

    for (const reply of [
      problem(403, 'AUTH-0062', 'Current operator permission required'),
      { status: 200, body: { nodeId: 'nod_01ARZ3NDEKTSV4RRFFQ69G5FAW', ...facts } },
      { status: 200, body: { nodeId: NODE, ...facts, revokedAt: undefined } },
    ]) {
      routes[SOURCE] = reply;
      await click('quarantine-source-reload');
      expect(at('quarantine-source')).toBeNull();
      expect(text('quarantine-source-state')).toContain('격리를 요청할 수 없습니다');
      expect(at<HTMLButtonElement>('containment-propose')!.disabled).toBe(true);
    }
    expect(text('quarantine-source-state')).toContain('형식이 계약과 다릅니다');
  });

  it('승인할 사람은 대기 목록에서 요청자와 승인 수를 보고 열며, 번호를 전달받지 않는다', async () => {
    const waiting = approval({ requestedBy: ASKER, currentApprovals: 1 });
    routes[`GET ${LIST}`] = { status: 200, body: { items: [waiting], truncated: false } };
    routes[`GET ${PATH}`] = { status: 200, body: waiting };
    await mount();
    expect(text(`containment-waiting-${APPROVAL}`)).toContain('사용자 (77777777…)');
    expect(text(`containment-waiting-${APPROVAL}`)).toContain('승인 1/2명');
    await click(`containment-open-${APPROVAL}`);
    expect(text('containment-requester')).toBe('사용자 (77777777…)');
    expect(text('containment-status')).toContain('승인 1/2명');
    expect(at('containment-challenge')).not.toBeNull();
  });

  it('다시 로그인해도 내가 요청한 승인이면 내 요청으로 알고 승인 단추를 주지 않는다', async () => {
    const mine = approval({ requestedBy: 'subject-1', currentApprovals: 0 });
    routes[`GET ${LIST}`] = { status: 200, body: { items: [mine], truncated: true } };
    routes[`GET ${PATH}`] = { status: 200, body: mine };
    await mount();
    expect(container.textContent).toContain('먼저 만료되는 200건만 보입니다');
    await click(`containment-open-${APPROVAL}`);
    expect(text('containment-requester')).toBe('나');
    expect(at('containment-own-request')).not.toBeNull();
    expect(at('containment-challenge')).toBeNull();
  });

  it('승인 권한이 없으면 목록을 비었다고 하지 않고, 잘못된 목록은 보이지 않는다', async () => {
    routes[`GET ${LIST}`] = problem(403, 'AUTH-0062', 'Current operator permission required');
    await mount();
    expect(text('containment-waiting-error')).toContain('승인 권한이 있는 사람만');
    expect(at('containment-waiting-empty')).toBeNull();
    routes[`GET ${LIST}`] = { status: 200, body: { items: [approval()], truncated: false } };
    await click('containment-waiting-reload');
    expect(text('containment-waiting-error')).toContain('형식이 계약과 다릅니다');
    routes[`GET ${LIST}`] = { status: 200, body: { items: [], truncated: false } };
    await click('containment-waiting-reload');
    expect(at('containment-waiting-error')).toBeNull();
    expect(at('containment-waiting-empty')).not.toBeNull();
  });

  it('서버 목록이 격리됨으로 알려 준 기기를 확인 불가로 바꾸지 않는다', async () => {
    expect(observedNode({ nodeId: NODE, status: 'quarantined' }).status).toBe('quarantined');
    expect(observedNode({ nodeId: NODE, status: 'quarantined' }).schedulable).toBe(false);
    expect(observedNode({ nodeId: NODE, status: 'something-new' }).status).toBe('unknown');
    await act(async () => {
      root.render(<AdminSecurityConsole nodes={[{ ...nodes[0], status: 'quarantined' }]} currentUser={{ id: 'subject-1', name: 'Operator', role: 'admin' }} />);
    });
    await openNodes();
    expect(text(`node-control-state-${NODE}`)).toBe('격리됨 (새 작업 차단)');
  });

  it('계약 검사는 두 서버 판의 응답만 받고 모순된 응답은 거부한다', () => {
    expect(isContainmentApproval(approval())).toBe(true);
    expect(isContainmentApproval({ ...approval(), requesterId: 'x' })).toBe(false);
    expect(isContainmentApproval(approval({ requestedBy: '', currentApprovals: 0 }))).toBe(false);
    expect(isContainmentApproval(approval({ requestedBy: ASKER, currentApprovals: 3 }))).toBe(false);
    expect(isContainmentApproval(approval({ nodeId: NODE }))).toBe(false);
    expect(isContainmentApproval(approval({ operation: 'quarantine', nodeId: NODE }))).toBe(false);
    expect(isValidContainmentView(nodeView({ channelDisabled: true }))).toBe(true);
    expect(isValidContainmentView(nodeView({ channelDisabled: 'yes' }))).toBe(false);
    const result = { requestId: REQUEST, operation: 'quarantine', approvalId: APPROVAL, control: nodeView({ nodeStatus: 'quarantined' }) };
    expect(isValidContainmentResult(result, 'quarantine', APPROVAL, NODE)).toBe(false);
  });
});
