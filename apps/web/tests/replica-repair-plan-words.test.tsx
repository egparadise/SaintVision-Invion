// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ModelStudioFabricWorkbench } from '../src/features/desktop/ModelStudioFabricWorkbench';

const PROJECT = 'prj_0123456789ABCDEFGHJKMNPQRS';
const LOCATION = 'loc_0123456789ABCDEFGHJKMNPQRS';
const plan = (counts: object, items: object[] = []) => ({
  projectId: PROJECT, observedAt: '2026-12-01T14:01:00Z', replicaFactor: 2, locations: 0, healthy: 0,
  underReplicated: 0, atRisk: 0, unreplicated: 0, items, truncated: false, repairPerformed: false, ...counts,
});

describe('replica repair plan words', () => {
  let container: HTMLDivElement;
  let root: Root;
  const realFetch = globalThis.fetch;

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    globalThis.fetch = realFetch;
  });

  const byId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
  async function read(answer: object) {
    globalThis.fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(answer), {
      status: 200, headers: { 'Content-Type': 'application/json' } }));
    await act(async () => { root.render(<ModelStudioFabricWorkbench projectId={PROJECT} />); });
    await act(async () => { byId('workbench-tab-repair-plan')!.click(); });
    await act(async () => { byId('fetch-repair-plan-btn')!.click(); });
    return byId('replica-repair-plan-result')!;
  }

  it('does not call an empty catalogue satisfied', async () => {
    const shown = await read(plan({}));
    expect(shown.outerHTML).not.toContain('--color-status-online');
    expect(shown.textContent).not.toContain('충족');
    expect(byId('repair-plan-empty')!.textContent).toContain('확인할 위치가 등록되지 않았습니다 (No locations registered');
  });

  it('says that a location has no replica records, not that it has no copy', async () => {
    const shown = await read(plan({ locations: 1, unreplicated: 1 }, [
      { locationId: LOCATION, ready: 0, desired: 2, deficit: 2, classification: 'unreplicated', sourceNodes: [], unusable: {} }]));
    expect(shown.textContent).not.toContain('무복제');
    expect(shown.textContent).not.toContain('생존 소스 노드 없음');
    expect(byId(`repair-plan-row-${LOCATION}`)!.textContent).toContain('등록된 사본 기록 없음 (No replica records)');
    expect(byId('repair-plan-no-records-notice')!.textContent).toContain('실제 사본이 없다는 뜻은 아닙니다');
    expect(shown.outerHTML).not.toContain('--color-status-online');
  });

  it('keeps showing a location that lacks some copies as below the target', async () => {
    const shown = await read(plan({ locations: 2, healthy: 1, underReplicated: 1 }, [
      { locationId: LOCATION, ready: 1, desired: 2, deficit: 1, classification: 'under_replicated', sourceNodes: ['nod_1'], unusable: {} }]));
    expect(byId(`repair-plan-row-${LOCATION}`)!.textContent).toContain('복제 부족 (under_replicated)');
    expect(byId('repair-plan-empty')).toBeNull();
    expect(byId('repair-plan-no-records-notice')).toBeNull();
    expect(shown.outerHTML).not.toContain('--color-status-online');
  });

  it('shows green only when every recorded location meets the target, and says what was counted', async () => {
    await read(plan({ locations: 2, healthy: 2 }));
    expect(byId('repair-plan-empty')!.textContent).toContain('기록상 모든 위치가 목표 복제 계수를 충족합니다');
    expect(byId('repair-plan-empty')!.outerHTML).toContain('--color-status-online');
    expect(byId('repair-plan-basis')!.textContent).toContain('지금 파일을 검사한 결과가 아닙니다');
  });

  it('does not call locations satisfied when the list of the others is missing', async () => {
    const shown = await read(plan({ locations: 2, healthy: 1, underReplicated: 1, truncated: true }));
    expect(shown.textContent).not.toContain('충족합니다');
    expect(shown.outerHTML).not.toContain('--color-status-online');
  });
});
