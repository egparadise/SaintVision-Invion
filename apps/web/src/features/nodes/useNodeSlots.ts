import { useEffect, useState } from 'react';
import type { NodeSlots, NodeSlotsView } from '@/contracts/types';
import { ApiError, apiClient } from '@/shared/api/client';

const POLL_MS = 5000;

/** Slots by Node; null while the server has not answered, or no longer answers, for this project. */
export type NodeSlotMap = ReadonlyMap<string, NodeSlots> | null;

const count = (value: unknown, least: number) => Number.isSafeInteger(value) && (value as number) >= least;

export function useNodeSlots(projectId: string | null | undefined): NodeSlotMap {
  const [state, setState] = useState<{ projectId: string; slots: NodeSlotMap } | null>(null);
  useEffect(() => {
    if (!projectId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = async () => {
      let again = true;
      try {
        const view = await apiClient<NodeSlotsView>(`/v1/projects/${encodeURIComponent(projectId)}/node-slots`);
        if (!active) return;
        if (view?.projectId !== projectId || !Array.isArray(view.nodes) ||
            !view.nodes.every((node) => count(node.limit, 1) && count(node.usedByProject, 0))) throw new Error('scope');
        setState({ projectId, slots: new Map(view.nodes.map((node) => [node.nodeId, node])) });
      } catch (error) {
        if (!active) return;
        again = !(error instanceof ApiError && [401, 403, 404].includes(error.problem.status));
        // An old count is not the present one.
        setState({ projectId, slots: null });
      }
      if (again) timer = setTimeout(read, POLL_MS);
    };
    void read();
    return () => { active = false; clearTimeout(timer); };
  }, [projectId]);
  return state && state.projectId === projectId ? state.slots : null;
}

export function nodeSlotsText(slots: NodeSlots | undefined): string {
  return slots
    ? `동시 실행 한도 ${slots.limit} · 이 프로젝트가 쓰는 자리 ${slots.usedByProject}`
    : '동시 실행 한도와 이 프로젝트가 쓰는 자리: 미확인';
}
