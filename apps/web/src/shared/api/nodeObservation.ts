import type { NodeItem, NodeStatus } from '@/contracts/types';

const metrics = ['cpuCores', 'cpuUsagePercent', 'memoryTotalBytes', 'memoryUsedBytes',
  'gpuCount', 'storageTotalBytes', 'storageUsedBytes'] as const;

/** Missing values stay unavailable; NaN is internal and never a displayed measurement. */
export function observedNode(value: object, observedAt?: unknown): NodeItem {
  // Both untrusted legacy row objects and the strict generated NodeResponse
  // enter this projection. Fields absent from the wire remain unavailable.
  const raw = value as Record<string, unknown>;
  const number = (key: string) => typeof raw[key] === 'number' && Number.isFinite(raw[key]) && raw[key] >= 0 ? raw[key] as number : Number.NaN;
  const heartbeat = raw.lastHeartbeatAt ?? raw.heartbeatAt;
  const heartbeatAge = (Date.parse(String(observedAt)) - Date.parse(String(heartbeat))) / 1000;
  const os = raw.osType ?? raw.os;
  const knownStatuses = ['online', 'degraded', 'offline', 'draining', 'enrolling', 'retired', 'active', 'quarantined'];
  const rawStatus = typeof raw.status === 'string' ? raw.status : '';
  let mappedStatus: NodeStatus;
  if (rawStatus === 'lost') {
    mappedStatus = 'lost';
  } else if (rawStatus === 'active') {
    mappedStatus = 'active';
  } else if (knownStatuses.includes(rawStatus)) {
    mappedStatus = rawStatus as NodeStatus;
  } else {
    // 계약에도 없고 뷰에도 없는 진정한 미확인 상태를 조용히 합류/정상으로 꾸미지 않고 unknown으로 명시
    mappedStatus = 'unknown';
  }
  const flag = (key: string) => typeof raw[key] === 'boolean' ? raw[key] as boolean : undefined;
  const refused = flag('schedulable') === false || flag('observationOnly') === true ||
    flag('killSwitchEngaged') === true || flag('isDraining') === true ||
    ['offline', 'lost', 'draining', 'quarantined', 'retired'].includes(rawStatus);
  const valid = metrics.every(key => Number.isFinite(number(key))) &&
    typeof heartbeat === 'string' && Number.isFinite(Date.parse(heartbeat)) &&
    (os === 'windows' || os === 'linux') && (knownStatuses.includes(rawStatus) || rawStatus === 'lost') && !!(raw.nodeId ?? raw.id) &&
    number('cpuUsagePercent') <= 100 && number('memoryUsedBytes') <= number('memoryTotalBytes') &&
    number('storageUsedBytes') <= number('storageTotalBytes') &&
    (number('gpuCount') === 0 || (Number.isFinite(number('gpuVramTotalBytes')) &&
      number('gpuVramUsedBytes') <= number('gpuVramTotalBytes')));
  return {
    id: String(raw.nodeId ?? raw.id ?? ''), hostname: String(raw.hostname ?? raw.nodeId ?? raw.id ?? ''),
    status: mappedStatus,
    os: os === 'linux' || os === 'windows' ? os : 'unknown', telemetryUnavailable: !valid || mappedStatus === 'lost',
    cpuCores: number('cpuCores'), cpuUsagePercent: number('cpuUsagePercent'),
    memoryTotalBytes: number('memoryTotalBytes'), memoryUsedBytes: number('memoryUsedBytes'),
    storageTotalBytes: number('storageTotalBytes'), storageUsedBytes: number('storageUsedBytes'),
    gpuCount: number('gpuCount'), gpuName: typeof raw.gpuName === 'string' ? raw.gpuName : undefined,
    gpuVramTotalBytes: number('gpuCount') === 0 ? 0 : number('gpuVramTotalBytes'), gpuVramUsedBytes: number('gpuCount') === 0 ? 0 : number('gpuVramUsedBytes'),
    heartbeatAt: typeof heartbeat === 'string' ? heartbeat : '',
    heartbeatAuthenticated: raw.heartbeatAuthenticated === true,
    heartbeatAgeSeconds: heartbeatAge >= 0 ? heartbeatAge : undefined,
    // A missing value is neither a permission nor a refusal.
    schedulable: valid && raw.status === 'online' && raw.schedulable === true &&
      raw.observationOnly === false && raw.killSwitchEngaged === false && raw.isDraining === false &&
      Number.isFinite(number('allocatableCores')) && Number.isFinite(number('allocatableMemoryBytes'))
      ? true : refused ? false : undefined,
    observationOnly: flag('observationOnly'),
    allocatableCores: Number.isFinite(number('allocatableCores')) ? number('allocatableCores') : undefined,
    allocatableMemoryBytes: Number.isFinite(number('allocatableMemoryBytes')) ? number('allocatableMemoryBytes') : undefined,
    isDraining: raw.isDraining === true, killSwitchEngaged: flag('killSwitchEngaged'),
    ipAddress: typeof raw.ipAddress === 'string' ? raw.ipAddress : undefined,
    certificateNotAfter:
      raw.certificateNotAfter === null || raw.certificate_not_after === null
        ? null
        : typeof (raw.certificateNotAfter ?? raw.certificate_not_after) === 'string' &&
            Number.isFinite(Date.parse((raw.certificateNotAfter ?? raw.certificate_not_after) as string))
          ? ((raw.certificateNotAfter ?? raw.certificate_not_after) as string)
          : undefined,
  };
}

/** The kernel gives work only to a Node whose authenticated heartbeat is at most this old. */
export const HEARTBEAT_FRESH_SECONDS = 15;
/** The list is read every 5 seconds; after this it no longer describes the present. */
const NODE_LIST_MAX_AGE_MS = 30_000;

export const hasFreshHeartbeat = (node: NodeItem): boolean =>
  node.heartbeatAuthenticated === true && node.heartbeatAgeSeconds !== undefined &&
  node.heartbeatAgeSeconds <= HEARTBEAT_FRESH_SECONDS;

/**
 * Null means it cannot be told: the last read failed, is old, or came without the server's clock.
 * A Node that has never reported is simply not connected; it does not hide the others.
 */
export function countConnectedNodes(
  nodes: NodeItem[], read: { failed: boolean; at: Date | null }, now = Date.now(),
): { connected: number; total: number } | null {
  if (read.failed || !read.at || now - read.at.getTime() > NODE_LIST_MAX_AGE_MS ||
      nodes.some((node) => node.heartbeatAt !== '' && node.heartbeatAgeSeconds === undefined)) return null;
  return { connected: nodes.filter(hasFreshHeartbeat).length, total: nodes.length };
}

/**
 * The status a badge may claim. The server keeps `online` until it notices the silence, so `online` is
 * shown only when the header would count this Node as connected. Other server statuses stay as they are.
 */
export function shownNodeStatus(node: NodeItem, current: boolean): NodeStatus {
  if (node.status !== 'online') return node.status;
  if (!current) return 'unknown';
  if (hasFreshHeartbeat(node)) return 'online';
  if (node.heartbeatAt === '') return 'offline';
  return node.heartbeatAgeSeconds === undefined || !node.heartbeatAuthenticated ? 'unknown' : 'offline';
}

/** Why the server gives a Node no work, in words. A listed reason does not mean the Node is disconnected. */
const UNAVAILABLE_REASONS: Record<string, string> = {
  unregistered: '실행 서버에 등록된 기기가 아님',
  withdrawn: '클러스터에서 제외된 기기',
  offline: '서버가 오프라인으로 판정함',
  draining: '작업을 비우는 중',
  quarantined: '격리됨',
  'channel-disabled': '연결 통로가 꺼졌거나 인증서가 만료됨',
  'epoch-changed': '복구 뒤 기기를 다시 확인해야 함',
  'observation-required': '현재 인증서로 보낸 상태 보고를 기다리는 중',
  'transition-pending': '인증서 교체 작업이 진행 중',
  'confirmation-required': '인증서가 바뀐 뒤 확인이 끝나지 않음',
  'operator-confirmation': '업무 목록과 연결하려면 운영자 확인이 필요함',
  'heartbeat-stale': '최근 15초 안에 받은 상태 보고가 없음',
  'project-disabled': '이 프로젝트에서 쓰도록 허용되지 않음',
  'ledger-unavailable': '기기 변경 기록을 읽지 못해 판정할 수 없음',
  'invalid-measurement': '보고한 측정값이 맞지 않음',
};

export const unavailableReasonText = (reason: string): string =>
  Object.hasOwn(UNAVAILABLE_REASONS, reason) ? UNAVAILABLE_REASONS[reason]! : `알 수 없는 이유 (${reason})`;

export interface NodePlacement { state: 'ready' | 'blocked' | 'unknown'; reason: string }

/**
 * Whether the server gives this Node new work. Only a value the server sent can block or allow;
 * without one the answer is unknown, and the server still decides when the work is requested.
 */
export function nodePlacement(node: NodeItem): NodePlacement {
  const blocked = (reason: string): NodePlacement => ({ state: 'blocked', reason });
  if (node.killSwitchEngaged === true) return blocked('비상 정지가 켜져 있어 새 작업을 시작하지 않음');
  if (node.availabilityReason && node.availabilityReason !== 'ready') return blocked(unavailableReasonText(node.availabilityReason));
  if (node.isDraining || node.status === 'draining') return blocked(UNAVAILABLE_REASONS.draining!);
  if (node.observationOnly) return blocked('관측 전용 기기 (원격 실행 프로필 없음)');
  if (node.status === 'quarantined') return blocked(UNAVAILABLE_REASONS.quarantined!);
  if (node.status === 'offline' || node.status === 'lost') return blocked(UNAVAILABLE_REASONS.offline!);
  if (node.status === 'retired') return blocked(UNAVAILABLE_REASONS.withdrawn!);
  if (node.schedulable === false) return blocked('서버가 새 작업 배정을 막음');
  if (node.availabilityReason !== 'ready' && node.schedulable !== true)
    return { state: 'unknown', reason: '서버 판정을 확인하지 못함' };
  if (node.availabilityReason === 'ready' && node.killSwitchEngaged === undefined)
    return { state: 'unknown', reason: '비상 정지 상태를 확인하지 못함' };
  return { state: 'ready', reason: '' };
}

export function nodePlacementText(node: NodeItem): string {
  const { state, reason } = nodePlacement(node);
  return state === 'ready' ? '서버 판정: 새 작업을 받을 수 있음'
    : state === 'blocked' ? `새 작업을 받지 않음: ${reason}` : `새 작업을 받을 수 있는지 모름: ${reason}`;
}

/** Why no work can start on any Node, from server values only; null when that is not established. */
export function placementStopReason(nodes: NodeItem[], listRead: boolean): string | null {
  if (nodes.length === 0) return listRead ? '이 프로젝트에서 쓸 수 있는 노드가 없습니다.' : null;
  if (nodes.some(node => node.killSwitchEngaged === true)) return '비상 정지가 켜져 있어 새 작업을 시작할 수 없습니다.';
  const placements = nodes.map(nodePlacement);
  if (placements.some(({ state }) => state !== 'blocked')) return null;
  return `쓸 수 있는 노드가 없습니다: ${[...new Set(placements.map(({ reason }) => reason))].join(', ')}`;
}

/** A capacity the server did not report is never shown as a number. */
export const measured = (value: number | undefined, digits: number, unit: string): string =>
  typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(digits)}${unit}` : '미확인';

/** `current` is false when the list this Node came from no longer describes the present. */
export function nodeReportText(node: NodeItem, current: boolean): string {
  const at = Number.isFinite(Date.parse(node.heartbeatAt)) ? new Date(node.heartbeatAt).toLocaleString('ko-KR') : '없음';
  if (current && node.heartbeatAt === '') return '연결 안 됨 · 아직 상태를 보고한 적이 없음';
  if (!current || node.heartbeatAgeSeconds === undefined) return `지금 연결됐는지 확인할 수 없음 · 마지막으로 읽은 보고 시각 ${at}`;
  if (!node.heartbeatAuthenticated) return '연결 확인 안 됨 · 현재 인증서로 보낸 상태 보고가 없음';
  return `${hasFreshHeartbeat(node) ? '연결됨' : '연결 끊김'} · 마지막 인증된 상태 보고 ${at}`;
}
