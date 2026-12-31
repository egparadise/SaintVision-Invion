import type { PoolCapacityNodeResponse } from '@/contracts/pool-capacity-response';

export interface PoolNodeUsage {
  /** Follows the RAM figure: whether the amount used also holds what is reserved. */
  reservedNote: string;
  /** The GPU part of the amount used. */
  gpuUsed: string;
  label: string;
}

/**
 * What one `measured` answer really covers. A server that judges Nodes by their signed heartbeat measures CPU and
 * RAM only, adds the reservations to them and leaves every other kind at 0. Any other server sums usage samples per
 * kind, GPU included, without reservations. The answer has no field that tells them apart, so the caller passes on
 * whether the server judged this Node by its heartbeat. A GPU amount above 0 was counted, whoever sent it.
 */
export function poolNodeUsage(node: PoolCapacityNodeResponse, judgedByHeartbeat: boolean): PoolNodeUsage {
  const reservedNote = judgedByHeartbeat ? ' (CPU·RAM은 예약한 양 포함)' : '';
  if (node.offered.gpuDevices > 0 || node.used.gpuDevices > 0 || node.spare.gpuDevices > 0) {
    return { reservedNote, gpuUsed: `${node.used.gpuDevices} GPU`, label: '실측 (measured)' };
  }
  return {
    reservedNote,
    gpuUsed: judgedByHeartbeat ? 'GPU 사용량은 측정하지 않음' : 'GPU 사용량 측정값 없음',
    label: 'CPU·RAM만 실측 (CPU and RAM measured)',
  };
}
