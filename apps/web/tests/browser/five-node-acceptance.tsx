// Isolated hosted HTTP replay harness for five-node portal acceptance.
// Mounts real portal UI components (Header, ClusterOverview/CanonicalClusterResources,
// Login) and canonical adapters (observedNode, joinDashboardResources) through
// Vite proxy; this harness owns its own polling loop and 401->Login routing
// (full App.tsx OIDC session/project routing is verified separately in Vitest
// and live operator runs). No real operator session, approvals, or hardware actions.
import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Header } from '@/shared/ui/Header';
import { ClusterOverview } from '@/features/dashboard/ClusterOverview';
import { Login } from '@/features/auth/Login';
import { ApiError, apiClient, clearAuthToken, setAuthToken } from '@/shared/api/client';
import { observedNode } from '@/shared/api/nodeObservation';
import { joinDashboardResources } from '@/shared/api/dashboardResources';
import type { NodeItem } from '@/contracts/types';
import type { NodePageResponse } from '@/contracts/node-page-response';
import type { DashboardNodeResourceObservation } from '@/contracts/dashboard-resources';

const params = new URLSearchParams(window.location.search);
const project = (params.get('project') || 'prj_01M6NDBHVD2DZQ1Q38DCKN1XE3').trim();
const rawPollMs = Number(params.get('pollMs') || '5000');
const pollMs = Number.isFinite(rawPollMs) ? Math.min(5000, Math.max(1000, Math.round(rawPollMs))) : 5000;

setAuthToken('isolated-hosted-replay-not-a-real-token');

function FiveNodeReplay() {
  const [nodes, setNodes] = useState<NodeItem[]>([]);
  const [nodesState, setNodesState] = useState<'loading' | 'success' | 'error'>('loading');
  const [nodeError, setNodeError] = useState<string | null>(null);
  const [lastFetchedAt, setLastFetchedAt] = useState<Date | null>(null);
  const [authRequired, setAuthRequired] = useState(false);

  useEffect(() => {
    const previous = new Map<string, DashboardNodeResourceObservation>();
    const controller = new AbortController();
    let busy = false;
    let mounted = true;
    let hasLoadedOnce = false;

    const poll = async () => {
      if (busy || !mounted || controller.signal.aborted) return;
      busy = true;
      try {
        const page = await apiClient<NodePageResponse>(
          `/v1/projects/${encodeURIComponent(project)}/nodes`,
          { signal: controller.signal },
        );
        const listed = page.items.map(observedNode);
        const joined = await joinDashboardResources(listed, project, controller.signal, previous);
        if (!controller.signal.aborted && mounted) {
          joined.forEach((node) => {
            if (node.resourceObservation) {
              previous.set(node.id, node.resourceObservation);
            }
          });
          hasLoadedOnce = true;
          setNodes(joined);
          setNodesState('success');
          setNodeError(null);
          setLastFetchedAt(new Date());
        }
      } catch (failure) {
        if (controller.signal.aborted || !mounted) return;
        if (failure instanceof ApiError && failure.problem.status === 401) {
          clearAuthToken();
          setAuthRequired(true);
          return;
        }
        const message = failure instanceof Error ? failure.message : String(failure);
        setNodeError(message);
        setNodesState('error');
        if (!hasLoadedOnce) {
          setNodes([]);
        }
      } finally {
        busy = false;
      }
    };

    void poll();
    const timer = setInterval(() => void poll(), pollMs);
    return () => {
      mounted = false;
      clearInterval(timer);
      controller.abort();
    };
  }, []);

  if (authRequired) {
    return (
      <Login
        onLoginSuccess={() => {}}
        initialError="세션이 만료되었거나 인증이 필요합니다."
      />
    );
  }

  return (
    <>
      <Header
        currentTheme="light"
        onToggleTheme={() => {}}
        activeTab="dashboard"
        onSelectTab={() => {}}
        onlineNodesCount={nodes.filter((node) => node.status === 'online').length}
        totalNodesCount={nodes.length}
      />
      <ClusterOverview
        nodes={nodes}
        runs={[]}
        pendingApprovalsCount={0}
        onNavigate={() => {}}
        nodesState={nodesState}
        nodeError={nodeError}
        lastFetchedAt={lastFetchedAt}
      />
    </>
  );
}

createRoot(document.getElementById('root')!).render(<FiveNodeReplay />);
