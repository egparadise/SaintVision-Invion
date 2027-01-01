import React, { useState, useMemo, useEffect, useCallback, useRef } from 'react';
import { ApiError } from '@/shared/api/client';
import { readFailure, type ReadFailure } from '@/shared/api/readFailure';
import { NodeItem, ClusterTrustSummary, ClusterTrustState } from '@/contracts/types';
import { LogicalResourceSummary } from '@/contracts/virtualFabric';

export interface TrustStatusConfigItem {
  color: string;
  border: string;
  bg: string;
  label: string;
}

export const TRUST_STATUS_CONFIG = {
  ok: {
    color: 'var(--color-status-online)',
    border: 'var(--color-status-online)',
    bg: 'var(--color-bg-subtle)',
    label: '인증서 정상',
  },
  'renewal-window': {
    color: 'var(--color-status-degraded)',
    border: 'var(--color-status-degraded)',
    bg: 'var(--color-bg-subtle)',
    label: '인증서 갱신 창',
  },
  expired: {
    color: 'var(--color-status-offline)',
    border: 'var(--color-status-offline)',
    bg: 'var(--color-bg-subtle)',
    label: '인증서 만료',
  },
  unknown: {
    color: 'var(--color-status-unknown)',
    border: 'var(--color-status-unknown)',
    bg: 'var(--color-bg-subtle)',
    label: '신뢰 미확인',
  },
} as const satisfies Record<ClusterTrustState, TrustStatusConfigItem>;

export function getTrustStatusConfig(state?: string | null): TrustStatusConfigItem {
  if (state && Object.hasOwn(TRUST_STATUS_CONFIG, state)) {
    return TRUST_STATUS_CONFIG[state as ClusterTrustState];
  }
  return {
    color: 'var(--color-status-unknown)',
    border: 'var(--color-status-unknown)',
    bg: 'var(--color-bg-subtle)',
    label: state ? `UNKNOWN (${state})` : '신뢰 미확인',
  };
}

/**
 * Format ISO timestamp into Asia/Seoul (KST) display string.
 * Invalid or missing timestamps fail-closed to '미확인'.
 * Explicit null (no certificate provisioned) returns '인증서 없음'.
 */
export function formatKstDateTime(isoString: string | null | undefined): string {
  if (isoString === null) return '인증서 없음';
  if (!isoString || typeof isoString !== 'string') return '미확인';
  const parsed = Date.parse(isoString);
  if (!Number.isFinite(parsed)) return '미확인';
  try {
    const d = new Date(parsed);
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone: 'Asia/Seoul',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(d);
    const m: Record<string, string> = {};
    for (const p of parts) {
      m[p.type] = p.value;
    }
    if (!m.year || !m.month || !m.day || !m.hour || !m.minute) {
      return '미확인';
    }
    const hour = m.hour === '24' ? '00' : m.hour;
    return `${m.year}-${m.month}-${m.day} ${hour}:${m.minute} KST`;
  } catch {
    return '미확인';
  }
}

/**
 * Check whether a certificate timestamp is in the past (expired).
 * Missing, null, or invalid strings return false (not expired certificate, but unverified/absent).
 */
export function isCertificateExpired(isoString: string | null | undefined): boolean {
  if (!isoString || typeof isoString !== 'string') return false;
  const parsed = Date.parse(isoString);
  if (!Number.isFinite(parsed)) return false;
  return parsed <= Date.now();
}

/**
 * Trust / certificate banner resolver.
 * renewal-window='인증서 갱신 창 (갱신 필요) — 만료까지 N일 N시간',
 * expired='인증서 만료 — 노드 연결 끊김',
 * unknown/absent field=no banner,
 * ok=badge only.
 */
export function getTrustBannerInfo(trust?: ClusterTrustSummary | null): { level: 'renewal-window' | 'expired'; message: string } | null {
  if (!trust || !trust.state || trust.state === 'unknown' || trust.state === 'ok') {
    return null;
  }
  if (trust.state === 'expired') {
    return {
      level: 'expired',
      message: '인증서 만료 — 노드 연결 끊김',
    };
  }
  if (trust.state === 'renewal-window') {
    let days = 0;
    let hours = 0;
    if (typeof trust.secondsUntilEarliestExpiry === 'number' && Number.isFinite(trust.secondsUntilEarliestExpiry)) {
      const safeSec = Math.max(0, Math.floor(trust.secondsUntilEarliestExpiry));
      days = Math.floor(safeSec / 86400);
      hours = Math.floor((safeSec % 86400) / 3600);
    } else if (typeof trust.earliestCertificateNotAfter === 'string') {
      const parsed = Date.parse(trust.earliestCertificateNotAfter);
      if (Number.isFinite(parsed)) {
        const diffSec = Math.max(0, Math.floor((parsed - Date.now()) / 1000));
        days = Math.floor(diffSec / 86400);
        hours = Math.floor((diffSec % 86400) / 3600);
      }
    }
    return {
      level: 'renewal-window',
      message: `인증서 갱신 창 (갱신 필요) — 만료까지 ${days}일 ${hours}시간`,
    };
  }
  return null;
}
import {
  StorageContribution,
  StorageLocation,
  PoolCapacity,
  PlacementPreviewResponse,
  DistributedPlanResponse,
  NodeDetailResponse,
  ObservedNodeResourceUsage,
  DiscoveryCandidate,
  getStorageContributions,
  registerStorageContribution,
  activateStorageContribution,
  revokeStorageContribution,
  getStorageLocations,
  getPoolCapacity,
  getPoolPlacementPreview,
  createPoolPlan,
  addPoolMember,
  removePoolMember,
  getNodeJudgements,
  getNodeDetail,
  getNodeResourceUsage,
  getDiscoveryCandidates,
  declineDiscoveryCandidate,
} from './fabricControlApi';
import { countConnectedNodes, nodePlacement, nodePlacementText, nodeReportText, shownNodeStatus, unavailableReasonText } from '@/shared/api/nodeObservation';
import { fetchStorageObservation } from '@/shared/api/storageObservation';
import { storageSampleOutcome } from './storageSampleOutcome';
import { StorageSampleRequest } from './StorageSampleRequest';
import { poolNodeUsage } from './poolNodeUsage';
import type { StorageObservationView } from '@/contracts/types';

const FAILURE_WORD: Record<ReadFailure, string> = { forbidden: '조회 권한 없음', answered: '조회 오류', unreachable: '통신 오류' };

export interface ResourceExplorerProps {
  nodes: NodeItem[];
  nodesState?: 'idle' | 'loading' | 'success' | 'error';
  nodesError?: string | null;
  nodesFailure?: ReadFailure;
  onRetryNodes?: () => void;
  tenantId?: string;
  projectId?: string;
  runId?: string;
  initialTab?: 'overview' | 'storage' | 'pools' | 'nodes' | 'discovery';
  onSelectNode?: (nodeId: string) => void;
  onOpenTerminal?: (nodeId: string) => void;
  initialCandidates?: DiscoveryCandidate[];
  initialCandidatesState?: 'idle' | 'loading' | 'success' | 'error';
  initialCandidatesError?: string | null;
  initialPoolCapacity?: PoolCapacity | null;
  initialPoolCapacityState?: 'idle' | 'loading' | 'success' | 'error';
  initialPoolCapacityError?: string | null;
  initialNodeDetail?: NodeDetailResponse | null;
  initialNodeDetailError?: string | null;
  initialSampleRequestId?: string;
  initialPlanResult?: DistributedPlanResponse | null;
  initialDiscoveryMessage?: string;
  lastFetchedAt?: Date | null;
  trust?: ClusterTrustSummary | null;
}

export const ResourceExplorer: React.FC<ResourceExplorerProps> = ({
  nodes,
  nodesState = 'success',
  nodesError = null,
  nodesFailure = 'unreachable',
  onRetryNodes,
  projectId,
  runId,
  initialTab = 'overview',
  onSelectNode,
  onOpenTerminal,
  initialCandidates,
  initialCandidatesState,
  initialCandidatesError,
  initialPoolCapacity,
  initialPoolCapacityState,
  initialPoolCapacityError,
  initialNodeDetail,
  initialNodeDetailError,
  initialSampleRequestId,
  initialPlanResult,
  initialDiscoveryMessage,
  lastFetchedAt = null,
  trust = null,
}) => {
  const [activeTab, setActiveTab] = useState<'overview' | 'storage' | 'pools' | 'nodes' | 'discovery'>(initialTab);
  const [filterMode, setFilterMode] = useState<'all' | 'schedulable' | 'gpu' | 'observe'>('all');
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(nodes[0]?.id || null);
  const selectedNode = useMemo(() => nodes.find((n) => n.id === selectedNodeId) || nodes[0] || null, [nodes, selectedNodeId]);
  const activeNodeId = selectedNode?.id ?? selectedNodeId;
  // Keep the first Node shown when the list arrived after this screen opened.
  const firstNodeId = nodes[0]?.id;
  useEffect(() => {
    if (!selectedNodeId && firstNodeId) setSelectedNodeId(firstNodeId);
  }, [selectedNodeId, firstNodeId]);

  // ---------------------------------------------------------------------------
  // 1. Storage State
  // ---------------------------------------------------------------------------
  const [contributions, setContributions] = useState<StorageContribution[]>([]);
  const [locations, setLocations] = useState<StorageLocation[]>([]);
  const [isLoadingStorage, setIsLoadingStorage] = useState(false);
  const [storageError, setStorageError] = useState<string | null>(null);
  const [storageMessage, setStorageMessage] = useState<string | null>(null);
  const [newContribPath, setNewContribPath] = useState('');
  const [newContribNode, setNewContribNode] = useState(nodes[0]?.id || '');
  const [newContribMode, setNewContribMode] = useState<'read_write' | 'read_only'>('read_write');
  const [newContribCapacityGB, setNewContribCapacityGB] = useState('');
  const contributionNode = nodes.find((node) => node.id === (newContribNode || nodes[0]?.id));
  // Project-scoped lists may omit the OS. Never borrow another node's example.
  const lookupId = activeTab === 'storage' && contributionNode?.os === 'unknown' ? contributionNode.id : undefined;
  const [folderOs, setFolderOs] = useState<{ id: string; os: string } | null>(null);
  useEffect(() => {
    setFolderOs(null);
    if (!lookupId) return;
    let current = true;
    getNodeDetail(lookupId).then(({ node }) => {
      if (current && node.nodeId === lookupId) setFolderOs({ id: lookupId, os: node.osType });
    }).catch(() => { /* Keep the generic absolute-path hint. */ });
    return () => { current = false; };
  }, [lookupId]);
  const selectedOs = folderOs && folderOs.id === lookupId ? folderOs.os : contributionNode?.os;
  const pathExample = selectedOs === 'linux' ? '예: /srv/storage'
    : selectedOs === 'windows' ? '예: C:\\SaintVision\\StorageData' : '선택한 노드의 절대 경로';
  const canRegister = Boolean(contributionNode && newContribPath.trim());
  const contribIdempotencyKeyRef = useRef<string | null>(null);

  // Storage Observation State (StorageObservationView)
  const [sampleRequestId, setSampleRequestId] = useState(initialSampleRequestId || '');
  const [storageObservation, setStorageObservation] = useState<StorageObservationView | null>(null);
  const [isLoadingObservation, setIsLoadingObservation] = useState(false);
  const [observationError, setObservationError] = useState<string | null>(null);
  const observationRequestRef = useRef(0);
  const sampleOutcome = storageObservation?.observation ? storageSampleOutcome(storageObservation.observation) : null;

  // An answer about another Run must not stay on screen, nor arrive late.
  useEffect(() => {
    observationRequestRef.current += 1;
    setStorageObservation(null);
    setObservationError(null);
    setIsLoadingObservation(false);
  }, [projectId, runId]);

  const handleFetchStorageObservation = async () => {
    if (!projectId?.trim() || !runId?.trim() || !sampleRequestId.trim()) {
      setObservationError('프로젝트 ID, Run ID 및 요청 ID가 필요합니다.');
      return;
    }
    const request = ++observationRequestRef.current;
    setIsLoadingObservation(true);
    setObservationError(null);
    // The earlier answer must not look like the answer to this read, above all when this read fails.
    setStorageObservation(null);
    try {
      const obs = await fetchStorageObservation(projectId.trim(), runId.trim(), sampleRequestId.trim());
      if (observationRequestRef.current === request) setStorageObservation(obs);
    } catch (err: any) {
      if (observationRequestRef.current === request) setObservationError(err?.message || '스토리지 샘플 관측 조회 실패');
    } finally {
      if (observationRequestRef.current === request) setIsLoadingObservation(false);
    }
  };

  // ---------------------------------------------------------------------------
  // 2. Pools State
  // ---------------------------------------------------------------------------
  // No pool is read before the person names one: a guessed pool is refused to most of them.
  const [poolIdInput, setPoolIdInput] = useState(initialPoolCapacity?.poolId ?? '');
  const selectedPoolId = poolIdInput.trim();
  const poolIdShown = selectedPoolId || '{pool_id}';
  const [poolCapacity, setPoolCapacity] = useState<PoolCapacity | null>(initialPoolCapacity || null);
  const [poolCapacityState, setPoolCapacityState] = useState<'idle' | 'loading' | 'success' | 'error'>(initialPoolCapacityState || 'idle');
  const [poolCapacityError, setPoolCapacityError] = useState<string | null>(initialPoolCapacityError || null);
  const poolRequestRef = useRef(0);
  const nodeDetailRequestRef = useRef(0);
  const nodeUsageRequestRef = useRef(0);
  // Null until the server's judgement is read, and again whenever reading it fails.
  const [nodeJudgements, setNodeJudgements] = useState<Map<string, string> | null>(null);
  const [memberNodeToAdd, setMemberNodeToAdd] = useState('');
  // The list may arrive after this screen opened, so the shown choice is derived from it.
  const memberChoice = nodes.find((n) => n.id === memberNodeToAdd) ??
    nodes.find((n) => nodeJudgements?.get(n.id) === 'ready') ?? nodes[0];
  /** Null when the server accepts this Node into a pool; otherwise why it cannot be chosen. */
  const memberRefusal = (nodeId: string): string | null => {
    const reason = nodeJudgements?.get(nodeId);
    if (reason === 'ready') return null;
    return reason ? unavailableReasonText(reason) : '서버 판정을 확인하지 못함';
  };
  // Capacity names every member: those it counted and those it left out. An answer for another
  // pool must not be shown here, because removal acts on the pool selected now.
  const shownCapacity = poolCapacityState !== 'error' && poolCapacity?.poolId === selectedPoolId ? poolCapacity : null;
  const excludedMembers = shownCapacity?.excludedNodes ?? {};
  const poolMembers = shownCapacity
    ? [...new Set([...(shownCapacity.nodes ?? []).map((n) => n.nodeId), ...Object.keys(excludedMembers)])]
    : [];
  const [placementReq, setPlacementReq] = useState({ cpuMillicores: 0, ramBytes: 0, gpuDevices: 0 });
  const [planRunId, setPlanRunId] = useState('');
  const [planStrategy, setPlanStrategy] = useState<'single_node' | 'data_parallel' | 'sharded'>('single_node');
  const [distributedCount, setDistributedCount] = useState(2);
  const planShardCount = planStrategy === 'single_node' ? 1 : distributedCount;
  // The server goes on with a request after the pool is changed, so what it answers is kept under the
  // pool it was asked for and shown only while that pool is chosen.
  type PoolAnswer = { preview?: PlacementPreviewResponse; plan?: DistributedPlanResponse; message?: string };
  const [poolAnswers, setPoolAnswers] = useState<Record<string, PoolAnswer>>(
    initialPlanResult ? { [selectedPoolId]: { plan: initialPlanResult } } : {});
  const addPoolAnswer = (poolId: string, answer: PoolAnswer) =>
    setPoolAnswers((all) => ({ ...all, [poolId]: { ...all[poolId], ...answer } }));
  const placementPreview = poolAnswers[selectedPoolId]?.preview ?? null;
  const planResult = poolAnswers[selectedPoolId]?.plan ?? null;
  const poolMessage = poolAnswers[selectedPoolId]?.message ?? null;
  const setPoolMessage = (message: string) => addPoolAnswer(selectedPoolId, { message });
  const chosenPoolRef = useRef(selectedPoolId);
  chosenPoolRef.current = selectedPoolId;

  // ---------------------------------------------------------------------------
  // 3. Nodes Telemetry & Liveness State
  // ---------------------------------------------------------------------------
  const [nodeDetail, setNodeDetail] = useState<NodeDetailResponse | null>(initialNodeDetail || null);
  const [isLoadingNodeDetail, setIsLoadingNodeDetail] = useState(false);
  const detailNode = nodes.find((n) => n.id === nodeDetail?.node.nodeId);
  const detailReason = nodeDetail?.node.labels?.availabilityReason;
  const nodesCurrent = countConnectedNodes(nodes, { failed: nodesState === 'error', at: lastFetchedAt ?? null }) !== null;
  const [nodeDetailError, setNodeDetailError] = useState<string | null>(initialNodeDetailError || null);
  const [nodeResourceUsage, setNodeResourceUsage] = useState<ObservedNodeResourceUsage | null>(null);
  const [nodeResourceUsageState, setNodeResourceUsageState] = useState<'idle' | 'loading' | 'success' | 'error'>('idle');
  const [nodeResourceUsageError, setNodeResourceUsageError] = useState<string | null>(null);

  // ---------------------------------------------------------------------------
  // 4. Discovery State (Truthful zero-mock initialization: empty array by default)
  // ---------------------------------------------------------------------------
  const [candidates, setCandidates] = useState<DiscoveryCandidate[]>(initialCandidates || []);
  const [candidatesState, setCandidatesState] = useState<'idle' | 'loading' | 'success' | 'error'>(initialCandidatesState || 'idle');
  const [candidatesError, setCandidatesError] = useState<string | null>(initialCandidatesError || null);
  const [candidatesFailure, setCandidatesFailure] = useState<ReadFailure>('unreachable');
  const [discoveryMessage, setDiscoveryMessage] = useState<string | null>(initialDiscoveryMessage || null);

  // ---------------------------------------------------------------------------
  // Honest Aggregate Logical Pool (Zero-Mock calculation from live nodes)
  // ---------------------------------------------------------------------------
  // Summary Calculation (Strict Distinction: Static Capacity vs Dynamic Utilization)
  // ---------------------------------------------------------------------------
  const { summary: logicalSummary, known: logicalKnown } = useMemo((): {
    summary: LogicalResourceSummary;
    known: {
      cores: boolean;
      allocatableCores: boolean;
      memory: boolean;
      allocatableMemory: boolean;
      gpu: boolean;
      gpuVram: boolean;
      storage: boolean;
    };
  } => {
    let totalCores = 0;
    let allocatableCores = 0;
    let usedCores = 0;
    let totalMemoryBytes = 0;
    let allocatableMemoryBytes = 0;
    let usedMemoryBytes = 0;
    let totalGpuCount = 0;
    let totalGpuVramBytes = 0;
    let usedGpuVramBytes = 0;
    let totalStorageBytes = 0;
    let usedStorageBytes = 0;
    let onlineNodeCount = 0;

    let hasKnownCores = false;
    let hasKnownAllocatableCores = false;
    let hasKnownUsedCores = false;
    let hasKnownMemory = false;
    let hasKnownAllocatableMemory = false;
    let hasKnownUsedMemory = false;
    let hasKnownGpu = false;
    let hasKnownGpuVram = false;
    let hasKnownStorage = false;
    let hasKnownUsedStorage = false;

    for (const node of nodes) {
      const isSchedulableForAllocation =
        !node.telemetryUnavailable &&
        !node.observationOnly &&
        node.schedulable !== false &&
        node.status !== 'offline' &&
        node.status !== 'lost' &&
        node.status !== 'retired' &&
        node.status !== 'quarantined' &&
        node.status !== 'unknown';
      if (shownNodeStatus(node, nodesCurrent) === 'online' || node.status === 'active' || node.status === 'draining') {
        onlineNodeCount++;
      }
      if (typeof node.cpuCores === 'number' && Number.isFinite(node.cpuCores) && node.cpuCores > 0) {
        totalCores += node.cpuCores;
        hasKnownCores = true;
      }
      if (typeof node.allocatableCores === 'number' && Number.isFinite(node.allocatableCores)) {
        if (isSchedulableForAllocation) {
          allocatableCores += node.allocatableCores;
        }
        hasKnownAllocatableCores = true;
      }
      // Dynamic utilization is ONLY counted if node has finite non-negative usage and telemetry is NOT marked unavailable
      if (!node.telemetryUnavailable && typeof node.cpuUsagePercent === 'number' && Number.isFinite(node.cpuUsagePercent) && typeof node.cpuCores === 'number' && Number.isFinite(node.cpuCores)) {
        usedCores += (node.cpuCores * node.cpuUsagePercent) / 100;
        hasKnownUsedCores = true;
      }

      if (typeof node.memoryTotalBytes === 'number' && Number.isFinite(node.memoryTotalBytes) && node.memoryTotalBytes > 0) {
        totalMemoryBytes += node.memoryTotalBytes;
        hasKnownMemory = true;
      }
      if (typeof node.allocatableMemoryBytes === 'number' && Number.isFinite(node.allocatableMemoryBytes)) {
        if (isSchedulableForAllocation) {
          allocatableMemoryBytes += node.allocatableMemoryBytes;
        }
        hasKnownAllocatableMemory = true;
      }
      if (!node.telemetryUnavailable && typeof node.memoryUsedBytes === 'number' && Number.isFinite(node.memoryUsedBytes)) {
        usedMemoryBytes += node.memoryUsedBytes;
        hasKnownUsedMemory = true;
      }

      if (typeof node.gpuCount === 'number' && Number.isFinite(node.gpuCount)) {
        totalGpuCount += node.gpuCount;
        hasKnownGpu = true;
        if (node.gpuCount > 0 && typeof node.gpuVramTotalBytes === 'number' && Number.isFinite(node.gpuVramTotalBytes)) {
          totalGpuVramBytes += node.gpuVramTotalBytes;
          hasKnownGpuVram = true;
        }
      } else if (typeof node.gpuVramTotalBytes === 'number' && Number.isFinite(node.gpuVramTotalBytes) && node.gpuVramTotalBytes > 0) {
        totalGpuVramBytes += node.gpuVramTotalBytes;
        hasKnownGpuVram = true;
      }
      if (!node.telemetryUnavailable && typeof node.gpuVramUsedBytes === 'number' && Number.isFinite(node.gpuVramUsedBytes)) {
        usedGpuVramBytes += node.gpuVramUsedBytes;
      }

      if (typeof node.storageTotalBytes === 'number' && Number.isFinite(node.storageTotalBytes) && node.storageTotalBytes > 0) {
        totalStorageBytes += node.storageTotalBytes;
        hasKnownStorage = true;
      }
      if (!node.telemetryUnavailable && typeof node.storageUsedBytes === 'number' && Number.isFinite(node.storageUsedBytes)) {
        usedStorageBytes += node.storageUsedBytes;
        hasKnownUsedStorage = true;
      }
    }

    const gpuVramKnown = (hasKnownGpu && totalGpuCount === 0) || hasKnownGpuVram;

    return {
      summary: {
        totalCores: hasKnownCores ? totalCores : 0,
        allocatableCores: hasKnownAllocatableCores ? allocatableCores : 0,
        usedCores: hasKnownUsedCores ? Math.round(usedCores * 10) / 10 : null,
        totalMemoryBytes: hasKnownMemory ? totalMemoryBytes : 0,
        allocatableMemoryBytes: hasKnownAllocatableMemory ? allocatableMemoryBytes : 0,
        usedMemoryBytes: hasKnownUsedMemory ? usedMemoryBytes : null,
        totalGpuCount: hasKnownGpu ? totalGpuCount : 0,
        totalGpuVramBytes: gpuVramKnown ? totalGpuVramBytes : 0,
        usedGpuVramBytes: !hasKnownGpu ? null : totalGpuCount === 0 ? 0 : (usedGpuVramBytes > 0 ? usedGpuVramBytes : null),
        totalStorageBytes: hasKnownStorage ? totalStorageBytes : 0,
        usedStorageBytes: hasKnownUsedStorage ? usedStorageBytes : null,
        onlineNodeCount,
        totalNodeCount: nodes.length,
        disclaimer:
          '논리 통합 자원은 INV 클러스터 제어 평면이 관측·합산한 전체 용량 스냅샷입니다. 서로 다른 물리 PC의 CPU 코어나 GPU VRAM이 단일 하드웨어 버스로 마법처럼 병합된 것이 아니며, 모든 실제 연산과 VRAM 배치는 작업의 데이터 근접성(Locality)과 스케줄러 정책에 따라 각 독립 물리 노드에 분산 격리 실행됩니다.',
      },
      known: {
        cores: hasKnownCores,
        allocatableCores: hasKnownAllocatableCores,
        memory: hasKnownMemory,
        allocatableMemory: hasKnownAllocatableMemory,
        gpu: hasKnownGpu,
        gpuVram: gpuVramKnown,
        storage: hasKnownStorage,
      },
    };
  }, [nodes]);

  const filteredNodes = useMemo(() => {
    return nodes.filter((n) => {
      if (filterMode === 'schedulable') return nodePlacement(n).state === 'ready';
      if (filterMode === 'gpu') return (n.gpuCount || 0) > 0;
      if (filterMode === 'observe') return n.observationOnly;
      return true;
    });
  }, [nodes, filterMode]);

  const formatBytes = (bytes: number | null | undefined) => {
    if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return '미확인';
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
  };

  // ---------------------------------------------------------------------------
  // Data Loaders for Tabs
  // ---------------------------------------------------------------------------

  const loadStorage = useCallback(async () => {
    setIsLoadingStorage(true);
    setStorageError(null);
    try {
      const [contribRes, locRes] = await Promise.all([
        getStorageContributions(),
        getStorageLocations(),
      ]);
      setContributions(contribRes?.items || []);
      setLocations(locRes?.items || []);
    } catch (err: any) {
      setContributions([]);
      setLocations([]);
      setStorageError(err?.message || '스토리지 백엔드에 연결할 수 없습니다. (오프라인 또는 오류)');
    } finally {
      setIsLoadingStorage(false);
    }
  }, []);

  const loadPoolData = useCallback(async (poolId: string) => {
    if (!poolId) return;
    const request = ++poolRequestRef.current;
    setPoolCapacityState('loading');
    setPoolCapacityError(null);
    try {
      const cap = await getPoolCapacity(poolId);
      if (request !== poolRequestRef.current) return;
      setPoolCapacity(cap);
      setPoolCapacityState('success');
    } catch (err: any) {
      if (request !== poolRequestRef.current) return;
      setPoolCapacity(null);
      setPoolCapacityError(err?.message || `자원 풀 '${poolId}'의 용량 정보를 조회할 수 없습니다. (오프라인 또는 오류)`);
      setPoolCapacityState('error');
    }
  }, []);

  const loadNodeJudgements = useCallback(async () => {
    try {
      setNodeJudgements(await getNodeJudgements());
    } catch {
      setNodeJudgements(null);
    }
  }, []);

  useEffect(() => {
    if (activeTab === 'pools') void loadNodeJudgements();
  }, [activeTab, loadNodeJudgements]);

  const loadNodeDetailData = useCallback(async (nodeId: string) => {
    const request = ++nodeDetailRequestRef.current;
    setIsLoadingNodeDetail(true);
    setNodeDetailError(null);
    // Another Node's detail must not stay under the Node chosen now.
    setNodeDetail((shown) => (shown?.node.nodeId === nodeId ? shown : null));
    try {
      const detail = await getNodeDetail(nodeId);
      if (request !== nodeDetailRequestRef.current) return;
      setNodeDetail(detail);
    } catch (err: any) {
      if (request !== nodeDetailRequestRef.current) return;
      setNodeDetail(null);
      setNodeDetailError(err?.message || `노드 '${nodeId}'의 상세 및 역량 정보를 조회할 수 없습니다. (오프라인 또는 오류)`);
    } finally {
      if (request === nodeDetailRequestRef.current) setIsLoadingNodeDetail(false);
    }
  }, []);

  const loadNodeResourceUsageData = useCallback(async (nodeId: string, targetProjectId: string) => {
    const request = ++nodeUsageRequestRef.current;
    setNodeResourceUsageState('loading');
    setNodeResourceUsageError(null);
    try {
      const usage = await getNodeResourceUsage(nodeId, targetProjectId);
      if (request !== nodeUsageRequestRef.current) return;
      setNodeResourceUsage(usage);
      setNodeResourceUsageState('success');
    } catch (err: any) {
      if (request !== nodeUsageRequestRef.current) return;
      setNodeResourceUsage(null);
      setNodeResourceUsageError(err?.message || `노드 '${nodeId}'의 커널 자원 관측 정보를 조회할 수 없습니다.`);
      setNodeResourceUsageState('error');
    }
  }, []);

  const loadDiscoveryCandidates = useCallback(async () => {
    setCandidatesState('loading');
    setCandidatesError(null);
    try {
      const res = await getDiscoveryCandidates();
      setCandidates(res?.items || []);
      setCandidatesState('success');
    } catch (err: any) {
      setCandidates([]);
      setCandidatesFailure(err instanceof ApiError ? readFailure(err) : 'unreachable');
      setCandidatesError(err?.message || '디스커버리 서비스에 연결할 수 없습니다. (오프라인 또는 오류)');
      setCandidatesState('error');
    }
  }, []);

  useEffect(() => {
    if (activeTab === 'storage') {
      loadStorage();
    } else if (activeTab === 'pools') {
      if (!initialPoolCapacityState) {
        // Wait for the end of typing; the unfinished name of a pool is not a pool.
        poolRequestRef.current++;
        setPoolCapacityError(null);
        setPoolCapacityState(selectedPoolId ? 'loading' : 'idle');
        if (!selectedPoolId) return;
        const timer = setTimeout(() => { void loadPoolData(selectedPoolId); }, 400);
        return () => clearTimeout(timer);
      }
    } else if (activeTab === 'nodes' && activeNodeId) {
      if (!initialNodeDetail && !initialNodeDetailError) {
        loadNodeDetailData(activeNodeId);
      }
      if (projectId && projectId.trim()) {
        loadNodeResourceUsageData(activeNodeId, projectId.trim());
      } else {
        nodeUsageRequestRef.current++;
        setNodeResourceUsage(null);
        setNodeResourceUsageState('idle');
        setNodeResourceUsageError(null);
      }
    } else if (activeTab === 'discovery') {
      if (!initialCandidatesState) {
        loadDiscoveryCandidates();
      }
    }
  }, [activeTab, loadStorage, loadPoolData, loadNodeDetailData, loadNodeResourceUsageData, loadDiscoveryCandidates, selectedPoolId, activeNodeId, projectId, initialCandidatesState, initialPoolCapacityState, initialNodeDetail, initialNodeDetailError]);

  // ---------------------------------------------------------------------------
  // Handlers for Control Plane Mutations
  // ---------------------------------------------------------------------------

  const handleRegisterContribution = async () => {
    const targetNodeId = contributionNode?.id;
    if (!targetNodeId || !canRegister) {
      setStorageMessage('❌ 스토리지 기여 등록 실패: 대상 노드와 실제 폴더 경로를 확인하세요.');
      return;
    }
    try {
      if (!contribIdempotencyKeyRef.current) {
        contribIdempotencyKeyRef.current = `idemp_contrib_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;
      }
      const idempotencyKey = contribIdempotencyKeyRef.current;
      const res = await registerStorageContribution(
        {
          nodeId: targetNodeId,
          declaredPath: newContribPath,
          mode: newContribMode,
          capacityBytes: newContribCapacityGB === '' ? null : Number(newContribCapacityGB) * 1024 ** 3,
          availableBytes: null,
        },
        idempotencyKey
      );
      contribIdempotencyKeyRef.current = null;
      setContributions((prev) => [res.contribution, ...prev]);
      setStorageMessage(`✔ 스토리지 기여 등록 완료 (${res.contribution.contributionId})`);
    } catch (err: any) {
      const msg = err?.problem?.detail || err?.detail || err?.message || '스토리지 기여 등록 요청 실패';
      setStorageMessage(`❌ 등록 실패: ${msg}`);
    }
  };

  const handleActivateContribution = async (id: string) => {
    try {
      const res = await activateStorageContribution(id);
      setContributions((prev) => prev.map((c) => (c.contributionId === id ? res.contribution : c)));
      setStorageMessage(`✔ 스토리지 활성화 완료 (${id})`);
    } catch (err: any) {
      const msg = err?.problem?.detail || err?.detail || err?.message || '활성화 요청 실패';
      setStorageMessage(`❌ 활성화 실패 (${id}): ${msg}`);
    }
  };

  const handleRevokeContribution = async (id: string) => {
    try {
      const res = await revokeStorageContribution(id);
      setContributions((prev) => prev.map((c) => (c.contributionId === id ? res.contribution : c)));
      setStorageMessage(`✔ 스토리지 기여 해제 완료 (${id})`);
    } catch (err: any) {
      const msg = err?.problem?.detail || err?.detail || err?.message || '기여 해제 요청 실패';
      setStorageMessage(`❌ 해제 실패 (${id}): ${msg}`);
    }
  };

  const handlePlacementPreview = async () => {
    try {
      const res = await getPoolPlacementPreview(selectedPoolId, placementReq);
      addPoolAnswer(selectedPoolId, { preview: res });
      setPoolMessage(`✔ 배치 미리보기 완료 (적격 노드: ${res.candidateCount}대)`);
    } catch (err: any) {
      const msg = err?.problem?.detail || err?.detail || err?.message || '배치 미리보기 조회 실패';
      setPoolMessage(`❌ 배치 미리보기 실패: ${msg}`);
    }
  };

  const handleCreatePlan = async () => {
    if (!planRunId.trim()) {
      setPoolMessage('❌ 분산 배치 계획 수립 실패: 유효한 승인 실행 ID(runId)를 입력해야 합니다. (위조 식별자 합성 방지)');
      return;
    }
    try {
      const res = await createPoolPlan(selectedPoolId, {
        runId: planRunId.trim(),
        strategy: planStrategy,
        shardCount: planShardCount,
        shardCpuMillicores: placementReq.cpuMillicores,
        shardRamBytes: placementReq.ramBytes,
        shardGpuDevices: placementReq.gpuDevices,
        splittableDeclared: planShardCount > 1,
      });
      addPoolAnswer(selectedPoolId, { plan: res });
      setPoolMessage(`✔ 분산 배치 계획 수립 완료 (${res.planId})`);
    } catch (err: any) {
      const msg = err?.problem?.detail || err?.detail || err?.message || '분산 배치 계획 수립 실패';
      setPoolMessage(`❌ 계획 수립 실패: ${msg}`);
    }
  };

  const handleAddMember = async () => {
    if (!memberChoice) return;
    const refusal = memberRefusal(memberChoice.id);
    if (refusal) {
      setPoolMessage(`❌ 멤버 추가 거부: 노드 '${memberChoice.hostname}'을(를) 풀에 넣을 수 없습니다 — ${refusal}`);
      return;
    }
    try {
      await addPoolMember(selectedPoolId, memberChoice.id);
      setPoolMessage(`✔ 노드 풀 멤버 추가 완료 (${memberChoice.id})`);
      // Another pool chosen since is being read; reading this one now would cancel that.
      if (chosenPoolRef.current === selectedPoolId) await loadPoolData(selectedPoolId);
    } catch (err: any) {
      const msg = err?.problem?.detail || err?.detail || err?.message || '멤버 추가 실패';
      setPoolMessage(`❌ 멤버 추가 실패: ${msg}`);
    }
  };

  const handleRemoveMember = async (nodeId: string) => {
    try {
      await removePoolMember(selectedPoolId, nodeId);
      setPoolMessage(`✔ 노드 풀 멤버 제거 완료 (${nodeId})`);
      // Another pool chosen since is being read; reading this one now would cancel that.
      if (chosenPoolRef.current === selectedPoolId) await loadPoolData(selectedPoolId);
    } catch (err: any) {
      const msg = err?.problem?.detail || err?.detail || err?.message || '멤버 제거 실패';
      setPoolMessage(`❌ 멤버 제거 실패: ${msg}`);
    }
  };

  const handleDeclineCandidate = async (id: string) => {
    try {
      await declineDiscoveryCandidate(id, '운영자 수동 거절');
      setCandidates((prev) => prev.map((c) => (c.announcementId === id ? { ...c, state: 'declined' } : c)));
      setDiscoveryMessage(`✔ 후보 거절 완료 (${id})`);
    } catch (err: any) {
      const msg = err?.problem?.detail || err?.detail || err?.message || '후보 거절 실패';
      setDiscoveryMessage(`❌ 후보 거절 실패: ${msg}`);
    }
  };

  return (
    <div
      data-testid="resource-explorer-root"
      style={{
        padding: '20px 24px',
        backgroundColor: 'var(--color-bg-surface)',
        color: 'var(--color-text-primary)',
        display: 'flex',
        flexDirection: 'column',
        gap: '20px',
        minHeight: '100%',
        minWidth: 0,
        boxSizing: 'border-box',
      }}
    >
      {/* 1. Header with System Banner */}
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '12px',
          borderBottom: '1px solid var(--color-border-subtle)',
          paddingBottom: '16px',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '14px', minWidth: 0, flexWrap: 'wrap' }}>
          <div
            style={{
              width: '44px',
              height: '44px',
              borderRadius: '12px',
              backgroundColor: 'var(--color-bg-subtle)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontSize: '1.5rem',
              border: '1px solid var(--color-border-subtle)',
              flexShrink: 0,
            }}
          >
            💻
          </div>
          <div style={{ minWidth: 0 }}>
            <h1 style={{ fontSize: '1.25rem', fontWeight: 700, margin: 0 }}>
              내 컴퓨터 (SaintVision Virtual Computer)
            </h1>
            <p
              style={{
                fontSize: '0.8125rem',
                color: 'var(--color-text-muted)',
                margin: '3px 0 0 0',
              }}
            >
              제어 평면 패브릭 탐색기 · 스토리지 기여 · 자원 풀 · 노드 텔레메트리 & 디스커버리 승인
            </p>
          </div>
        </div>

        {/* Freshness Indicator & Global Cluster Sweep Button */}
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '12px', alignItems: 'center' }}>
          <div
            role="status"
            data-testid="node-freshness-notice"
            style={{
              padding: '6px 12px',
              borderRadius: '6px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-brand-primary)',
              fontSize: '0.75rem',
              color: 'var(--color-brand-primary)',
            }}
          >
            🔄 <strong>클러스터 노드 동기화 (5초 주기)</strong>
            {lastFetchedAt && <span> · 화면 확인: {lastFetchedAt.toLocaleTimeString('ko-KR')}</span>}
          </div>

          <span
            data-testid="authenticated-heartbeat-readonly"
            style={{ padding: '6px 12px', fontSize: '0.75rem', borderRadius: '6px', backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-status-online)', border: '1px solid var(--color-status-online)' }}
          >
            기기 상태는 인증서로 확인된 하트비트만 사용합니다. 화면에서 전송하거나 스윕하지 않습니다.
          </span>
          <span
            data-testid="online-node-count"
            style={{
              fontSize: '0.75rem',
              fontWeight: 600,
              padding: '4px 10px',
              borderRadius: '999px',
              backgroundColor: 'var(--color-bg-subtle)',
              color: nodesCurrent ? 'var(--color-status-online)' : 'var(--color-status-unknown)',
              border: `1px solid ${nodesCurrent ? 'var(--color-status-online)' : 'var(--color-status-unknown)'}`,
            }}
          >
            ● 온라인: {logicalSummary.onlineNodeCount} / {logicalSummary.totalNodeCount} Nodes{nodesCurrent ? '' : ' (지금 상태는 미확인 · Not current)'}
          </span>
          {(() => {
            const config = getTrustStatusConfig(trust?.state);
            return (
              <span
                data-testid="trust-status-badge"
                role="status"
                style={{
                  fontSize: '0.75rem',
                  fontWeight: 600,
                  padding: '4px 10px',
                  borderRadius: '999px',
                  backgroundColor: config.bg,
                  color: config.color,
                  border: `1px solid ${config.border}`,
                }}
              >
                ● {config.label}
              </span>
            );
          })()}
        </div>
      </div>

      {/* Trust / Certificate Expiry Banner (ACC-09 Compliant Design Tokens Only) */}
      {(() => {
        const banner = getTrustBannerInfo(trust);
        if (!banner) return null;
        const isExpired = banner.level === 'expired';
        return (
          <div
            role={isExpired ? 'alert' : 'status'}
            data-testid="trust-expiry-banner"
            style={{
              padding: '10px 14px',
              borderRadius: '6px',
              backgroundColor: 'var(--color-bg-subtle)',
              color: isExpired ? 'var(--color-status-offline)' : 'var(--color-status-degraded)',
              border: `1px solid ${isExpired ? 'var(--color-status-offline)' : 'var(--color-status-degraded)'}`,
              fontSize: '0.8125rem',
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
            }}
          >
            <span aria-hidden="true">{isExpired ? '❌' : '⚠️'}</span>
            <strong>{banner.message}</strong>
          </div>
        );
      })()}

      {/* 2. Top-Level Operational Navigation Tabs */}
      <div
        role="tablist"
        aria-label="자원 탐색기 탭 목록"
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          gap: '8px',
          borderBottom: '1px solid var(--color-border-subtle)',
          paddingBottom: '10px',
        }}
      >
        {(
          [
            { id: 'overview', label: '🖥️ 패브릭 및 토폴로지' },
            { id: 'storage', label: '💾 스토리지 기여 원장' },
            { id: 'pools', label: '🏊 자원 풀 & 배치 계획' },
            { id: 'nodes', label: '⚙️ 노드 상세 & 라이브니스' },
            { id: 'discovery', label: '📡 디스커버리 & 후보 승인' },
          ] as const
        ).map((t, idx, arr) => {
          const active = activeTab === t.id;
          return (
            <button
              key={t.id}
              id={`tab-${t.id}`}
              type="button"
              role="tab"
              aria-selected={active}
              aria-controls={`tabpanel-${t.id}`}
              tabIndex={active ? 0 : -1}
              onClick={() => setActiveTab(t.id)}
              onKeyDown={(e) => {
                let nextIdx = -1;
                if (e.key === 'ArrowRight') {
                  e.preventDefault();
                  nextIdx = (idx + 1) % arr.length;
                } else if (e.key === 'ArrowLeft') {
                  e.preventDefault();
                  nextIdx = (idx - 1 + arr.length) % arr.length;
                } else if (e.key === 'Home') {
                  e.preventDefault();
                  nextIdx = 0;
                } else if (e.key === 'End') {
                  e.preventDefault();
                  nextIdx = arr.length - 1;
                }
                if (nextIdx >= 0) {
                  const targetTab = arr[nextIdx];
                  setActiveTab(targetTab.id);
                  const nextEl = document.getElementById(`tab-${targetTab.id}`);
                  nextEl?.focus();
                }
              }}
              style={{
                padding: '8px 16px',
                fontSize: '0.8125rem',
                fontWeight: active ? 700 : 500,
                borderRadius: '8px',
                border: '1px solid',
                borderColor: active ? 'var(--color-brand-primary)' : 'transparent',
                backgroundColor: active ? 'var(--color-bg-subtle)' : 'transparent',
                color: active ? 'var(--color-brand-primary)' : 'var(--color-text-muted)',
                cursor: 'pointer',
                transition: 'all 0.15s ease',
              }}
            >
              {t.label}
            </button>
          );
        })}
      </div>

      {/* Feedback Messages with Honest Error/Success Distinction & role="alert" */}
      {storageMessage && activeTab === 'storage' && (
        <div
          role={storageMessage.startsWith('❌') ? 'alert' : 'status'}
          data-testid={storageMessage.startsWith('❌') ? 'storage-action-error' : 'storage-action-success'}
          style={{
            padding: '8px 12px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-subtle)',
            color: storageMessage.startsWith('❌') ? 'var(--color-status-offline)' : 'var(--color-status-online)',
            border: storageMessage.startsWith('❌') ? '1px solid var(--color-status-offline)' : '1px solid var(--color-status-online)',
            fontSize: '0.75rem',
          }}
        >
          {storageMessage}
        </div>
      )}
      {poolMessage && activeTab === 'pools' && (
        <div
          role={poolMessage.startsWith('❌') ? 'alert' : 'status'}
          data-testid={poolMessage.startsWith('❌') ? 'pool-action-error' : 'pool-action-success'}
          style={{
            padding: '8px 12px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-subtle)',
            color: poolMessage.startsWith('❌') ? 'var(--color-status-offline)' : 'var(--color-brand-primary)',
            border: poolMessage.startsWith('❌') ? '1px solid var(--color-status-offline)' : '1px solid var(--color-brand-primary)',
            fontSize: '0.75rem',
          }}
        >
          {poolMessage}
        </div>
      )}
      {discoveryMessage && activeTab === 'discovery' && (
        <div
          role={discoveryMessage.startsWith('❌') || discoveryMessage.startsWith('⚠️') ? 'alert' : 'status'}
          data-testid={discoveryMessage.startsWith('❌') || discoveryMessage.startsWith('⚠️') ? 'discovery-action-error' : 'discovery-action-success'}
          style={{
            padding: '8px 12px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-subtle)',
            color: discoveryMessage.startsWith('❌') || discoveryMessage.startsWith('⚠️') ? 'var(--color-status-offline)' : 'var(--color-brand-primary)',
            border: discoveryMessage.startsWith('❌') || discoveryMessage.startsWith('⚠️') ? '1px solid var(--color-status-offline)' : '1px solid var(--color-brand-primary)',
            fontSize: '0.75rem',
          }}
        >
          {discoveryMessage}
        </div>
      )}

      {/* ======================================================================= */}
      {/* TAB 1: 패브릭 및 토폴로지 개요 (Overview)                               */}
      {/* ======================================================================= */}
      {activeTab === 'overview' && (
        <div
          role="tabpanel"
          id="tabpanel-overview"
          aria-labelledby="tab-overview"
          tabIndex={0}
          style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}
        >
          {/* Architecture Disclaimer */}
          <div
            role="alert"
            data-testid="fabric-disclaimer-banner"
            style={{
              padding: '12px 16px',
              borderRadius: '8px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-status-degraded)',
              display: 'flex',
              gap: '12px',
              alignItems: 'flex-start',
            }}
          >
            <span style={{ fontSize: '1.25rem' }}>🛡️</span>
            <div style={{ fontSize: '0.8125rem', lineHeight: 1.5 }}>
              <strong style={{ color: 'var(--color-status-degraded)' }}>
                물리 자원 분산 보존 원칙 (ADR-028 / ARCH-WEB-FABRIC-001):
              </strong>{' '}
              {logicalSummary.disclaimer}
            </div>
          </div>

          {/* Logical Unified Fabric Capacity Cards */}
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 220px), 1fr))',
              gap: '14px',
            }}
          >
            <div
              data-testid="logical-vcpu-card"
              style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '10px', border: '1px solid var(--color-border-subtle)' }}
            >
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontWeight: 600 }}>논리 vCPU 풀</div>
              <div style={{ fontSize: '1.5rem', fontWeight: 700, marginTop: '6px' }}>
                {nodesError ? (
                  <span style={{ fontSize: '1.125rem', color: 'var(--color-status-offline)' }}>조회 실패</span>
                ) : logicalKnown.cores ? (
                  <>{logicalSummary.totalCores} <span style={{ fontSize: '0.875rem', fontWeight: 400 }}>Cores</span></>
                ) : (
                  '용량 미확인'
                )}
              </div>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
                스케줄 가용: <strong data-testid="logical-vcpu-allocatable">{nodesError ? '조회 실패' : logicalKnown.allocatableCores ? `${logicalSummary.allocatableCores} Cores` : '미확인'}</strong> · 실시간 점유: <span data-testid="logical-vcpu-used">{logicalSummary.usedCores !== null ? `${logicalSummary.usedCores} Cores` : '미제공 (API 미노출)'}</span>
              </div>
            </div>

            <div
              data-testid="logical-ram-card"
              style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '10px', border: '1px solid var(--color-border-subtle)' }}
            >
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontWeight: 600 }}>논리 통합 RAM 풀</div>
              <div style={{ fontSize: '1.5rem', fontWeight: 700, marginTop: '6px' }}>
                {nodesError ? (
                  <span style={{ fontSize: '1.125rem', color: 'var(--color-status-offline)' }}>조회 실패</span>
                ) : logicalKnown.memory ? (
                  formatBytes(logicalSummary.totalMemoryBytes)
                ) : (
                  '용량 미확인'
                )}
              </div>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
                스케줄 가용: <strong data-testid="logical-ram-allocatable">{nodesError ? '조회 실패' : logicalKnown.allocatableMemory ? formatBytes(logicalSummary.allocatableMemoryBytes) : '미확인'}</strong> · 점유: <span data-testid="logical-ram-used">{logicalSummary.usedMemoryBytes !== null ? formatBytes(logicalSummary.usedMemoryBytes) : '미제공 (API 미노출)'}</span>
              </div>
            </div>

            <div
              data-testid="logical-gpu-card"
              style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '10px', border: '1px solid var(--color-border-subtle)' }}
            >
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontWeight: 600 }}>논리 가속기 풀 (GPU)</div>
              <div style={{ fontSize: '1.5rem', fontWeight: 700, marginTop: '6px' }}>
                {nodesError ? (
                  <span style={{ fontSize: '1.125rem', color: 'var(--color-status-offline)' }}>조회 실패</span>
                ) : !logicalKnown.gpu ? (
                  '장치 미확인'
                ) : logicalSummary.totalGpuCount > 0 ? (
                  <>{logicalSummary.totalGpuCount} <span style={{ fontSize: '0.875rem', fontWeight: 400 }}>장 (독립)</span></>
                ) : (
                  '없음 (0장)'
                )}
              </div>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
                총 VRAM: <strong data-testid="logical-gpu-vram">{nodesError ? '조회 실패' : logicalKnown.gpuVram ? formatBytes(logicalSummary.totalGpuVramBytes) : '미확인'}</strong>
              </div>
            </div>

            <div
              data-testid="logical-storage-card"
              style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '10px', border: '1px solid var(--color-border-subtle)' }}
            >
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontWeight: 600 }}>분산 패브릭 스토리지 (inv://)</div>
              <div style={{ fontSize: '1.5rem', fontWeight: 700, marginTop: '6px' }}>
                {nodesError ? (
                  <span style={{ fontSize: '1.125rem', color: 'var(--color-status-offline)' }}>조회 실패</span>
                ) : logicalKnown.storage ? (
                  formatBytes(logicalSummary.totalStorageBytes)
                ) : (
                  '용량 미확인'
                )}
              </div>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
                점유: <span data-testid="logical-storage-used">{logicalSummary.usedStorageBytes !== null ? formatBytes(logicalSummary.usedStorageBytes) : '미제공 (API 미노출)'}</span>
              </div>
            </div>
          </div>

          {/* Physical Node Topology */}
          <div>
            <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '8px', marginBottom: '12px' }}>
              <h2 style={{ fontSize: '0.9375rem', fontWeight: 600, margin: 0 }}>
                🖥️ 물리 노드별 실제 토폴로지 (Physical Nodes)
              </h2>
              <div role="group" aria-label="물리 노드 토폴로지 필터" style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                {(
                  [
                    { id: 'all', label: `전체 (${nodes.length})` },
                    { id: 'schedulable', label: `스케줄 가능 (${nodes.filter((n) => nodePlacement(n).state === 'ready').length})` },
                    { id: 'gpu', label: `GPU 탑재 (${nodes.filter((n) => (n.gpuCount || 0) > 0).length})` },
                    { id: 'observe', label: `관측 전용 (${nodes.filter((n) => n.observationOnly).length})` },
                  ] as const
                ).map((filter) => {
                  const active = filterMode === filter.id;
                  return (
                    <button
                      key={filter.id}
                      type="button"
                      data-testid={`filter-${filter.id}-btn`}
                      aria-pressed={active}
                      onClick={() => setFilterMode(filter.id)}
                      style={{
                        padding: '4px 8px',
                        fontSize: '0.6875rem',
                        fontWeight: active ? 600 : 500,
                        borderRadius: '6px',
                        border: '1px solid',
                        borderColor: active ? 'var(--color-brand-primary)' : 'var(--color-border-subtle)',
                        backgroundColor: active ? 'var(--color-bg-subtle)' : 'transparent',
                        color: active ? 'var(--color-brand-primary)' : 'var(--color-text-muted)',
                        cursor: 'pointer',
                      }}
                    >
                      {filter.label}
                    </button>
                  );
                })}
              </div>
            </div>

            {nodesError && (
              <div
                role="alert"
                data-testid="nodes-fetch-error-banner"
                style={{
                  padding: '16px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-offline)',
                  borderRadius: '8px',
                  color: 'var(--color-status-offline)',
                  marginBottom: '16px',
                }}
              >
                <div style={{ fontWeight: 600, fontSize: '0.8125rem' }}>
                  ⚠️ 물리 노드 레지스트리(GET /v1/nodes) {FAILURE_WORD[nodesFailure]}
                </div>
                <div style={{ fontSize: '0.75rem', marginTop: '4px' }}>
                  {nodesError}
                </div>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-status-offline)', marginTop: '4px' }}>
                  ⚠️ 주의: 노드 목록이 비어 있는 것은 클러스터 노드가 제거된 것이 아니라, 제어 평면 API 조회가 실패한 것입니다. 섣부른 노드 재등록이나 장애 조치를 수행하지 마십시오.
                </div>
                {onRetryNodes && (
                  <button
                    type="button"
                    data-testid="nodes-retry-btn"
                    onClick={() => onRetryNodes?.()}
                    style={{
                      marginTop: '10px',
                      padding: '6px 12px',
                      fontSize: '0.75rem',
                      backgroundColor: 'var(--color-bg-subtle)',
                      color: 'var(--color-text-primary)',
                      border: '1px solid var(--color-border-subtle)',
                      borderRadius: '4px',
                      cursor: 'pointer',
                    }}
                  >
                    노드 목록 재조회 (Retry)
                  </button>
                )}
              </div>
            )}

            {!nodesError && nodesState === 'loading' && (
              <div
                data-testid="nodes-loading-state"
                style={{
                  padding: '24px',
                  textAlign: 'center',
                  color: 'var(--color-text-muted)',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: '8px',
                  border: '1px solid var(--color-border-subtle)',
                }}
              >
                물리 노드 목록을 조회하는 중입니다...
              </div>
            )}

            {!nodesError && nodesState === 'idle' && (
              <div
                data-testid="nodes-idle-state"
                style={{
                  padding: '24px',
                  textAlign: 'center',
                  color: 'var(--color-text-muted)',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: '8px',
                  border: '1px solid var(--color-border-subtle)',
                }}
              >
                노드 조회가 대기 상태입니다.
              </div>
            )}

            {!nodesError && nodesState !== 'loading' && nodesState !== 'idle' && filteredNodes.length === 0 && (
              <div
                data-testid="nodes-empty-state"
                role="status"
                aria-live="polite"
                style={{
                  padding: '24px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: '8px',
                  border: '1px dashed var(--color-border-subtle)',
                  textAlign: 'center',
                }}
              >
                {nodes.length === 0 ? (
                  <>
                    <div style={{ fontWeight: 600, fontSize: '0.875rem', color: 'var(--color-text-primary)' }}>
                      ℹ️ 등록된 물리 노드가 없습니다 (정상 조회 결과: 0대).
                    </div>
                    <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '6px' }}>
                      클러스터에 등록된 활성 노드가 존재하지 않거나 현재 선택된 필터 조건에 부합하는 노드가 없습니다.
                    </div>
                  </>
                ) : (
                  <>
                    <div style={{ fontWeight: 600, fontSize: '0.875rem', color: 'var(--color-text-primary)' }}>
                      ℹ️ 현재 필터 조건에 부합하는 물리 노드가 없습니다 (전체 {nodes.length}대 중 0대 표시).
                    </div>
                    <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '6px' }}>
                      다른 토폴로지 필터를 선택하거나 전체 노드 보기로 초기화하세요.
                    </div>
                    <button
                      type="button"
                      data-testid="reset-topology-filter-btn"
                      onClick={() => setFilterMode('all')}
                      style={{
                        marginTop: '10px',
                        padding: '5px 10px',
                        fontSize: '0.75rem',
                        fontWeight: 600,
                        borderRadius: '6px',
                        backgroundColor: 'var(--color-bg-surface)',
                        color: 'var(--color-brand-primary)',
                        border: '1px solid var(--color-brand-primary)',
                        cursor: 'pointer',
                      }}
                    >
                      전체 노드 보기 ({nodes.length})
                    </button>
                  </>
                )}
              </div>
            )}

            {!nodesError && filteredNodes.length > 0 && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 280px), 1fr))', gap: '12px' }}>
                {filteredNodes.map((node) => {
                  const isSelected = selectedNodeId === node.id;
                  const isSchedulableForAllocation =
                    !node.telemetryUnavailable &&
                    !node.observationOnly &&
                    node.schedulable !== false &&
                    node.status !== 'offline' &&
                    node.status !== 'lost' &&
                    node.status !== 'retired' &&
                    node.status !== 'quarantined' &&
                    node.status !== 'unknown';
                  const hasKnownNodeAllocatable =
                    typeof node.allocatableCores === 'number' && Number.isFinite(node.allocatableCores);
                  const nodeAllocatableLabel = hasKnownNodeAllocatable
                    ? `${isSchedulableForAllocation ? node.allocatableCores : 0} 가용`
                    : '가용 미확인';
                  return (
                    <div
                      key={node.id}
                      data-testid={`node-card-${node.id}`}
                      onClick={() => {
                        setSelectedNodeId(node.id);
                        onSelectNode?.(node.id);
                      }}
                      style={{
                        padding: '14px',
                        backgroundColor: isSelected ? 'var(--color-bg-subtle)' : 'var(--color-bg-surface)',
                        borderRadius: '8px',
                        border: isSelected ? '1.5px solid var(--color-brand-primary)' : '1px solid var(--color-border-subtle)',
                        cursor: 'pointer',
                        minWidth: 0,
                      }}
                    >
                      <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'flex-start', gap: '6px' }}>
                        <div style={{ minWidth: 0 }}>
                          <div style={{ fontWeight: 600, fontSize: '0.875rem', wordBreak: 'break-word' }}>{node.hostname}</div>
                          <div style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', wordBreak: 'break-all' }}>
                            {node.id} {node.ipAddress ? `· ${node.ipAddress}` : ''}
                          </div>
                        </div>
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px', alignItems: 'center' }}>
                          {node.observationOnly && (
                            <span
                              data-testid={`observe-only-badge-${node.id}`}
                              style={{
                                fontSize: '0.6875rem',
                                fontWeight: 600,
                                padding: '2px 6px',
                                borderRadius: '4px',
                                backgroundColor: 'var(--color-bg-subtle)',
                                color: 'var(--color-status-degraded)',
                                border: '1px solid var(--color-status-degraded)',
                              }}
                            >
                              관측 전용
                            </span>
                          )}
                          {node.schedulable === false && (
                            <span
                              data-testid={`unschedulable-badge-${node.id}`}
                              style={{
                                fontSize: '0.6875rem',
                                fontWeight: 600,
                                padding: '2px 6px',
                                borderRadius: '4px',
                                backgroundColor: 'var(--color-bg-subtle)',
                                color: 'var(--color-status-offline)',
                                border: '1px solid var(--color-status-offline)',
                              }}
                            >
                              스케줄 불가
                            </span>
                          )}
                          <span
                            style={{
                              fontSize: '0.6875rem',
                              fontWeight: 600,
                              padding: '2px 6px',
                              borderRadius: '4px',
                              backgroundColor: 'var(--color-bg-subtle)',
                              border: '1px solid',
                              borderColor:
                                shownNodeStatus(node, nodesCurrent) === 'online'
                                  ? 'var(--color-status-online)'
                                  : shownNodeStatus(node, nodesCurrent) === 'active'
                                  ? 'var(--color-brand-primary)'
                                  : shownNodeStatus(node, nodesCurrent) === 'unknown'
                                  ? 'var(--color-status-unknown)'
                                  : 'var(--color-status-offline)',
                              color:
                                shownNodeStatus(node, nodesCurrent) === 'online'
                                  ? 'var(--color-status-online)'
                                  : shownNodeStatus(node, nodesCurrent) === 'active'
                                  ? 'var(--color-brand-primary)'
                                  : shownNodeStatus(node, nodesCurrent) === 'unknown'
                                  ? 'var(--color-status-unknown)'
                                  : 'var(--color-status-offline)',
                            }}
                          >
                            {shownNodeStatus(node, nodesCurrent) === 'lost' ? 'LOST (단절)' : shownNodeStatus(node, nodesCurrent) === 'unknown' ? 'UNKNOWN (미확인)' : shownNodeStatus(node, nodesCurrent) === 'quarantined' ? 'QUARANTINED (격리)' : shownNodeStatus(node, nodesCurrent).toUpperCase()}
                          </span>
                        </div>
                      </div>

                      <div data-testid={`node-placement-${node.id}`} style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)', marginTop: '8px' }}>{nodePlacementText(node)}</div>
                      <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '8px', display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 120px), 1fr))', gap: '4px' }}>
                        <div data-testid={`node-cpu-${node.id}`}>CPU: {typeof node.cpuCores === 'number' && Number.isFinite(node.cpuCores) ? `${node.cpuCores}C` : '용량 미확인'} ({nodeAllocatableLabel})</div>
                        <div data-testid={`node-ram-${node.id}`}>RAM: {formatBytes(node.memoryTotalBytes)}</div>
                        <div data-testid={`node-gpu-${node.id}`}>GPU: {typeof node.gpuCount === 'number' && Number.isFinite(node.gpuCount) ? (node.gpuCount === 0 ? '없음 (0대)' : `${node.gpuName || 'GPU'} (${node.gpuCount}대)`) : '장치 미확인'}</div>
                        <div data-testid={`node-storage-${node.id}`}>스토리지: {formatBytes(node.storageTotalBytes)}</div>
                      </div>

                      <div data-testid={`node-card-heartbeat-${node.id}`} style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
                        마지막 하트비트: {node.heartbeatAt ? new Date(node.heartbeatAt).toLocaleTimeString('ko-KR', { timeZone: 'Asia/Seoul' }) : '미관측 (Heartbeat Absent)'}
                      </div>

                      {(() => {
                        const expired = isCertificateExpired(node.certificateNotAfter);
                        const formatted = formatKstDateTime(node.certificateNotAfter);
                        return (
                          <div
                            data-testid={`node-card-cert-expiry-${node.id}`}
                            style={{
                              fontSize: '0.6875rem',
                              color: expired ? 'var(--color-status-offline)' : 'var(--color-text-muted)',
                              fontWeight: expired ? 600 : 'normal',
                              marginTop: '2px',
                            }}
                          >
                            인증서 만료 (KST): {formatted}
                            {expired && ' (만료됨)'}
                          </div>
                        );
                      })()}

                      <div
                        data-testid={`node-utilization-status-${node.id}`}
                        role="status"
                        style={{
                          marginTop: '8px',
                          padding: '4px 8px',
                          borderRadius: '4px',
                          backgroundColor: 'var(--color-bg-subtle)',
                          border: '1px solid var(--color-border-subtle)',
                          fontSize: '0.6875rem',
                          color: 'var(--color-text-muted)',
                        }}
                      >
                        📊 자원 사용률: {node.telemetryUnavailable ? '미제공 (HTTP 읽기 경로 부재)' : `CPU ${node.cpuUsagePercent ?? 0}% · RAM ${formatBytes(node.memoryUsedBytes)}`}
                      </div>

                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', marginTop: '10px', justifyContent: 'flex-end' }}>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setSelectedNodeId(node.id);
                            setActiveTab('nodes');
                          }}
                          style={{
                            padding: '4px 8px',
                            fontSize: '0.6875rem',
                            backgroundColor: 'var(--color-bg-subtle)',
                            color: 'var(--color-brand-primary)',
                            border: '1px solid var(--color-brand-primary)',
                            borderRadius: '4px',
                            cursor: 'pointer',
                          }}
                        >
                          ⚙️ 상세 진단
                        </button>
                        {onOpenTerminal && (
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              onOpenTerminal(node.id);
                            }}
                            style={{
                              padding: '4px 8px',
                              fontSize: '0.6875rem',
                              backgroundColor: 'var(--color-bg-subtle)',
                              color: 'var(--color-text-primary)',
                              border: '1px solid var(--color-border-subtle)',
                              borderRadius: '4px',
                              cursor: 'pointer',
                            }}
                          >
                            ⌨️ 터미널
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}

      {/* ======================================================================= */}
      {/* TAB 2: 스토리지 기여 원장 (Storage Contributions & Locations)            */}
      {/* ======================================================================= */}
      {activeTab === 'storage' && (
        <div
          role="tabpanel"
          id="tabpanel-storage"
          aria-labelledby="tab-storage"
          tabIndex={0}
          style={{ display: 'flex', flexDirection: 'column', gap: '20px', minWidth: 0 }}
        >
          {/* New Contribution Form */}
          <div style={{ padding: '16px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)' }}>
            <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: '0 0 12px 0' }}>
              ➕ 새 스토리지 폴더 기여 등록 (POST /v1/storage/contributions)
            </h3>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: '10px', minWidth: 0 }}>
              <div style={{ minWidth: 0 }}>
                <label style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>대상 물리 노드</label>
                {(() => {
                  const sel = contributionNode;
                  const selectedLabel = sel ? `${sel.hostname} (${sel.id})` : '';
                  return (
                    <>
                      <select
                        className="sv-select-clipped"
                        value={contributionNode?.id ?? ''}
                        data-testid="storage-node-select"
                        title={selectedLabel || undefined}
                        onChange={(e) => {
                          contribIdempotencyKeyRef.current = null;
                          setNewContribNode(e.target.value);
                        setNewContribPath('');
                        setNewContribCapacityGB('');
                        }}
                        style={{ width: '100%', minWidth: 0, maxWidth: '100%', padding: '6px 26px 6px 8px', borderRadius: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', fontSize: '0.75rem', boxSizing: 'border-box' }}
                      >
                        {nodes.map((n) => (
                          <option key={n.id} value={n.id}>
                            {n.hostname} ({n.id})
                          </option>
                        ))}
                      </select>
                      {selectedLabel && (
                        <div
                          data-testid="storage-node-selected-label"
                          style={{ marginTop: '4px', fontSize: '0.6875rem', color: 'var(--color-text-secondary)', overflowWrap: 'anywhere', wordBreak: 'break-word', maxWidth: '100%' }}
                        >
                          {selectedLabel}
                        </div>
                      )}
                    </>
                  );
                })()}
              </div>

              <div style={{ minWidth: 0 }}>
                <label style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>선택한 노드에서 제공할 실제 폴더의 절대 경로</label>
                <input
                  type="text"
                  value={newContribPath}
                  placeholder={pathExample}
                  data-testid="storage-path-input"
                  onChange={(e) => {
                    contribIdempotencyKeyRef.current = null;
                    if (!newContribNode && contributionNode) setNewContribNode(contributionNode.id);
                    setNewContribPath(e.target.value);
                  }}
                  style={{ width: '100%', padding: '6px', borderRadius: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', fontSize: '0.75rem' }}
                />
              </div>

              <div style={{ minWidth: 0 }}>
                <label style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>접근 모드</label>
                <select
                  className="sv-select-clipped"
                  value={newContribMode}
                  onChange={(e) => {
                    contribIdempotencyKeyRef.current = null;
                    setNewContribMode(e.target.value as any);
                  }}
                  style={{ width: '100%', minWidth: 0, maxWidth: '100%', padding: '6px 26px 6px 8px', borderRadius: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', fontSize: '0.75rem', boxSizing: 'border-box' }}
                >
                  <option value="read_write">읽기/쓰기 (Read/Write)</option>
                  <option value="read_only">읽기 전용 (Read Only)</option>
                </select>
              </div>

              <div>
                <label style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>제공 용량 (GiB, 모르면 비워 두세요)</label>
                <input
                  type="number"
                  data-testid="storage-capacity-input"
                  value={newContribCapacityGB}
                  onChange={(e) => {
                    contribIdempotencyKeyRef.current = null;
                    setNewContribCapacityGB(e.target.value);
                  }}
                  style={{ width: '100%', padding: '6px', borderRadius: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', fontSize: '0.75rem' }}
                />
              </div>
            </div>

            <button
              type="button"
              data-testid="register-contribution-btn"
              onClick={handleRegisterContribution}
              disabled={!canRegister}
              aria-disabled={!canRegister}
              aria-describedby={nodes.length === 0 ? 'storage-no-nodes-notice' : undefined}
              title={nodes.length === 0 ? '등록 가능한 온라인 노드가 없습니다 (운영자 조치 필요).' : '기여 등록 제출'}
              style={{
                marginTop: '12px',
                padding: '6px 14px',
                fontSize: '0.75rem',
                fontWeight: 600,
                borderRadius: '6px',
                backgroundColor: nodes.length > 0 ? 'var(--color-brand-primary-bg)' : 'var(--color-bg-subtle)',
                color: nodes.length > 0 ? 'var(--color-brand-primary-fg)' : 'var(--color-text-muted)',
                border: nodes.length > 0 ? '1px solid transparent' : '1px solid var(--color-border-subtle)',
                cursor: nodes.length > 0 ? 'pointer' : 'not-allowed',
              }}
            >
              {nodes.length > 0 ? '기여 등록 제출' : '등록 가능 노드 없음 (제출 차단)'}
            </button>
            {nodes.length === 0 && (
              <div
                id="storage-no-nodes-notice"
                role="alert"
                data-testid="storage-no-nodes-notice"
                style={{ marginTop: '8px', fontSize: '0.75rem', color: 'var(--color-status-offline)' }}
              >
                🛠️ <strong>[운영자 조치 필요]</strong>: 클러스터에 등록된 온라인 노드가 없습니다. 인프라 운영자에게 신규 노드 편입(Node 온보딩)을 요청하십시오.
              </div>
            )}
          </div>

          {/* Contributions List */}
          <div style={{ minWidth: 0 }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '8px', marginBottom: '8px' }}>
              <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: 0 }}>
                📂 등록된 스토리지 기여 목록 (GET /v1/storage/contributions) {isLoadingStorage && <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontWeight: 400 }}>(조회 중...)</span>}
              </h3>
              <button
                type="button"
                onClick={loadStorage}
                style={{ padding: '3px 8px', fontSize: '0.6875rem', backgroundColor: 'transparent', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-muted)', borderRadius: '4px', cursor: 'pointer' }}
              >
                새로고침
              </button>
            </div>

            {storageError && (
              <div
                role="alert"
                data-testid="storage-error-banner"
                style={{
                  padding: '12px 14px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-offline)',
                  borderRadius: '6px',
                  color: 'var(--color-status-offline)',
                  marginBottom: '10px',
                  fontSize: '0.75rem',
                }}
              >
                <div style={{ fontWeight: 600, fontSize: '0.8125rem' }}>⚠️ 스토리지 정보 조회 실패</div>
                <div style={{ marginTop: '2px' }}>{storageError}</div>
                <button
                  type="button"
                  data-testid="storage-retry-btn"
                  onClick={loadStorage}
                  style={{ marginTop: '6px', padding: '3px 8px', fontSize: '0.6875rem', backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-text-primary)', border: '1px solid var(--color-border-subtle)', borderRadius: '4px', cursor: 'pointer' }}
                >
                  재시도 (Retry)
                </button>
              </div>
            )}

            {!storageError && !isLoadingStorage && contributions.length === 0 && (
              <div data-testid="storage-empty-state" style={{ padding: '16px', textAlign: 'center', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '8px', color: 'var(--color-text-muted)', fontSize: '0.75rem', border: '1px solid var(--color-border-subtle)' }}>
                등록된 스토리지 기여가 없습니다. 상단 폼에서 폴더를 기여하세요.
              </div>
            )}

            {!storageError && contributions.length > 0 && (
              <div style={{ overflowX: 'auto', maxWidth: '100%' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.75rem', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', overflow: 'hidden', border: '1px solid var(--color-border-subtle)' }}>
                <thead>
                  <tr style={{ backgroundColor: 'var(--color-bg-subtle)', textAlign: 'left', color: 'var(--color-text-muted)' }}>
                    <th style={{ padding: '8px 12px' }}>기여 ID</th>
                    <th style={{ padding: '8px 12px' }}>노드</th>
                    <th style={{ padding: '8px 12px' }}>경로</th>
                    <th style={{ padding: '8px 12px' }}>모드</th>
                    <th style={{ padding: '8px 12px' }}>상태</th>
                    <th style={{ padding: '8px 12px' }}>가용 / 총용량</th>
                    <th style={{ padding: '8px 12px', textAlign: 'right' }}>조작</th>
                  </tr>
                </thead>
                <tbody>
                  {contributions.map((c) => (
                    <tr key={c.contributionId} style={{ borderBottom: '1px solid var(--color-border-subtle)' }}>
                      <td style={{ padding: '8px 12px', fontFamily: 'monospace' }}>{c.contributionId}</td>
                      <td style={{ padding: '8px 12px' }}>{c.nodeId}</td>
                      <td style={{ padding: '8px 12px' }}>{c.declaredPath}</td>
                      <td style={{ padding: '8px 12px' }}>
                        <span
                          style={{
                            padding: '2px 5px',
                            borderRadius: '3px',
                            backgroundColor: 'var(--color-bg-subtle)',
                            color: c.mode === 'read_write' ? 'var(--color-brand-primary)' : 'var(--color-text-muted)',
                            border: '1px solid var(--color-border-subtle)',
                          }}
                        >
                          {c.mode}
                        </span>
                      </td>
                      <td style={{ padding: '8px 12px' }}>
                        <span style={{ padding: '2px 5px', borderRadius: '3px', backgroundColor: 'var(--color-bg-subtle)', color: c.status === 'active' ? 'var(--color-status-online)' : 'var(--color-status-offline)', border: c.status === 'active' ? '1px solid var(--color-status-online)' : '1px solid var(--color-status-offline)' }}>
                          {c.status}
                        </span>
                      </td>
                      <td style={{ padding: '8px 12px' }}>{formatBytes(c.availableBytes)} / {formatBytes(c.capacityBytes)}</td>
                      <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                        {c.status === 'active' ? (
                          <button
                            type="button"
                            onClick={() => handleRevokeContribution(c.contributionId)}
                            style={{ padding: '2px 6px', fontSize: '0.6875rem', backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-status-offline)', border: '1px solid var(--color-status-offline)', borderRadius: '4px', cursor: 'pointer' }}
                          >
                            해제 (Revoke)
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={() => handleActivateContribution(c.contributionId)}
                            style={{ padding: '2px 6px', fontSize: '0.6875rem', backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-status-online)', border: '1px solid var(--color-status-online)', borderRadius: '4px', cursor: 'pointer' }}
                          >
                            활성화 (Activate)
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            )}
          </div>

          {/* Locations Section */}
          <div style={{ minWidth: 0 }}>
            <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: '0 0 8px 0' }}>
              📍 데이터 위치 원장 (GET /v1/storage/locations)
            </h3>
            {locations.length === 0 ? (
              <div style={{ padding: '16px', textAlign: 'center', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '8px', color: 'var(--color-text-muted)', fontSize: '0.75rem', border: '1px solid var(--color-border-subtle)' }}>
                확인된 데이터 위치 항목이 없습니다.
              </div>
            ) : (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 260px), 1fr))', gap: '10px' }}>
                {locations.map((loc) => (
                  <div key={loc.locationId} style={{ padding: '10px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '6px', border: '1px solid var(--color-border-subtle)', fontSize: '0.75rem', minWidth: 0 }}>
                    <div style={{ fontWeight: 600, color: 'var(--color-brand-primary)', wordBreak: 'break-all' }}>{loc.uri}</div>
                    <div style={{ color: 'var(--color-text-muted)', marginTop: '4px' }}>크기: {formatBytes(loc.byteSize)} · 종류: {loc.kind}</div>
                    <div style={{ color: 'var(--color-text-muted)', fontSize: '0.6875rem', marginTop: '2px', fontFamily: 'monospace', wordBreak: 'break-all' }}>SHA: {loc.checksumSha256 || '미생성'}</div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Storage Observation Section (StorageObservationView) */}
          <div
            data-testid="storage-observation-section"
            style={{ padding: '16px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)' }}
          >
            <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: '0 0 8px 0' }}>
              🔬 스토리지 샘플 무결성 관측 (StorageObservationView)
            </h3>
            <p style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', margin: '0 0 12px 0' }}>
              노드 에이전트가 기록한 스토리지 점유 증명(verify_sample) 관측 결과를 대조합니다. currentHealth는 서버 정의에 따라 "unknown"으로 보존되며, 임의의 "healthy" 상태를 합성하지 않습니다.
            </p>

            <StorageSampleRequest
              key={projectId}
              projectId={projectId}
              runId={runId}
              contributions={contributions}
              contributionsState={isLoadingStorage ? 'loading' : storageError ? 'error' : 'success'}
            />

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', marginBottom: '12px' }}>
              <input
                type="text"
                data-testid="storage-sample-req-input"
                value={sampleRequestId}
                onChange={(e) => setSampleRequestId(e.target.value)}
                placeholder="샘플 요청 ID (예: 66666666-6666-4666-8666-666666666666)"
                style={{
                  flex: 1,
                  minWidth: '180px',
                  padding: '6px 10px',
                  borderRadius: '4px',
                  backgroundColor: 'var(--color-bg-surface)',
                  border: '1px solid var(--color-border-subtle)',
                  color: 'var(--color-text-primary)',
                  fontSize: '0.75rem',
                  fontFamily: 'monospace',
                }}
              />
              <button
                type="button"
                data-testid="fetch-storage-observation-btn"
                onClick={handleFetchStorageObservation}
                disabled={isLoadingObservation || !projectId?.trim() || !runId?.trim() || !sampleRequestId.trim()}
                aria-disabled={isLoadingObservation || !projectId?.trim() || !runId?.trim() || !sampleRequestId.trim()}
                aria-describedby={(!projectId?.trim() || !runId?.trim()) ? 'storage-observation-context-warning' : undefined}
                title={(!projectId?.trim() || !runId?.trim()) ? '프로젝트 및 실행 컨텍스트가 필요합니다 (사용자 조치 필요).' : !sampleRequestId.trim() ? '샘플 요청 ID가 필요합니다.' : '샘플 관측 조회'}
                style={{
                  padding: '6px 14px',
                  fontSize: '0.75rem',
                  fontWeight: 600,
                  borderRadius: '4px',
                  backgroundColor: (!projectId?.trim() || !runId?.trim() || !sampleRequestId.trim()) ? 'var(--color-bg-subtle)' : 'var(--color-brand-primary-bg)',
                  color: (!projectId?.trim() || !runId?.trim() || !sampleRequestId.trim()) ? 'var(--color-text-muted)' : 'var(--color-brand-primary-fg)',
                  border: (!projectId?.trim() || !runId?.trim() || !sampleRequestId.trim()) ? '1px solid var(--color-border-subtle)' : '1px solid transparent',
                  cursor: (!projectId?.trim() || !runId?.trim() || !sampleRequestId.trim()) ? 'not-allowed' : 'pointer',
                }}
              >
                {isLoadingObservation ? '조회 중...' : '샘플 관측 조회'}
              </button>
            </div>

            {(!projectId?.trim() || !runId?.trim()) && (
              <div
                id="storage-observation-context-warning"
                role="alert"
                data-testid="storage-observation-context-warning"
                style={{ fontSize: '0.6875rem', color: 'var(--color-status-degraded)', marginBottom: '8px', lineHeight: '1.4' }}
              >
                <div>⚠️ 활성 프로젝트/실행(Run) 컨텍스트가 없어 스토리지 샘플 조회가 비활성화되었습니다 (근거 없는 호출 방지).</div>
                <div style={{ marginTop: '2px', color: 'var(--color-status-degraded)' }}>
                  👉 <strong>[사용자 조치 필요]</strong>: 상단 탐색기 또는 작업 공간(Workspace)에서 프로젝트 및 실행(Run)을 선택하여 컨텍스트를 활성화하십시오.
                </div>
              </div>
            )}

            {observationError && (
              <div
                role="alert"
                data-testid="storage-observation-error"
                style={{
                  padding: '8px 12px',
                  borderRadius: '6px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-offline)',
                  color: 'var(--color-status-offline)',
                  fontSize: '0.75rem',
                  marginBottom: '10px',
                }}
              >
                ❌ {observationError}
              </div>
            )}

            {/* Always mounted, so that a screen reader announces each new outcome. */}
            <div role="status" aria-live="polite" data-testid="storage-observation-outcome" style={{ fontSize: '0.75rem' }}>
              {storageObservation && (
                <div style={{ marginBottom: '8px', fontWeight: 600, color: sampleOutcome ? sampleOutcome.color : 'var(--color-status-degraded)' }}>
                  {sampleOutcome
                    ? `표본 상태: ${sampleOutcome.sampleLabel} · 증거 기록: ${sampleOutcome.evidenceLabel}`
                    : '표본 상태: 관측 결과가 없어 알 수 없음 (No sample result)'}
                </div>
              )}
            </div>

            {storageObservation && (
              <div
                data-testid="storage-observation-container"
                style={{
                  padding: '12px',
                  borderRadius: '6px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-border-subtle)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '8px',
                  fontSize: '0.75rem',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span>요청 ID: <code data-testid="storage-observation-req-id" style={{ color: 'var(--color-brand-primary)' }}>{storageObservation.requestId}</code></span>
                  <span
                    data-testid="storage-observation-status"
                    style={{
                      fontWeight: 600,
                      padding: '2px 6px',
                      borderRadius: '4px',
                      backgroundColor: 'var(--color-bg-subtle)',
                      // "recorded" only says that an answer is stored, not that the sample is good.
                      border: storageObservation.status === 'recorded' ? '1px solid var(--color-text-muted)' : '1px solid var(--color-status-degraded)',
                      color: storageObservation.status === 'recorded' ? 'var(--color-text-primary)' : 'var(--color-status-degraded)',
                    }}
                  >
                    상태: {storageObservation.status}
                  </span>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: '8px' }}>
                  <div>
                    현재 건전성:{' '}
                    <strong data-testid="storage-observation-health" style={{ color: 'var(--color-text-muted)' }}>
                      {storageObservation.currentHealth}
                    </strong>
                    <span style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', marginLeft: '4px' }}>(불변 unknown)</span>
                  </div>
                  <div>
                    운영 인수 평가:{' '}
                    <strong data-testid="storage-observation-acceptance" style={{ color: 'var(--color-text-muted)' }}>
                      {storageObservation.operationalAcceptanceAssessed ? 'true' : 'false (미평가)'}
                    </strong>
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '8px', fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>
                  <div data-testid="storage-observation-created-at">
                    요청 생성 시각: <strong>{storageObservation.createdAt}</strong>
                  </div>
                  {storageObservation.observation && (
                    <div data-testid="storage-observation-observed-at">
                      표본 관측 시각: <strong>{new Date(storageObservation.observation.observedAt * 1000).toLocaleString('ko-KR')}</strong>
                    </div>
                  )}
                </div>

                <div
                  role="status"
                  data-testid="storage-observation-health-disclaimer"
                  style={{
                    padding: '8px 12px',
                    borderRadius: '4px',
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: '1px solid var(--color-status-degraded)',
                    color: 'var(--color-status-degraded)',
                    fontSize: '0.6875rem',
                    lineHeight: '1.4',
                  }}
                >
                  ⚠️ <strong>[건강 상태 단언 유보 고지]</strong>: 위 관측 시각은 스토리지 표본 무결성 검증 시점이며 현 시점 라이브 가용성을 보증하지 않습니다. ADR-028/041 계약에 따라 <code>currentHealth: &quot;unknown&quot;</code> 및 <code>operationalAcceptanceAssessed: false</code>로 유지되며, 분산 실행 시점 재검증이 필수적입니다.
                </div>

                {storageObservation.observation && sampleOutcome ? (
                  <div
                    data-testid="storage-observation-detail"
                    style={{
                      marginTop: '6px',
                      padding: '8px',
                      borderRadius: '4px',
                      backgroundColor: 'var(--color-bg-surface)',
                      border: '1px solid var(--color-border-subtle)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: '4px',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                      <span>
                        증거 기록:{' '}
                        <strong
                          data-testid="storage-observation-integrity"
                          style={{ color: sampleOutcome.evidenceVerified ? 'var(--color-text-primary)' : 'var(--color-status-degraded)' }}
                        >
                          {sampleOutcome.evidenceLabel}
                        </strong>
                      </span>
                      <span>
                        증거 ID: <code data-testid="storage-observation-evidence">{storageObservation.observation.evidenceId}</code>
                      </span>
                    </div>
                    <div>
                      표본 상태:{' '}
                      <strong data-testid="storage-observation-sample" data-outcome={sampleOutcome.sample} style={{ color: sampleOutcome.color }}>
                        {sampleOutcome.sampleLabel}
                      </strong>
                    </div>
                    <div data-testid="storage-observation-counts" style={{ color: 'var(--color-text-muted)' }}>
                      표본수: {storageObservation.observation.sampled} · 검사: {storageObservation.observation.examined} · 불일치: {storageObservation.observation.mismatches} · 검증불가: {storageObservation.observation.unverifiable} · 미표본: {storageObservation.observation.unsampled}
                    </div>
                  </div>
                ) : (
                  <div data-testid="storage-observation-empty" style={{ color: 'var(--color-text-muted)', fontStyle: 'italic' }}>
                    관측 결과 없음 (status: {storageObservation.status})
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* ======================================================================= */}
      {/* TAB 3: 자원 풀 및 분산 배치 계획 (Pools & Placement Plans)              */}
      {/* ======================================================================= */}
      {activeTab === 'pools' && (
        <div
          role="tabpanel"
          id="tabpanel-pools"
          aria-labelledby="tab-pools"
          tabIndex={0}
          style={{ display: 'flex', flexDirection: 'column', gap: '20px', minWidth: 0, maxWidth: '100%' }}
        >
          {/* Manual Refresh & Snapshot Notice */}
          <div
            role="status"
            data-testid="pool-tab-manual-refresh-notice"
            style={{
              padding: '10px 14px',
              borderRadius: '6px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-brand-primary)',
              color: 'var(--color-brand-primary)',
              fontSize: '0.75rem',
              display: 'flex',
              flexWrap: 'wrap',
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: '8px',
            }}
          >
            <span>ℹ️ <strong>[스냅샷 모드 · 수동 갱신]</strong>: 본 탭의 자원 풀 용량 및 멤버 배치는 실시간 자동 폴링되지 않는 정적 스냅샷입니다.</span>
            <button
              type="button"
              data-testid="pool-manual-refresh-btn"
              onClick={() => { loadPoolData(selectedPoolId); loadNodeJudgements(); }}
              style={{ padding: '3px 8px', fontSize: '0.6875rem', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', borderRadius: '4px', cursor: 'pointer' }}
            >
              🔄 풀 새로고침
            </button>
          </div>

          {/* Pool Capacity Card */}
          <div style={{ padding: '16px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', minWidth: 0, maxWidth: '100%' }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '8px', marginBottom: '10px', minWidth: 0 }}>
              <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: 0, overflowWrap: 'anywhere' }}>
                🏊 풀 집계 용량 (GET /v1/pools/{poolIdShown}/capacity)
              </h3>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                <span>풀 ID:</span>
                <input
                  type="text"
                  data-testid="pool-id-input"
                  aria-label="풀 ID"
                  placeholder="풀 ID 입력"
                  value={poolIdInput}
                  onChange={(e) => setPoolIdInput(e.target.value)}
                  style={{ padding: '2px 6px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', borderRadius: '4px', fontSize: '0.75rem', width: '120px' }}
                />
              </div>
            </div>

            {!selectedPoolId && (
              <p role="status" data-testid="pool-id-needed">볼 자원 풀의 ID를 입력하면 용량과 구성원을 조회합니다.</p>
            )}

            {poolCapacityState === 'loading' && (
              <div data-testid="pool-capacity-loading" style={{ padding: '16px', textAlign: 'center', color: 'var(--color-text-muted)', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '6px', border: '1px solid var(--color-border-subtle)' }}>
                자원 풀 용량 정보를 조회 중입니다...
              </div>
            )}

            {poolCapacityState === 'error' && (
              <div role="alert" data-testid="pool-capacity-error" style={{ padding: '14px', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-status-offline)', borderRadius: '6px', color: 'var(--color-status-offline)' }}>
                <div style={{ fontWeight: 600, fontSize: '0.8125rem' }}>⚠️ 자원 풀 용량 조회 실패</div>
                <div style={{ fontSize: '0.75rem', marginTop: '2px' }}>{poolCapacityError}</div>
                <button
                  type="button"
                  data-testid="pool-capacity-retry"
                  onClick={() => loadPoolData(selectedPoolId)}
                  style={{ marginTop: '8px', padding: '4px 10px', fontSize: '0.6875rem', backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-text-primary)', border: '1px solid var(--color-border-subtle)', borderRadius: '4px', cursor: 'pointer' }}
                >
                  재시도 (Retry)
                </button>
              </div>
            )}

            {shownCapacity && poolCapacity && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', minWidth: 0 }}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))', gap: '10px' }}>
                  <div style={{ padding: '10px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '6px', border: '1px solid var(--color-border-subtle)' }}>
                    <div style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>총 제공량 (Total Offered)</div>
                    <div style={{ fontSize: '1.125rem', fontWeight: 700, color: 'var(--color-brand-primary)', marginTop: '4px' }}>
                      {poolCapacity.totalOffered.cpuMillicores / 1000}C · {formatBytes(poolCapacity.totalOffered.ramBytes)} · {poolCapacity.totalOffered.gpuDevices} GPU
                    </div>
                  </div>

                  <div style={{ padding: '10px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '6px', border: '1px solid var(--color-border-subtle)' }}>
                    <div style={{ fontSize: '0.6875rem', color: 'var(--color-status-degraded)' }}>단일 노드 최대 한도 (Largest Single)</div>
                    <div style={{ fontSize: '1.125rem', fontWeight: 700, color: 'var(--color-status-degraded)', marginTop: '4px' }}>
                      {poolCapacity.largestSingleNode.cpuMillicores / 1000}C · {formatBytes(poolCapacity.largestSingleNode.ramBytes)} · {poolCapacity.largestSingleNode.gpuDevices} GPU
                    </div>
                  </div>

                  <div style={{ padding: '10px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '6px', border: '1px solid var(--color-border-subtle)' }}>
                    <div style={{ fontSize: '0.6875rem', color: 'var(--color-status-online)' }}>현재 유휴 여유량 (Spare Now)</div>
                    <div style={{ fontSize: '1.125rem', fontWeight: 700, color: 'var(--color-status-online)', marginTop: '4px' }}>
                      {poolCapacity.spareNow.cpuMillicores / 1000}C · {formatBytes(poolCapacity.spareNow.ramBytes)} · {poolCapacity.spareNow.gpuDevices} GPU
                    </div>
                  </div>
                </div>

                {Array.isArray(poolCapacity.unmeasuredNodes) && poolCapacity.unmeasuredNodes.length > 0 && (
                  <div
                    role="status"
                    data-testid="pool-unmeasured-nodes-notice"
                    style={{
                      padding: '8px 12px',
                      borderRadius: '6px',
                      backgroundColor: 'var(--color-bg-subtle)',
                      border: '1px solid var(--color-status-degraded)',
                      color: 'var(--color-status-degraded)',
                      fontSize: '0.75rem',
                    }}
                  >
                    ⚠️ 미측정 멤버 노드({poolCapacity.unmeasuredNodes.length}대): {poolCapacity.unmeasuredNodes.join(', ')} — 실측 사용량 부재로 유휴 여유량 산정에서 보수 처리됩니다.
                  </div>
                )}

                {Object.keys(poolCapacity.excludedNodes ?? {}).length > 0 && (
                  <div role="status" data-testid="pool-excluded-nodes-notice">
                    용량 계산에서 빠진 기기:
                    <ul>
                      {Object.entries(poolCapacity.excludedNodes ?? {}).map(([id, reason]) => (
                        <li key={id}>{nodes.find((n) => n.id === id)?.hostname ?? id} — {unavailableReasonText(reason)}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {Array.isArray(poolCapacity.nodes) && poolCapacity.nodes.length > 0 && (
                  <div style={{ overflowX: 'auto', maxWidth: '100%' }}>
                    <table
                      data-testid="pool-node-breakdown-table"
                      style={{
                        width: '100%',
                        borderCollapse: 'collapse',
                        fontSize: '0.75rem',
                        backgroundColor: 'var(--color-bg-surface)',
                        borderRadius: '6px',
                        overflow: 'hidden',
                        border: '1px solid var(--color-border-strong)',
                      }}
                    >
                      <thead>
                        <tr style={{ textAlign: 'left', color: 'var(--color-text-muted)', backgroundColor: 'var(--color-bg-subtle)', borderBottom: '1px solid var(--color-border-strong)' }}>
                          <th style={{ padding: '6px 10px' }}>노드</th>
                          <th style={{ padding: '6px 10px' }}>제공량 (Offered)</th>
                          <th style={{ padding: '6px 10px' }}>사용량 (Used)</th>
                          <th style={{ padding: '6px 10px' }}>여유량 (Spare)</th>
                          <th style={{ padding: '6px 10px' }}>측정 여부</th>
                        </tr>
                      </thead>
                      <tbody>
                        {poolCapacity.nodes.map((pn) => {
                          const usage = poolNodeUsage(pn, nodeJudgements?.has(pn.nodeId) === true ||
                            nodes.find((n) => n.id === pn.nodeId)?.heartbeatAuthenticated === true);
                          return (
                          <tr key={pn.nodeId} style={{ borderBottom: '1px solid var(--color-border-strong)' }}>
                            <td style={{ padding: '6px 10px', fontWeight: 600 }}>{pn.hostname} ({pn.nodeId})</td>
                            <td style={{ padding: '6px 10px' }}>{pn.offered.cpuMillicores / 1000}C · {formatBytes(pn.offered.ramBytes)} · {pn.offered.gpuDevices} GPU</td>
                            <td style={{ padding: '6px 10px' }}>{pn.measured ? `${pn.used.cpuMillicores / 1000}C · ${formatBytes(pn.used.ramBytes)}${usage.reservedNote} · ${usage.gpuUsed}` : '미측정 (measured: false)'}</td>
                            <td style={{ padding: '6px 10px' }}>{pn.measured ? `${pn.spare.cpuMillicores / 1000}C · ${formatBytes(pn.spare.ramBytes)} · ${pn.spare.gpuDevices} GPU` : '미측정 (measured: false)'}</td>
                            <td style={{ padding: '6px 10px', color: pn.measured ? 'var(--color-status-online)' : 'var(--color-status-degraded)', fontWeight: 600 }}>
                              {pn.measured ? usage.label : '미측정 (unmeasured)'}
                            </td>
                          </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Inline Pool Action Banner */}
          {poolMessage && (
            <div
              role={poolMessage.startsWith('❌') ? 'alert' : 'status'}
              data-testid={poolMessage.startsWith('❌') ? 'pool-action-error-banner-inline' : 'pool-action-success-banner-inline'}
              style={{
                padding: '10px 14px',
                borderRadius: '6px',
                backgroundColor: 'var(--color-bg-subtle)',
                color: poolMessage.startsWith('❌') ? 'var(--color-status-offline)' : 'var(--color-brand-primary)',
                border: poolMessage.startsWith('❌') ? '1px solid var(--color-status-offline)' : '1px solid var(--color-brand-primary)',
                fontSize: '0.8125rem',
              }}
            >
              {poolMessage}
            </div>
          )}

          {/* Pool Member Management */}
          <div style={{ padding: '16px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', minWidth: 0, maxWidth: '100%' }}>
            <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: '0 0 10px 0', overflowWrap: 'anywhere' }}>
              👥 풀 멤버 노드 관리 (PUT/DELETE /v1/pools/{poolIdShown}/members/{'{node_id}'})
            </h3>
            {(() => {
              const memberLabel = (n: NodeItem) => {
                const refusal = memberRefusal(n.id);
                return `${n.hostname} (${n.id})${refusal ? ` [편입 불가 - ${refusal}]` : ''}`;
              };
              const selectedMemberLabel = memberChoice ? memberLabel(memberChoice) : '';
              return (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', marginBottom: '12px', minWidth: 0, maxWidth: '100%' }}>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', minWidth: 0, maxWidth: '100%' }}>
                    <select
                      className="sv-select-clipped"
                      value={memberChoice?.id ?? ''}
                      data-testid="pool-member-select"
                      title={selectedMemberLabel || undefined}
                      onChange={(e) => setMemberNodeToAdd(e.target.value)}
                      style={{ flex: '1 1 200px', minWidth: 0, maxWidth: '100%', padding: '6px 26px 6px 8px', borderRadius: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', fontSize: '0.75rem', boxSizing: 'border-box' }}
                    >
                      {nodes.map((n) => (
                        <option
                          key={n.id}
                          value={n.id}
                          disabled={memberRefusal(n.id) !== null}
                        >
                          {memberLabel(n)}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      data-testid="add-pool-member-btn"
                      onClick={handleAddMember}
                      disabled={!selectedPoolId}
                      style={{ padding: '6px 12px', fontSize: '0.75rem', backgroundColor: 'var(--color-brand-primary-bg)', color: 'var(--color-brand-primary-fg)', border: '1px solid transparent', borderRadius: '6px', cursor: 'pointer', flexShrink: 0 }}
                    >
                      멤버 추가
                    </button>
                  </div>
                  {selectedMemberLabel && (
                    <span
                      data-testid="pool-member-selected-label"
                      style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)', overflowWrap: 'anywhere', wordBreak: 'break-word', maxWidth: '100%' }}
                    >
                      선택 노드: {selectedMemberLabel}
                    </span>
                  )}
                </div>
              );
            })()}

            {selectedPoolId && (!shownCapacity || poolMembers.length !== shownCapacity.memberCount || poolMembers.length === 0) && (
              <div role="status" data-testid="pool-members-notice" style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)', marginBottom: '8px' }}>
                {!shownCapacity
                  ? (poolCapacityState === 'loading' ? '구성원을 확인하는 중입니다.' : '이 풀의 구성원을 확인하지 못했습니다.')
                  : poolMembers.length !== shownCapacity.memberCount
                    ? '서버가 센 구성원 수와 목록이 달라 구성원을 모두 확인하지 못했습니다.'
                    : '이 풀에는 구성원이 없습니다.'}
              </div>
            )}

            <div data-testid="pool-members" style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
              {poolMembers.map((mId) => (
                <div key={mId} style={{ display: 'flex', alignItems: 'center', gap: '6px', padding: '4px 10px', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-border-subtle)', borderRadius: '6px', fontSize: '0.75rem' }}>
                  <span>
                    🖥️ {nodes.find((n) => n.id === mId)?.hostname ?? mId}
                    {excludedMembers[mId] && ` — ${unavailableReasonText(excludedMembers[mId])}`}
                  </span>
                  <button
                    type="button"
                    data-testid={`remove-pool-member-${mId}`}
                    aria-label={`풀에서 빼기: ${mId}`}
                    onClick={() => handleRemoveMember(mId)}
                    style={{ background: 'none', border: 'none', color: 'var(--color-status-offline)', cursor: 'pointer', fontWeight: 700 }}
                  >
                    ×
                  </button>
                </div>
              ))}
            </div>
          </div>

          {/* Placement Preview & Distributed Planning */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 280px), 1fr))', gap: '14px' }}>
            {/* Preview Box */}
            <div style={{ padding: '16px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', minWidth: 0 }}>
              <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: '0 0 10px 0', overflowWrap: 'anywhere' }}>
                🔍 배치 미리보기 (GET /v1/pools/{poolIdShown}/placement-preview) · 0은 최소 요구량 없음
              </h3>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 96px), 1fr))', gap: '6px', fontSize: '0.75rem' }}>
                <div>
                  <label style={{ color: 'var(--color-text-muted)' }}>CPU (mC)</label>
                  <input
                    type="number"
                    value={placementReq.cpuMillicores}
                    onChange={(e) => setPlacementReq((p) => ({ ...p, cpuMillicores: Number(e.target.value) }))}
                    style={{ width: '100%', padding: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', borderRadius: '4px' }}
                  />
                </div>
                <div>
                  <label style={{ color: 'var(--color-text-muted)' }}>RAM (GB)</label>
                  <input
                    type="number"
                    value={placementReq.ramBytes / 1024 ** 3}
                    onChange={(e) => setPlacementReq((p) => ({ ...p, ramBytes: Number(e.target.value) * 1024 ** 3 }))}
                    style={{ width: '100%', padding: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', borderRadius: '4px' }}
                  />
                </div>
                <div>
                  <label style={{ color: 'var(--color-text-muted)' }}>GPU 장수</label>
                  <input
                    type="number"
                    value={placementReq.gpuDevices}
                    onChange={(e) => setPlacementReq((p) => ({ ...p, gpuDevices: Number(e.target.value) }))}
                    style={{ width: '100%', padding: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', borderRadius: '4px' }}
                  />
                </div>
              </div>

              <button
                type="button"
                onClick={handlePlacementPreview}
                disabled={!selectedPoolId}
                style={{ marginTop: '10px', padding: '6px 12px', fontSize: '0.75rem', backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-status-online)', border: '1px solid var(--color-status-online)', borderRadius: '6px', cursor: 'pointer', fontWeight: 600 }}
              >
                적격 노드 순위 조회
              </button>

              {placementPreview && (
                <div data-testid="placement-preview-results" style={{ marginTop: '10px', fontSize: '0.75rem' }}>
                  <div style={{ fontWeight: 600, color: 'var(--color-status-online)', marginBottom: '4px', display: 'flex', alignItems: 'center', gap: '6px' }}>
                    <span>유휴 우선 추천 노드:</span>
                    <span style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', fontWeight: 400 }}>[서버 유휴 우선 후보 순위 · 샤드 미할당]</span>
                  </div>
                  {placementPreview.candidates.map((c, idx) => {
                    const cpuCores = c.availableCpuMillicores / 1000;
                    const gpuDevices = c.availableGpuDevices;
                    const name = c.hostname || c.nodeId;
                    return (
                      <div key={c.nodeId} style={{ padding: '4px 6px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '4px', border: '1px solid var(--color-border-subtle)', marginBottom: '4px' }}>
                        {idx + 1}. <strong>{name}</strong> ({`${cpuCores}C 가용`}, {gpuDevices > 0 ? `${gpuDevices} GPU` : '0 GPU'})
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Plan Box */}
            <div style={{ padding: '16px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', minWidth: 0 }}>
              <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: '0 0 10px 0', overflowWrap: 'anywhere' }}>
                🗺️ 분산 배치 계획 수립 (POST /v1/pools/{poolIdShown}/plans)
              </h3>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 96px), 1fr))', gap: '6px', fontSize: '0.75rem' }}>
                <div>
                  <label style={{ color: 'var(--color-text-muted)' }}>Run ID</label>
                  <input
                    type="text"
                    data-testid="plan-run-id-input"
                    value={planRunId}
                    onChange={(e) => setPlanRunId(e.target.value)}
                    placeholder="승인 Run ID 입력..."
                    style={{ width: '100%', padding: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', borderRadius: '4px' }}
                  />
                </div>
                <div>
                  <label style={{ color: 'var(--color-text-muted)' }}>전략</label>
                  <select
                    value={planStrategy}
                    onChange={(e) => setPlanStrategy(e.target.value as any)}
                    style={{ width: '100%', padding: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', borderRadius: '4px' }}
                  >
                    <option value="sharded">분산 샤딩 (sharded)</option>
                    <option value="data_parallel">데이터 병렬 (data_parallel)</option>
                    <option value="single_node">단일 노드 (single_node)</option>
                  </select>
                </div>
                <div>
                  <label style={{ color: 'var(--color-text-muted)' }}>샤드 수 (Shards)</label>
                  <input
                    type="number"
                    value={planShardCount}
                    disabled={planStrategy === 'single_node'}
                    min={1}
                    onChange={(e) => setDistributedCount(Number(e.target.value))}
                    style={{ width: '100%', padding: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', borderRadius: '4px' }}
                  />
                </div>
              </div>

              <p style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)' }}>
                실행마다 계획을 한 번만 만들 수 있습니다. 요구량이 0인 자원은 여유를 확인하지 않으니 필요한 양을 먼저 입력하세요.
              </p>
              <button
                type="button"
                data-testid="create-plan-btn"
                onClick={handleCreatePlan}
                disabled={!planRunId.trim() || !selectedPoolId}
                aria-disabled={!planRunId.trim() || !selectedPoolId}
                aria-describedby={!planRunId.trim() ? 'plan-run-id-user-action-notice' : undefined}
                title={!planRunId.trim() ? '승인된 분산 실행 Run ID(planRunId)가 필요합니다 (사용자 조치 필요).' : '계획 확정 및 샤드 할당'}
                style={{
                  marginTop: '10px',
                  padding: '6px 12px',
                  fontSize: '0.75rem',
                  backgroundColor: planRunId.trim() ? 'var(--color-brand-primary-bg)' : 'var(--color-bg-subtle)',
                  color: planRunId.trim() ? 'var(--color-brand-primary-fg)' : 'var(--color-text-muted)',
                  border: planRunId.trim() ? '1px solid transparent' : '1px solid var(--color-border-subtle)',
                  borderRadius: '6px',
                  cursor: planRunId.trim() ? 'pointer' : 'not-allowed',
                }}
              >
                {planRunId.trim() ? '계획 확정 및 샤드 할당' : '승인 Run ID 필요 (생성 불가)'}
              </button>

              {!planRunId.trim() && (
                <div
                  id="plan-run-id-user-action-notice"
                  role="alert"
                  data-testid="plan-run-id-user-action-notice"
                  style={{ marginTop: '6px', fontSize: '0.6875rem', color: 'var(--color-status-degraded)' }}
                >
                  👉 <strong>[사용자 조치 필요]</strong>: 승인된 분산 실행 Run ID(예: run_...)를 입력창에 입력하면 배치 계획 생성이 활성화됩니다.
                </div>
              )}

              {planResult && (
                <div style={{ marginTop: '10px', fontSize: '0.75rem' }}>
                  <div data-testid="plan-result-message" style={{ fontWeight: 600, color: 'var(--color-brand-primary)' }}>생성된 계획: {planResult.planId}</div>
                  {planResult.placements.map((p) => (
                    <div key={p.shardIndex} style={{ padding: '3px 6px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '4px', border: '1px solid var(--color-border-subtle)', marginTop: '2px' }}>
                      샤드 #{p.shardIndex} ➔ 노드 {p.nodeId}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ======================================================================= */}
      {/* TAB 4: 노드 상세 & 라이브니스 통제 (Node Inspector & Liveness)         */}
      {/* ======================================================================= */}
      {activeTab === 'nodes' && (
        <div
          role="tabpanel"
          id="tabpanel-nodes"
          aria-labelledby="tab-nodes"
          tabIndex={0}
          style={{ display: 'flex', flexDirection: 'column', gap: '20px', minWidth: 0 }}
        >
          {/* Node Selector & Actions */}
          <div style={{ padding: '16px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '10px', minWidth: 0, maxWidth: '100%' }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px', alignItems: 'center', minWidth: 0, maxWidth: '100%' }}>
              <label style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', flexShrink: 0 }}>검사 노드:</label>
              <select
                className="sv-select-clipped"
                value={activeNodeId || ''}
                data-testid="node-selector"
                title={selectedNode ? `${selectedNode.hostname} (${selectedNode.id})` : undefined}
                onChange={(e) => setSelectedNodeId(e.target.value)}
                style={{ flex: '1 1 200px', padding: '6px 26px 6px 8px', borderRadius: '4px', backgroundColor: 'var(--color-bg-surface)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', fontSize: '0.75rem', minWidth: 0, maxWidth: '100%', boxSizing: 'border-box' }}
              >
                {nodes.map((n) => (
                  <option key={n.id} value={n.id}>
                    {n.hostname} ({n.id})
                  </option>
                ))}
              </select>
              {selectedNode && (() => {
                const expired = isCertificateExpired(selectedNode.certificateNotAfter);
                const formatted = formatKstDateTime(selectedNode.certificateNotAfter);
                return (
                  <>
                    <span
                      data-testid="node-selector-selected-label"
                      style={{
                        flexBasis: '100%',
                        fontSize: '0.75rem',
                        color: 'var(--color-text-secondary)',
                        overflowWrap: 'anywhere',
                        wordBreak: 'break-word',
                        maxWidth: '100%',
                      }}
                    >
                      {selectedNode.hostname} ({selectedNode.id})
                    </span>
                    <span
                      data-testid="selected-node-cert-expiry"
                      style={{
                        fontSize: '0.75rem',
                        color: expired ? 'var(--color-status-offline)' : 'var(--color-text-muted)',
                        fontWeight: expired ? 600 : 'normal',
                      }}
                    >
                      인증서 만료 (KST): {formatted}
                      {expired && ' (만료됨)'}
                    </span>
                  </>
                );
              })()}
            </div>

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', minWidth: 0, maxWidth: '100%' }}>
              <div data-testid="selected-node-authenticated-heartbeat" style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                {selectedNode?.heartbeatAuthenticated === true ? '마지막 인증 하트비트' : '마지막 하트비트 (인증 미확인)'}: {selectedNode?.heartbeatAt
                  ? new Date(selectedNode.heartbeatAt).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul' })
                  : '미관측'}
              </div>
            </div>
          </div>

          {/* Detailed Hardware Capabilities */}
          {isLoadingNodeDetail && (
            <div data-testid="node-detail-loading" style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-muted)', textAlign: 'center' }}>
              노드 상세 정보를 조회 중입니다...
            </div>
          )}

          {nodeDetailError && !isLoadingNodeDetail && (
            <div role="alert" data-testid="node-detail-error" style={{ padding: '14px', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-status-offline)', borderRadius: '8px', color: 'var(--color-status-offline)' }}>
              <div style={{ fontWeight: 600, fontSize: '0.8125rem' }}>⚠️ 노드 상세 정보 조회 실패</div>
              <div style={{ fontSize: '0.75rem', marginTop: '2px' }}>{nodeDetailError}</div>
              {selectedNodeId && (
                <button
                  type="button"
                  data-testid="node-detail-retry"
                  onClick={() => loadNodeDetailData(selectedNodeId)}
                  style={{ marginTop: '8px', padding: '4px 10px', fontSize: '0.6875rem', backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-text-primary)', border: '1px solid var(--color-border-subtle)', borderRadius: '4px', cursor: 'pointer' }}
                >
                  재시도 (Retry)
                </button>
              )}
            </div>
          )}

          {nodeDetail && !nodeDetailError && (
            <div style={{ padding: '16px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', minWidth: 0 }}>
              <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: '0 0 10px 0', overflowWrap: 'anywhere' }}>
                🔍 노드 상세 및 자원 역량 (GET /v1/nodes/{nodeDetail.node.nodeId}) {isLoadingNodeDetail && <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', fontWeight: 400 }}>(조회 중...)</span>}
              </h3>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '10px', fontSize: '0.75rem', marginBottom: '14px' }}>
                <div>호스트: <strong>{nodeDetail.node.hostname}</strong></div>
                <div>OS: <strong>{nodeDetail.node.osType}</strong></div>
                <div data-testid="node-detail-connection">연결: <strong>{detailNode ? nodeReportText(detailNode, nodesCurrent) : '기기 목록에 없어 확인할 수 없음'}</strong></div>
                <div data-testid="node-detail-availability">
                  {detailReason === undefined
                    ? <>등록 상태: <strong>{nodeDetail.node.status}</strong></>
                    : <>작업 배정: <strong>{detailReason === 'ready' ? '가능' : `지금은 안 됨 — ${unavailableReasonText(detailReason)}`}</strong></>}
                </div>
                <div data-testid="node-detail-last-heartbeat">
                  마지막 하트비트: <strong style={{ color: 'var(--color-brand-primary)' }}>{nodeDetail.node.lastHeartbeatAt ? new Date(nodeDetail.node.lastHeartbeatAt).toLocaleTimeString('ko-KR', { timeZone: 'Asia/Seoul' }) : '미관측 (Heartbeat Absent)'}</strong>
                </div>
                <div data-testid="node-detail-cert-expiry">
                  {(() => {
                    const cert = selectedNode?.certificateNotAfter;
                    const expired = isCertificateExpired(cert);
                    const formatted = formatKstDateTime(cert);
                    return (
                      <>
                        인증서 만료 (KST):{' '}
                        <strong
                          style={{
                            color: expired ? 'var(--color-status-offline)' : 'var(--color-brand-primary)',
                          }}
                        >
                          {formatted}
                          {expired && ' (만료됨)'}
                        </strong>
                      </>
                    );
                  })()}
                </div>
              </div>

              <div
                data-testid="capabilities-static-capacity-notice"
                role="status"
                style={{
                  padding: '8px 12px',
                  marginBottom: '12px',
                  borderRadius: '6px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-brand-primary)',
                  color: 'var(--color-brand-primary)',
                  fontSize: '0.75rem',
                  lineHeight: '1.4',
                }}
              >
                ℹ️ <strong>정적 용량과 사용률 구별 고지</strong>: 아래 원장의 수량은 노드가 등록(Enrollment) 시점에 신고한 <strong>정적 하드웨어 총용량(Total Capacity)</strong>입니다. 실시간 동적 사용량(Used Quantity)은 백엔드 내부에서만 수집되며 현재 외부에 노출되는 HTTP 읽기 라우트가 부재(미제공)하여 표시되지 않습니다.
              </div>

              <div style={{ fontWeight: 600, fontSize: '0.75rem', marginBottom: '6px', color: 'var(--color-text-muted)' }}>하드웨어 Capabilities 원장:</div>
              <div style={{ overflowX: 'auto', maxWidth: '100%' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.75rem', backgroundColor: 'var(--color-bg-surface)', borderRadius: '6px', overflow: 'hidden', border: '1px solid var(--color-border-subtle)' }}>
                <thead>
                  <tr style={{ textAlign: 'left', color: 'var(--color-text-muted)', backgroundColor: 'var(--color-bg-subtle)', borderBottom: '1px solid var(--color-border-subtle)' }}>
                    <th style={{ padding: '6px 10px' }}>종류 (Kind)</th>
                    <th style={{ padding: '6px 10px' }}>벤더 / 모델</th>
                    <th style={{ padding: '6px 10px' }}>수량</th>
                    <th style={{ padding: '6px 10px' }}>단위</th>
                    <th style={{ padding: '6px 10px' }}>분할 가능 여부</th>
                  </tr>
                </thead>
                <tbody>
                  {nodeDetail.capabilities.map((c) => (
                    <tr key={c.capabilityId} style={{ borderBottom: '1px solid var(--color-border-subtle)' }}>
                      <td style={{ padding: '6px 10px', fontWeight: 600 }}>{c.kind}</td>
                      <td style={{ padding: '6px 10px' }}>{c.vendor || '-'} {c.model || ''}</td>
                      <td style={{ padding: '6px 10px' }}>{c.totalQuantity}</td>
                      <td style={{ padding: '6px 10px' }}>{c.unit}</td>
                      <td style={{ padding: '6px 10px' }}>{c.divisible ? '예 (Divisible)' : '단일 장치'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            </div>
          )}

          {/* Kernel Resource Usage Observation (GET /v1/projects/{project}/nodes/{nodeId}/resource-usage) */}
          {projectId?.trim() && activeNodeId && (
            <div
              data-testid="node-resource-usage-section"
              style={{
                padding: '16px',
                backgroundColor: 'var(--color-bg-surface)',
                borderRadius: '8px',
                border: '1px solid var(--color-border-strong)',
                minWidth: 0,
              }}
            >
              <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '8px', marginBottom: '10px', minWidth: 0, maxWidth: '100%' }}>
                <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: 0, minWidth: 0, maxWidth: '100%', overflowWrap: 'anywhere', wordBreak: 'break-word' }}>
                  📈 커널 자원 관측 원장 (GET /v1/projects/{projectId}/nodes/{activeNodeId}/resource-usage)
                </h3>
                <button
                  type="button"
                  data-testid="node-resource-usage-refresh-btn"
                  onClick={() => loadNodeResourceUsageData(activeNodeId, projectId.trim())}
                  style={{
                    padding: '3px 8px',
                    fontSize: '0.6875rem',
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: '1px solid var(--color-border-strong)',
                    color: 'var(--color-text-primary)',
                    borderRadius: '4px',
                    cursor: 'pointer',
                  }}
                >
                  🔄 관측 새로고침
                </button>
              </div>

              {nodeResourceUsageState === 'loading' && (
                <div data-testid="node-resource-usage-loading" style={{ padding: '12px', color: 'var(--color-text-muted)', fontSize: '0.75rem' }}>
                  커널 자원 관측 정보를 조회 중입니다...
                </div>
              )}

              {nodeResourceUsageState === 'error' && (
                <div
                  role="alert"
                  data-testid="node-resource-usage-error"
                  style={{
                    padding: '10px 12px',
                    borderRadius: '6px',
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: '1px solid var(--color-status-offline)',
                    color: 'var(--color-status-offline)',
                    fontSize: '0.75rem',
                  }}
                >
                  ⚠️ 커널 자원 관측 조회 실패: {nodeResourceUsageError}
                </div>
              )}

              {nodeResourceUsage && nodeResourceUsageState === 'success' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', minWidth: 0 }}>
                  <div
                    role="status"
                    data-testid="node-resource-usage-freshness"
                    style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}
                  >
                    출처: <strong>{nodeResourceUsage.source}</strong> · 관측 기준 시각(stateAsOf):{' '}
                    <strong>{nodeResourceUsage.stateAsOf ? formatKstDateTime(nodeResourceUsage.stateAsOf) : '미관측'}</strong>
                    {' '}(단일 공통 스냅샷이 아닌 커널 기록 시점이며, 미측정 항목은 0이 아닌 미측정으로 보존됩니다)
                  </div>
                  <div style={{ overflowX: 'auto', maxWidth: '100%' }}>
                    <table
                      data-testid="node-resource-usage-table"
                      style={{
                        width: '100%',
                        borderCollapse: 'collapse',
                        fontSize: '0.75rem',
                        backgroundColor: 'var(--color-bg-surface)',
                        borderRadius: '6px',
                        overflow: 'hidden',
                        border: '1px solid var(--color-border-strong)',
                      }}
                    >
                      <thead>
                        <tr style={{ textAlign: 'left', color: 'var(--color-text-muted)', backgroundColor: 'var(--color-bg-subtle)', borderBottom: '1px solid var(--color-border-strong)' }}>
                          <th style={{ padding: '6px 10px' }}>자원 (Kind)</th>
                          <th style={{ padding: '6px 10px' }}>총용량 (Capacity)</th>
                          <th style={{ padding: '6px 10px' }}>제공량 (Offered)</th>
                          <th style={{ padding: '6px 10px' }}>점유 (Reserved)</th>
                          <th style={{ padding: '6px 10px' }}>여유 (Spare)</th>
                          <th style={{ padding: '6px 10px' }}>측정 상태</th>
                          <th style={{ padding: '6px 10px' }}>관측 시각 (KST)</th>
                        </tr>
                      </thead>
                      <tbody>
                        {nodeResourceUsage.resources.map((res) => (
                          <tr key={res.resourceId} data-testid={`node-resource-row-${res.kind}`} style={{ borderBottom: '1px solid var(--color-border-strong)' }}>
                            <td style={{ padding: '6px 10px', fontWeight: 600 }}>{res.kind} ({res.unit})</td>
                            <td style={{ padding: '6px 10px' }}>{res.capacity !== null ? (res.unit === 'bytes' ? formatBytes(res.capacity) : res.capacity) : '미확인'}</td>
                            <td style={{ padding: '6px 10px' }}>{res.offered !== null ? (res.unit === 'bytes' ? formatBytes(res.offered) : res.offered) : '미확인'}</td>
                            <td style={{ padding: '6px 10px' }}>{res.measured && res.reserved !== null ? (res.unit === 'bytes' ? formatBytes(res.reserved) : res.reserved) : '미측정'}</td>
                            <td style={{ padding: '6px 10px' }}>{res.measured && res.spare !== null ? (res.unit === 'bytes' ? formatBytes(res.spare) : res.spare) : '미측정'}</td>
                            <td style={{ padding: '6px 10px', color: res.measured ? 'var(--color-status-online)' : 'var(--color-status-degraded)', fontWeight: 600 }}>
                              {res.measured ? '실측 (measured)' : '미측정 (unmeasured)'}
                            </td>
                            <td style={{ padding: '6px 10px' }}>{res.observedAt ? formatKstDateTime(res.observedAt) : '미관측'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* ======================================================================= */}
      {/* TAB 5: 디스커버리 & 노드 승인 (Discovery & Candidate Admission)          */}
      {/* ======================================================================= */}
      {activeTab === 'discovery' && (
        <div
          role="tabpanel"
          id="tabpanel-discovery"
          aria-labelledby="tab-discovery"
          tabIndex={0}
          style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}
        >
          {/* Manual Refresh & Snapshot Notice */}
          <div
            role="status"
            data-testid="discovery-tab-manual-refresh-notice"
            style={{
              padding: '10px 14px',
              borderRadius: '6px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-brand-primary)',
              color: 'var(--color-brand-primary)',
              fontSize: '0.75rem',
              display: 'flex',
              flexWrap: 'wrap',
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: '8px',
            }}
          >
            <span>ℹ️ <strong>[스냅샷 모드 · 수동 갱신]</strong>: 승인 대기 중인 디스커버리 후보 목록은 실시간 자동 폴링되지 않는 스냅샷입니다.</span>
            <button
              type="button"
              data-testid="discovery-tab-top-refresh-btn"
              onClick={loadDiscoveryCandidates}
              style={{ padding: '3px 8px', fontSize: '0.6875rem', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-primary)', borderRadius: '4px', cursor: 'pointer' }}
            >
              🔄 후보 새로고침
            </button>
          </div>

          {/* Inline Discovery Action Banner */}
          {discoveryMessage && (
            <div
              role={discoveryMessage.startsWith('❌') || discoveryMessage.startsWith('⚠️') ? 'alert' : 'status'}
              data-testid={discoveryMessage.startsWith('❌') || discoveryMessage.startsWith('⚠️') ? 'discovery-action-error-banner-inline' : 'discovery-action-success-banner-inline'}
              style={{
                padding: '10px 14px',
                borderRadius: '6px',
                backgroundColor: 'var(--color-bg-subtle)',
                color: discoveryMessage.startsWith('❌') || discoveryMessage.startsWith('⚠️') ? 'var(--color-status-offline)' : 'var(--color-status-online)',
                border: discoveryMessage.startsWith('❌') || discoveryMessage.startsWith('⚠️') ? '1px solid var(--color-status-offline)' : '1px solid var(--color-status-online)',
                fontSize: '0.8125rem',
              }}
            >
              {discoveryMessage}
            </div>
          )}

          {/* Candidates List */}
          <div>
            <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '8px', marginBottom: '8px' }}>
              <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: 0 }}>
                📋 승인 대기 중인 디스커버리 후보 (Discovery Candidates)
              </h3>
              <button
                type="button"
                data-testid="discovery-refresh-btn"
                onClick={loadDiscoveryCandidates}
                style={{ padding: '3px 8px', fontSize: '0.6875rem', backgroundColor: 'transparent', border: '1px solid var(--color-border-subtle)', color: 'var(--color-text-muted)', borderRadius: '4px', cursor: 'pointer' }}
              >
                🔄 새로고침
              </button>
            </div>
            <div style={{ fontSize: '0.75rem', color: 'var(--color-status-degraded)', marginBottom: '8px' }}>
              * 모든 claimed* 수치는 머신 자체 보고값이며 미검증 상태(verified: false)입니다.
            </div>

            {candidatesState === 'loading' && (
              <div data-testid="discovery-loading" style={{ padding: '20px', textAlign: 'center', color: 'var(--color-text-muted)', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)' }}>
                디스커버리 후보 목록을 조회하는 중입니다...
              </div>
            )}

            {candidatesState === 'error' && (
              <div role="alert" data-testid="discovery-error-banner" style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-status-offline)', borderRadius: '8px', color: 'var(--color-status-offline)' }}>
                <div style={{ fontWeight: 600, fontSize: '0.8125rem' }}>⚠️ 디스커버리 서비스 {candidatesFailure === 'unreachable' ? '연결 오류' : FAILURE_WORD[candidatesFailure]}</div>
                <div style={{ fontSize: '0.75rem', marginTop: '2px' }}>{candidatesError}</div>
                <button
                  type="button"
                  data-testid="discovery-retry-btn"
                  onClick={loadDiscoveryCandidates}
                  style={{ marginTop: '10px', padding: '6px 12px', fontSize: '0.75rem', backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-text-primary)', border: '1px solid var(--color-border-subtle)', borderRadius: '4px', cursor: 'pointer' }}
                >
                  재시도 (Retry)
                </button>
              </div>
            )}

            {candidatesState === 'idle' && (
              <div data-testid="discovery-idle-state" style={{ padding: '20px', textAlign: 'center', color: 'var(--color-text-muted)', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)' }}>
                디스커버리 후보 조회가 대기 상태입니다.
              </div>
            )}

            {candidatesState === 'success' && candidates.length === 0 && (
              <div
                data-testid="discovery-empty-state"
                role="status"
                aria-live="polite"
                style={{
                  padding: '24px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  borderRadius: '8px',
                  border: '1px dashed var(--color-border-subtle)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '10px',
                  textAlign: 'center',
                }}
              >
                <div style={{ fontWeight: 600, fontSize: '0.875rem', color: 'var(--color-text-primary)' }}>
                  ℹ️ 승인 대기 중인 디스커버리 후보가 없습니다. (0 Candidates Pending)
                </div>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', lineHeight: '1.5', maxWidth: '680px', margin: '0 auto' }}>
                  <strong>후보 목록이 비어 있는 이유 (시스템 아키텍처 규칙):</strong><br />
                  테넌트 격리 및 무단 노드 오염 방지 정책에 따라, 운영자 CLI(<code>saint operator issue-grant</code>)를 통해 일회용 자격증명을 부여받은 노드만 디스커버리 안내 방송이 승인되어 목록에 나타납니다.
                </div>
                <div style={{ fontSize: '0.75rem', color: 'var(--color-brand-primary)', backgroundColor: 'var(--color-bg-subtle)', border: '1px solid var(--color-brand-primary)', padding: '6px 12px', borderRadius: '4px', maxWidth: '680px', margin: '0 auto' }}>
                  🛠️ <strong>[운영자 조치 필요]</strong>: 일반 사용자는 노드 자격증명을 직접 발급할 수 없습니다. 클러스터 인프라 운영자에게 머신 등록을 요청하십시오 (운영자 절차: Node 운영 런북 <code>docs/vault/20_Operations/노드 운영 런북.md</code>의 <code>saint operator issue-grant</code> 발급 절차 참조). 자격증명이 주입된 노드가 부트스트랩되면 목록에 자동 표출됩니다.
                </div>
                <div style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>
                  신규 머신 부트스트랩 및 안내 방송 수신 대기 중 · 상단 '새로고침' 버튼으로 갱신 가능
                </div>
              </div>
            )}

            {candidatesState !== 'error' && candidates.length > 0 && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 280px), 1fr))', gap: '12px' }}>
                {candidates.map((cand) => (
                <div key={cand.announcementId} style={{ padding: '14px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', minWidth: 0 }}>
                  <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'flex-start', gap: '6px' }}>
                    <div>
                      <div style={{ fontWeight: 600, fontSize: '0.875rem' }}>{cand.claimedHostname}</div>
                      <div style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>IP: {cand.sourceIp} · ID: {cand.announcementId}</div>
                    </div>
                    <span
                      style={{
                        fontSize: '0.6875rem',
                        fontWeight: 600,
                        padding: '2px 6px',
                        borderRadius: '4px',
                        backgroundColor: 'var(--color-bg-subtle)',
                        border: '1px solid',
                        borderColor:
                          cand.state === 'declined'
                            ? 'var(--color-status-offline)'
                            : 'var(--color-status-degraded)',
                        color:
                          cand.state === 'declined'
                            ? 'var(--color-status-offline)'
                            : 'var(--color-status-degraded)',
                      }}
                    >
                      {cand.state.toUpperCase()}
                    </span>
                  </div>

                  <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '8px' }}>
                    자체 보고: {cand.claimedOsType} · {cand.claimedCpuCores}C · {formatBytes(cand.claimedRamBytes)} · {cand.claimedGpuCount} GPU
                  </div>

                  {(cand.state === 'pending' || cand.state === 'candidate') && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', marginTop: '12px', justifyContent: 'flex-end' }}>
                      <button
                        type="button"
                        data-testid="decline-candidate-btn"
                        onClick={() => handleDeclineCandidate(cand.announcementId)}
                        style={{ padding: '4px 8px', fontSize: '0.6875rem', backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-status-offline)', border: '1px solid var(--color-status-offline)', borderRadius: '4px', cursor: 'pointer', maxWidth: '100%', overflowWrap: 'anywhere' }}
                      >
                        거부 (DELETE /candidates/{cand.announcementId})
                      </button>
                      <p data-testid="candidate-admission-note" style={{ margin: 0, fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                        이 화면에서는 후보를 승인할 수 없습니다. 운영자가 노드 운영 런북의 등록 절차로 연결합니다.
                      </p>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
          </div>
        </div>
      )}
    </div>
  );
};
