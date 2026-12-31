import React, { useEffect, useMemo, useRef, useState } from 'react';
import { fabricObservation as api } from '@/shared/api/fabricObservation';
import { NodeItem } from '@/contracts/types';
import {
  ModelManifest,
} from '@/contracts/virtualFabric';
import { ModelStudioFabricWorkbench } from './ModelStudioFabricWorkbench';

export interface ModelStudioViewProps {
  projectId: string;
  clusterNodes?: NodeItem[];
  initialModel?: ModelManifest | null;
  onQueryModel?: (projectId: string, modelId: string, version: string) => Promise<any>;
  onNavigateApproval?: () => void;
}

export const REPLICA_STATUS_CONFIG = {
  healthy: {
    color: 'var(--color-status-online)',
    bg: 'var(--color-bg-subtle)',
    border: 'var(--color-status-online)',
    label: '정상 (HEALTHY)',
  },
  repairing: {
    color: 'var(--color-status-degraded)',
    bg: 'var(--color-bg-subtle)',
    border: 'var(--color-status-degraded)',
    label: '복구 중 (REPAIRING)',
  },
  missing: {
    color: 'var(--color-status-offline)',
    bg: 'var(--color-bg-subtle)',
    border: 'var(--color-status-offline)',
    label: '유실 (MISSING)',
  },
} as const;

export const MODEL_AVAILABILITY_CONFIG = {
  unknown: {
    color: 'var(--color-status-unknown)',
    bg: 'var(--color-bg-subtle)',
    border: 'var(--color-status-unknown)',
    label: '알 수 없음 (unknown) · 실행 재검증 필요 (requiresExecutionRevalidation: true)',
  },
} as const;

export function getReplicaStatusConfig(status?: string | null) {
  if (status && Object.hasOwn(REPLICA_STATUS_CONFIG, status)) {
    return REPLICA_STATUS_CONFIG[status as keyof typeof REPLICA_STATUS_CONFIG];
  }
  return {
    color: 'var(--color-status-unknown)',
    bg: 'var(--color-bg-subtle)',
    border: 'var(--color-status-unknown)',
    label: `알 수 없음 (${status || 'UNKNOWN'})`,
  };
}

export function getModelAvailabilityConfig(availability?: string | null) {
  if (availability && Object.hasOwn(MODEL_AVAILABILITY_CONFIG, availability)) {
    return MODEL_AVAILABILITY_CONFIG[availability as keyof typeof MODEL_AVAILABILITY_CONFIG];
  }
  return {
    color: 'var(--color-status-unknown)',
    bg: 'var(--color-bg-subtle)',
    border: 'var(--color-status-unknown)',
    label: `알 수 없음 (${availability || 'UNKNOWN'}) · 실행 재검증 필요 (requiresExecutionRevalidation: true)`,
  };
}

function formatBytes(bytes: number): string {
  if (bytes === 0) return '0 B';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return `${(bytes / Math.pow(k, i)).toFixed(1)} ${sizes[i]}`;
}

export const ModelStudioView: React.FC<ModelStudioViewProps> = ({
  projectId,
  clusterNodes = [],
  initialModel = null,
  onQueryModel,
  onNavigateApproval,
}) => {
  const [modelId, setModelId] = useState('');
  const [version, setVersion] = useState('');
  const [result, setResult] = useState<any | null>(initialModel);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const request = useRef<AbortController | null>(null);

  const clear = () => {
    request.current?.abort();
    setResult(initialModel);
    setError('');
    setLoading(false);
  };

  useEffect(() => {
    clear();
    setModelId('');
    setVersion('');
    return () => request.current?.abort();
  }, [projectId]);

  const query = async () => {
    clear();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    try {
      if (onQueryModel) {
        const value = await onQueryModel(projectId, modelId, version);
        if (!controller.signal.aborted) setResult(value);
      } else {
        const value = await api.model(projectId, modelId, version, controller.signal);
        if (!controller.signal.aborted) setResult(value);
      }
    } catch {
      if (!controller.signal.aborted) {
        setError('모델 기록을 조회할 수 없습니다. 프로젝트 권한과 모델 ID·버전을 확인하세요.');
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  };

  // Only recognize ModelManifest when genuine shards array is provided
  const modelManifest: ModelManifest | null = useMemo(() => {
    if (!result) return null;
    if (result.shards && Array.isArray(result.shards) && result.shards.length > 0) {
      return result as ModelManifest;
    }
    return null;
  }, [result]);


  return (
    <section
      style={{
        padding: '16px',
        overflow: 'auto',
        height: '100%',
        width: '100%',
        maxWidth: '100%',
        minWidth: 0,
        boxSizing: 'border-box',
        backgroundColor: 'var(--color-bg-canvas)',
        color: 'var(--color-text-primary)',
        display: 'flex',
        flexDirection: 'column',
        gap: '20px',
      }}
      aria-label="모델 기록 조회"
    >
      <div>
        <h2 style={{ margin: '0 0 8px 0', fontSize: '1.25rem', fontWeight: 700 }}>
          모델 기록 조회
        </h2>
        <p style={{ margin: '0 0 4px 0', fontSize: '0.875rem', color: 'var(--color-text-secondary)' }}>
          프로젝트: <strong>{projectId}</strong>
        </p>
        <p style={{ margin: 0, fontSize: '0.8125rem', color: 'var(--color-text-muted)' }}>
          정확한 모델 ID와 버전으로 과거 커밋 기록을 조회합니다.
        </p>
      </div>

      <form
        onSubmit={(event) => {
          event.preventDefault();
          void query();
        }}
        style={{
          display: 'flex',
          gap: '12px',
          alignItems: 'center',
          flexWrap: 'wrap',
          padding: '12px 16px',
          backgroundColor: 'var(--color-bg-surface)',
          borderRadius: '8px',
          border: '1px solid var(--color-border-subtle)',
          boxSizing: 'border-box',
          maxWidth: '100%',
          minWidth: 0,
        }}
      >
        <label style={{ fontSize: '0.8125rem', color: 'var(--color-text-secondary)', maxWidth: '100%', minWidth: 0 }}>
          모델 ID{' '}
          <input
            data-testid="model-id-input"
            value={modelId}
            maxLength={30}
            onChange={(event) => {
              clear();
              setModelId(event.target.value);
            }}
            style={{
              padding: '6px 10px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-subtle)',
              borderRadius: '4px',
              color: 'var(--color-text-primary)',
              maxWidth: '100%',
              boxSizing: 'border-box',
            }}
          />
        </label>
        <label style={{ fontSize: '0.8125rem', color: 'var(--color-text-secondary)', maxWidth: '100%', minWidth: 0 }}>
          버전{' '}
          <input
            data-testid="model-version-input"
            value={version}
            maxLength={64}
            onChange={(event) => {
              clear();
              setVersion(event.target.value);
            }}
            style={{
              padding: '6px 10px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-subtle)',
              borderRadius: '4px',
              color: 'var(--color-text-primary)',
              maxWidth: '100%',
              boxSizing: 'border-box',
            }}
          />
        </label>
        <button
          data-testid="query-model-btn"
          disabled={!projectId || !modelId || !version || loading}
          style={{
            padding: '6px 14px',
            backgroundColor: 'var(--color-brand-primary-bg)',
            color: 'var(--color-brand-primary-fg)',
            border: 'none',
            borderRadius: '4px',
            cursor: loading ? 'not-allowed' : 'pointer',
            fontWeight: 600,
          }}
        >
          기록 조회
        </button>
      </form>

      {loading && <p role="status" style={{ color: 'var(--color-brand-hover)' }}>조회 중…</p>}
      {error && <p role="alert" style={{ color: 'var(--color-status-offline)' }}>{error}</p>}

      {result && (
        <article
          data-testid="model-manifest-article"
          style={{
            padding: '16px',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: '8px',
            border: '1px solid var(--color-border-subtle)',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
            boxSizing: 'border-box',
            maxWidth: '100%',
            minWidth: 0,
            overflowWrap: 'anywhere',
          }}
        >
          <h3 style={{ margin: 0, fontSize: '1.125rem' }}>
            {result.modelId} · {result.version}
          </h3>
          <p data-testid="model-committed-at" style={{ margin: 0, fontSize: '0.8125rem', color: 'var(--color-text-secondary)' }}>
            커밋 시각: {result.committedAt ? result.committedAt : '미관측 (CommittedAt Absent)'}
          </p>
          <p style={{ margin: 0, fontSize: '0.8125rem', color: 'var(--color-text-secondary)', fontFamily: 'monospace', overflowWrap: 'anywhere' }}>
            Manifest SHA-256: {result.manifestHash || result.contentHash}
          </p>
          <p style={{ margin: 0, fontSize: '0.8125rem', color: 'var(--color-text-secondary)' }}>
            원본 Run: {result.sourceRunId ? result.sourceRunId : '미지정 (Run ID Absent)'}
          </p>
          <p style={{ margin: 0, fontSize: '0.8125rem', color: 'var(--color-text-secondary)' }}>
            {result.format} · {result.totalBytes} bytes · {result.shardCount || result.shards?.length || 1} shards
          </p>
          <p style={{ margin: 0, fontSize: '0.8125rem', color: 'var(--color-text-secondary)' }}>
            라이선스: {result.licensePolicy} · 분류: {result.classification}
          </p>
          {(() => {
            const availCfg = getModelAvailabilityConfig(result.currentAvailability);
            return (
              <p
                data-testid="model-availability-status"
                style={{
                  margin: 0,
                  fontSize: '0.8125rem',
                  color: availCfg.color,
                }}
              >
                현재 가용성: {availCfg.label}
              </p>
            );
          })()}
          <p
            data-testid="model-verification-notice"
            role="status"
            style={{
              margin: 0,
              fontSize: '0.8125rem',
              color: 'var(--color-status-degraded)',
            }}
          >
            무결성 상태: 검증 라우트 부재 (내부 verify만 존재) · 실행 재검증 필요 (requiresExecutionRevalidation: true)
            <br />
            <span style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)' }}>
              ℹ️ <strong>[제품 기능 미제공 (원격 검증 라우트 부재)]</strong>: 원격 HTTP 모델 검증 API는 현재 백엔드에서 서빙되지 않으며 커널 내부 검증만 존재합니다. 모델 무결성을 갱신하려면 작업 공간 실행(Run)을 통해 재검증을 수행하십시오.
            </span>
          </p>
        </article>
      )}

      {/* Unobserved Shards Notice when queried without shards */}
      {result && (!modelManifest || !modelManifest.shards || modelManifest.shards.length === 0) && (
        <div
          data-testid="unobserved-shards-notice"
          role="status"
          style={{
            padding: '12px 16px',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: '8px',
            border: '1px solid var(--color-border-subtle)',
            color: 'var(--color-text-secondary)',
            fontSize: '0.8125rem',
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <span>ℹ️ (개별 샤드 및 per-shard 복제본 건강 관측 데이터가 백엔드에 부재합니다. 실행 재검증 후 수집됩니다.)</span>
        </div>
      )}

      {/* Shard & Replica Fabric Matrix */}
      {modelManifest && modelManifest.shards && modelManifest.shards.length > 0 && (
        <section
          data-testid="shards-matrix-section"
          style={{
            padding: '16px',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: '8px',
            border: '1px solid var(--color-border-subtle)',
            display: 'flex',
            flexDirection: 'column',
            gap: '12px',
          }}
        >
          <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 600 }}>
            샤드 및 복제본 패브릭 매트릭스 (Shard & Replica Matrix)
          </h3>

          <div style={{ overflowX: 'auto' }}>
            <table
              data-testid="shards-table"
              style={{
                width: '100%',
                borderCollapse: 'collapse',
                fontSize: '0.8125rem',
                textAlign: 'left',
              }}
            >
              <thead>
                <tr style={{ borderBottom: '1px solid var(--color-border-subtle)', color: 'var(--color-text-secondary)' }}>
                  <th style={{ padding: '8px' }}>샤드 #</th>
                  <th style={{ padding: '8px' }}>바이트 범위</th>
                  <th style={{ padding: '8px' }}>레이어</th>
                  <th style={{ padding: '8px' }}>크기</th>
                  <th style={{ padding: '8px' }}>복제본 상태</th>
                </tr>
              </thead>
              <tbody>
                {modelManifest.shards.map((shard) => {
                  const healthyReplicas = shard.replicas.filter((r) => r.status === 'healthy').length;
                  const isDegraded = healthyReplicas < 2 || shard.replicas.some((r) => r.status !== 'healthy');

                  return (
                    <tr
                      key={shard.shardIndex}
                      data-testid={`shard-row-${shard.shardIndex}`}
                      style={{ borderBottom: '1px solid var(--color-border-subtle)' }}
                    >
                      <td style={{ padding: '8px', fontWeight: 600 }}>Shard {shard.shardIndex}</td>
                      <td style={{ padding: '8px', fontFamily: 'monospace' }}>{shard.byteRange}</td>
                      <td style={{ padding: '8px' }}>{shard.layers}</td>
                      <td style={{ padding: '8px' }}>{formatBytes(shard.sizeBytes)}</td>
                      <td style={{ padding: '8px' }}>
                        <div style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
                          {shard.replicas.map((r) => {
                            const repCfg = getReplicaStatusConfig(r.status);
                            return (
                              <span
                                key={r.nodeId}
                                data-testid={`replica-status-${r.nodeId}`}
                                style={{
                                  padding: '2px 6px',
                                  borderRadius: '4px',
                                  fontSize: '0.6875rem',
                                  backgroundColor: repCfg.bg,
                                  border: `1px solid ${repCfg.border}`,
                                  color: repCfg.color,
                                }}
                              >
                                {r.nodeHostname}: {r.status}
                              </span>
                            );
                          })}
                          {isDegraded && (
                            <span
                              data-testid="shard-degradation-badge"
                              role="alert"
                              style={{
                                padding: '2px 6px',
                                borderRadius: '4px',
                                fontSize: '0.6875rem',
                                backgroundColor: 'var(--color-bg-subtle)',
                                border: '1px solid var(--color-status-degraded)',
                                color: 'var(--color-status-degraded)',
                                fontWeight: 600,
                              }}
                            >
                              저하 ({healthyReplicas}/2)
                            </span>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <ModelStudioFabricWorkbench
        projectId={projectId}
        clusterNodes={clusterNodes}
        activeModelId={result?.modelId ?? ''}
        activeVersion={result?.version ?? ''}
        onNavigateApproval={onNavigateApproval}
      />
    </section>
  );
};
