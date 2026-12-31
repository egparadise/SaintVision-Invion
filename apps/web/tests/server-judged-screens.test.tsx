/** @vitest-environment happy-dom */
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DeveloperStudio } from '../src/features/studio/DeveloperStudio';
import { ApprovalReviewPanel } from '../src/features/approvals/ApprovalReviewPanel';
import { NodeDetail } from '../src/features/nodes/NodeDetail';
import { NodeList } from '../src/features/nodes/NodeList';
import { PlacementExplainView } from '../src/features/placement/PlacementExplainView';
import { ResourceTopologyGraph } from '../src/features/placement/ResourceTopologyGraph';
import { evaluatePlacement } from '../src/features/placement/placementEngine';
import { RunDetail } from '../src/features/runs/RunDetail';
import { nodePlacement, observedNode, placementStopReason } from '../src/shared/api/nodeObservation';
import * as review from '../src/shared/api/approvalReview';
import * as client from '../src/shared/api/client';
import type { ApprovalItem, NodeItem } from '../src/contracts/types';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
const ID = 'nod_0123456789ABCDEFGHJKMNPQRS';
const project = 'prj_0123456789ABCDEFGHJKMNPQRS';

/** What the server's list really carries: three fields, no metrics and no kill switch. */
const listed = observedNode({ nodeId: ID, status: 'online', lastHeartbeatAt: '2026-12-31T04:41:38Z' });
const node = (patch: Partial<NodeItem> = {}): NodeItem => ({ ...listed, ...patch });
const ready = node({ availabilityReason: 'ready', killSwitchEngaged: false });
const killed = node({ availabilityReason: 'ready', killSwitchEngaged: true });
const refused = node({ availabilityReason: 'quarantined', killSwitchEngaged: false });

let host: HTMLDivElement; let root: Root;
beforeEach(() => {
  host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
  vi.spyOn(client, 'apiClient').mockRejectedValue(new Error('not served'));
});
afterEach(() => { act(() => root.unmount()); host.remove(); vi.restoreAllMocks(); });
const show = (view: ReactNode) => act(async () => root.render(view));
const byId = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`);
const button = (label: string) => [...host.querySelectorAll('button')].find(b => b.textContent?.includes(label));

describe('what the server judged about a Node', () => {
  it('is ready, blocked or unknown, and a missing value is neither on nor off', () => {
    expect(nodePlacement(ready).state).toBe('ready');
    expect(nodePlacement(killed)).toEqual({ state: 'blocked', reason: expect.stringContaining('비상 정지가 켜져') });
    expect(nodePlacement(refused)).toEqual({ state: 'blocked', reason: '격리됨' });
    expect(listed.killSwitchEngaged).toBeUndefined();
    expect(nodePlacement(listed)).toEqual({ state: 'unknown', reason: '서버 판정을 확인하지 못함' });
    expect(nodePlacement(node({ availabilityReason: 'ready' }))).toEqual({ state: 'unknown', reason: '비상 정지 상태를 확인하지 못함' });
  });

  it('stops everybody only on a value the server sent', () => {
    expect(placementStopReason([ready], true)).toBeNull();
    expect(placementStopReason([listed], true)).toBeNull();
    expect(placementStopReason([], false)).toBeNull();
    expect(placementStopReason([], true)).toContain('쓸 수 있는 노드가 없습니다');
    expect(placementStopReason([killed], true)).toContain('비상 정지');
    expect(placementStopReason([refused], true)).toContain('격리됨');
    expect(placementStopReason([refused, listed], true)).toBeNull();
  });
});

describe('Studio step 2', () => {
  const open = (nodes: NodeItem[], nodesRead = true, chosen: string | null = null) => show(
    <DeveloperStudio project={{ id: project, name: 'P', createdAt: '' }} nodes={nodes} nodesRead={nodesRead} runs={[]} initialStep={2} initialNodeId={chosen} />);
  const next = () => button('다음: 코드 편집')!;

  it('goes on with a ready Node although its capacity was not reported', async () => {
    await open([ready]);
    expect(host.textContent).not.toMatch(/NaN|Kill Switch|관측 ?전용|배치 부적합/);
    expect(byId(`studio-node-placement-${ID}`)?.textContent).toContain('새 작업을 받을 수 있음');
    await act(async () => button('이 노드 선택')!.click());
    expect(next().disabled).toBe(false);
  });

  it.each([['the Node list alone', [listed], true], ['a list that was not read', [], false]] as const)(
    'does not block or claim anything on %s', async (_name, nodes, read) => {
      await open([...nodes], read);
      expect(host.textContent).not.toMatch(/NaN|Kill Switch|비상 정지가 켜져|새 작업을 받을 수 있음/);
      expect(byId('studio-placement-notice')?.textContent).toContain('서버가 고릅니다');
      expect(next().disabled).toBe(false);
      await act(async () => next().click());
      expect(host.textContent).toContain('(자동 배치)');
    });

  it.each([['the kill switch', [killed], '비상 정지가 켜져'], ['a refused Node', [refused], '격리됨'], ['no Node', [], '쓸 수 있는 노드가 없습니다']] as const)(
    'stays blocked with the reason on %s', async (_name, nodes, reason) => {
      await open([...nodes]);
      expect(next().disabled).toBe(true);
      expect(byId('studio-placement-notice')?.getAttribute('role')).toBe('alert');
      expect(byId('studio-placement-notice')?.textContent).toContain(reason);
    });

  it('does not carry a refused Node on as the target', async () => {
    await open([refused, node({ id: 'nod_other', availabilityReason: 'ready', killSwitchEngaged: false })], true, ID);
    await act(async () => next().click());
    expect(host.textContent).toContain('(자동 배치)');
  });
});

describe('placement, Node list and Node detail', () => {
  const need = { requiredCores: 1, requiredMemoryBytes: 1024 ** 3, requiresGpu: false };
  const explain = (n: NodeItem) => show(<><ResourceTopologyGraph nodes={[n]} selectedNodeId={null} />
    <PlacementExplainView explainResult={evaluatePlacement([n], need)} /></>);

  it('scores a Node whose values are all known', () => {
    const full = node({ os: 'linux', cpuCores: 8, cpuUsagePercent: 0, memoryTotalBytes: 8 * 1024 ** 3, memoryUsedBytes: 0, gpuCount: 0,
      availabilityReason: 'ready', killSwitchEngaged: false, schedulable: true, allocatableCores: 8, allocatableMemoryBytes: 8 * 1024 ** 3 });
    expect(evaluatePlacement([full], need).selectedNodeId).toBe(ID);
  });

  it('says it cannot compute, instead of rejecting, when values are missing', async () => {
    await explain(listed);
    expect(host.textContent).not.toMatch(/NaN|Kill Switch|탈락 \(REJECTED\)|전원 탈락|5개 노드/);
    expect(host.textContent).toContain('판정 못 함');
    expect(host.textContent).toContain('서버 판정을 확인하지 못함');
  });

  it('rejects a Node the server refused and counts the real Nodes', async () => {
    await explain(killed);
    expect(host.textContent).toContain('비상 Kill Switch 발동');
    expect(host.textContent).toContain('노드 1대가 모두');
  });

  it.each([[ready, '새 작업을 받을 수 있음', false], [listed, '새 작업을 받을 수 있는지 모름', false], [refused, '새 작업을 받지 않음: 격리됨', true]] as const)(
    'shows the judgement in the list and detail', async (n, text, off) => {
      await show(<><NodeList nodes={[n]} isLoading={false} error={null} nodesCurrent />
        <NodeDetail node={n} nodesCurrent onBack={() => {}} onOpenStudio={() => {}} /></>);
      expect(byId(`node-telemetry-notice-${ID}`)?.textContent).toContain(text);
      expect(byId('node-detail-placement')?.textContent).toContain(text);
      expect(host.textContent).not.toMatch(/실행 대상에서 제외|원격 실행 프로필|0C \(차단\)|NaN/);
      expect(button(off ? '새 작업을 받지 않는 노드' : '이 노드에서 Studio 열기')!.disabled).toBe(off);
    });
});

describe('Approval Center', () => {
  const approval = (patch: Partial<ApprovalItem>): ApprovalItem => ({ id: 'apr_1', projectId: project, runId: 'run_1', actionDigest: 'a'.repeat(64),
    boundRunVersion: 4, requestedBy: 'usr_a', requiredApprovals: 2, policyReason: 'p:1', expiresAt: new Date(Date.now() + 60_000).toISOString(),
    status: 'pending', ...patch } as ApprovalItem);
  const open = async (patch: Partial<ApprovalItem>) => {
    vi.spyOn(review, 'fetchApprovalReview').mockRejectedValue(new Error('not served'));
    await show(<ApprovalReviewPanel approval={approval(patch)} currentUserId="usr_a" onApprove={vi.fn()} onReject={vi.fn()} />);
  };

  it.each(['dispatched', 'approved', 'rejected', 'expired'] as const)('says a %s request is settled, not held back', async status => {
    await open({ status });
    expect(byId('approval-settled-notice')).not.toBeNull();
    expect(host.textContent).not.toMatch(/보류됩니다|요청자 승인 차단/);
    expect(button('승인 확정')!.disabled).toBe(true);
  });

  it.each(['pending', 'something-new'])('keeps the alert and the block when a %s request cannot be reviewed', async status => {
    await open({ status: status as ApprovalItem['status'] });
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('승인이 보류됩니다');
    expect(button('승인 확정')!.disabled).toBe(true);
  });

  it('warns about a missing rollback plan only for a high-risk request', async () => {
    const { ApprovalDetail } = await import('../src/features/approvals/ApprovalDetail');
    const detail = (patch: Partial<ApprovalItem>) => show(<ApprovalDetail approval={approval(patch)} currentUserId="usr_b" onApprove={vi.fn()} onReject={vi.fn()} />);
    await detail({ riskLevel: 'L2' });
    expect(byId('rollback-warning-banner')?.style.color).toBe('var(--color-text-secondary)');
    await detail({ riskLevel: 'L3' });
    expect(byId('rollback-warning-banner')?.style.color).toBe('var(--color-risk-l3-text)');
    await detail({ riskLevel: 'L2', rollbackPlan: 'undo' });
    expect(byId('rollback-warning-banner')).toBeNull();
  });
});

describe('Run detail stages', () => {
  it.each([['running', false], ['recovering', true], ['failed', true], ['cancelled', true]] as const)('explains a %s Run outside the pictured order', async (state, told) => {
    await show(<RunDetail run={{ id: 'run_1', projectId: project, state, version: 3 } as any} onBack={() => {}} />);
    expect(Boolean(byId('run-step-outside-notice'))).toBe(told);
  });

  it('keeps the shard totals when shards were reported and when they could not be read', async () => {
    const shards = { parentRunId: 'run_1', planId: 'pln_1', allPhysicallyStopped: false,
      shards: [{ index: 0, runId: 'run_1', nodeId: 'nod_1', state: 'running', phase: 'running', evidenceId: null }] };
    for (const answer of [async () => shards, async () => { throw new TypeError('Failed to fetch'); }]) {
      vi.mocked(client.apiClient).mockImplementation(async (path: string) => {
        if (path.endsWith('/shards')) return answer() as never;
        throw new Error('not served');
      });
      await show(<RunDetail key={String(answer)} run={{ id: 'run_1', projectId: project, state: 'running', version: 3 } as any} onBack={() => {}} />);
      await act(async () => byId('tab-shards')!.click());
      expect(byId('shard-aggregate-card')).not.toBeNull();
    }
  });
});
