import React from 'react';
import { NodeItem } from '@/contracts/types';
import { measured } from '@/shared/api/nodeObservation';

export interface ResourceTopologyGraphProps {
  nodes: NodeItem[];
  selectedNodeId: string | null;
}

export const ResourceTopologyGraph: React.FC<ResourceTopologyGraphProps> = ({
  nodes,
  selectedNodeId,
}) => {
  return (
    <div
      style={{
        padding: '24px',
        backgroundColor: 'var(--color-bg-surface)',
        borderRadius: 'var(--radius-lg)',
        border: '1px solid var(--color-border-subtle)',
        boxShadow: 'var(--shadow-sm)',
        marginBottom: '28px',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '20px' }}>
        <div>
          <h3 style={{ fontSize: '1.125rem', fontWeight: 600 }}>노드 자원 토폴로지 (S05-FE)</h3>
          <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginTop: '2px' }}>
            기기가 보고한 자원과 배치 계산에서 고른 기기
          </p>
        </div>
        <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', display: 'flex', gap: '16px' }}>
          <span>🟩 선정 노드 (Winner)</span>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: '16px' }}>
        {nodes.map((node) => {
          const isSelected = node.id === selectedNodeId;

          const availableCores = measured(node.cpuCores * (1 - node.cpuUsagePercent / 100), 1, '');
          const availableRamGb = measured((node.memoryTotalBytes - node.memoryUsedBytes) / 1024 ** 3, 1, '');
          const totalRamGb = measured(node.memoryTotalBytes / 1024 ** 3, 0, ' GB');

          return (
            <div
              key={node.id}
              data-testid={`resource-topology-node-${node.id}`}
              style={{
                padding: '16px',
                borderRadius: 'var(--radius-md)',
                border: `2px solid ${isSelected ? 'var(--color-status-online)' : 'var(--color-border-subtle)'}`,
                backgroundColor: 'var(--color-bg-subtle)',
                display: 'flex',
                flexDirection: 'column',
                gap: '10px',
                position: 'relative',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                <div>
                  <div style={{ fontWeight: 700, fontSize: '0.875rem' }}>{node.hostname}</div>
                  <code style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>{node.id}</code>
                </div>
                {isSelected && (
                  <span
                    data-testid="resource-topology-selected-badge"
                    style={{
                      padding: '2px 6px',
                      borderRadius: '4px',
                      fontSize: '0.6875rem',
                      fontWeight: 700,
                      backgroundColor: 'var(--color-bg-subtle)',
                      color: 'var(--color-status-online)',
                      border: '1px solid var(--color-status-online)',
                    }}
                  >
                    1순위 배치
                  </span>
                )}
              </div>

              <div style={{ fontSize: '0.75rem', display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span style={{ color: 'var(--color-text-muted)' }}>OS:</span>
                  <strong>{node.os.toUpperCase()}</strong>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span style={{ color: 'var(--color-text-muted)' }}>CPU 가용:</span>
                  <strong>
                    {Number.isFinite(node.cpuCores) && Number.isFinite(node.cpuUsagePercent) ? `${availableCores} / ${node.cpuCores} Cores (${node.cpuUsagePercent}%)` : '미확인'}
                  </strong>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span style={{ color: 'var(--color-text-muted)' }}>RAM 가용:</span>
                  <strong>
                    {Number.isFinite(node.memoryTotalBytes) && Number.isFinite(node.memoryUsedBytes) ? `${availableRamGb} / ${totalRamGb}` : '미확인'}
                  </strong>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span style={{ color: 'var(--color-text-muted)' }}>GPU:</span>
                  <span>{node.gpuCount > 0 ? `${node.gpuName}` : node.gpuCount === 0 ? '없음' : '미확인'}</span>
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};
