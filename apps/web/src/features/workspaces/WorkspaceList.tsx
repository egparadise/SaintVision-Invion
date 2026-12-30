import React, { useRef } from 'react';
import { WorkspaceItem, NodeItem, WorkspaceStatusName } from '@/contracts/types';
import { Button } from '@/shared/ui/Button';
import { generateIdempotencyKey } from '@/shared/api/modelRegistryObservation';

export const WORKSPACE_STATUS_CONFIG = {
  ready: {
    label: '준비 완료 (Ready)',
    bg: 'var(--color-bg-subtle)',
    color: 'var(--color-status-online)',
    border: 'var(--color-status-online)',
  },
  provisioning: {
    label: '프로비저닝 중 (Provisioning)',
    bg: 'var(--color-bg-subtle)',
    color: 'var(--color-status-degraded)',
    border: 'var(--color-status-degraded)',
  },
  suspended: {
    label: '일시 중단 (Suspended)',
    bg: 'var(--color-bg-subtle)',
    color: 'var(--color-text-muted)',
    border: 'var(--color-border-subtle)',
  },
  deleting: {
    label: '삭제 중 (Deleting)',
    bg: 'var(--color-bg-subtle)',
    color: 'var(--color-status-offline)',
    border: 'var(--color-status-offline)',
  },
  deleted: {
    label: '삭제됨 (Deleted)',
    bg: 'var(--color-bg-subtle)',
    color: 'var(--color-text-muted)',
    border: 'var(--color-border-subtle)',
  },
} as const satisfies Record<WorkspaceStatusName, { label: string; bg: string; color: string; border: string }>;

export function getWorkspaceStatusConfig(status: unknown): { label: string; bg: string; color: string; border: string } {
  if (status && typeof status === 'string' && Object.hasOwn(WORKSPACE_STATUS_CONFIG, status)) {
    return WORKSPACE_STATUS_CONFIG[status as keyof typeof WORKSPACE_STATUS_CONFIG];
  }
  const raw = status ? String(status) : '';
  return {
    label: raw ? `UNKNOWN (${raw})` : 'UNKNOWN',
    bg: 'var(--color-bg-subtle)',
    color: 'var(--color-status-unknown)',
    border: 'var(--color-status-unknown)',
  };
}

export interface WorkspaceListProps {
  workspaces: WorkspaceItem[];
  nodes: NodeItem[];
  isLoading?: boolean;
  errorMessage?: string;
  onCreateWorkspace: () => void;
  onSelectWorkspace: (workspaceId: string) => void;
  onOpenStudio?: (workspaceId: string) => void;
  onRetryReady?: (workspaceId: string, idempotencyKey: string) => Promise<void>;
  retryingWorkspaceId?: string | null;
  retryErrorByWorkspace?: Record<string, string>;
}

export const WorkspaceList: React.FC<WorkspaceListProps> = ({
  workspaces,
  nodes,
  isLoading = false,
  errorMessage,
  onCreateWorkspace,
  onSelectWorkspace,
  onOpenStudio,
  onRetryReady,
  retryingWorkspaceId = null,
  retryErrorByWorkspace = {},
}) => {
  const retryKeyMapRef = useRef<Map<string, string>>(new Map());

  const getNodeHostname = (nodeId: string | null) => {
    if (!nodeId) return '미할당 (Unassigned)';
    return nodes.find((n) => n.id === nodeId)?.hostname || nodeId;
  };

  const handleRetryClick = async (workspaceId: string) => {
    if (!onRetryReady) return;
    let key = retryKeyMapRef.current.get(workspaceId);
    if (!key) {
      key = generateIdempotencyKey('wsprdy');
      retryKeyMapRef.current.set(workspaceId, key);
    }
    try {
      await onRetryReady(workspaceId, key);
      retryKeyMapRef.current.delete(workspaceId);
    } catch {
      // Keep the same idempotency key for safe retries of the same transition intent
    }
  };

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '24px' }}>
        <div>
          <h2 style={{ fontSize: '1.25rem', fontWeight: 600 }}>격리 Workspace 관리 (S03-FE)</h2>
          <p style={{ fontSize: '0.875rem', color: 'var(--color-text-muted)', marginTop: '4px' }}>
            프로젝트 작업공간 인벤토리 및 저장소 준비 상태 관측
          </p>
        </div>
        <Button variant="primary" size="md" onClick={onCreateWorkspace} data-testid="workspace-create-open-btn">
          + 새 Workspace 생성
        </Button>
      </div>

      {errorMessage && (
        <div
          role="alert"
          data-testid="workspace-error-banner"
          style={{
            padding: '12px 16px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-offline)',
            borderRadius: 'var(--radius-md)',
            color: 'var(--color-status-offline)',
            fontSize: '0.875rem',
            marginBottom: '16px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span aria-hidden="true">⚠️</span>
            <strong style={{ color: 'var(--color-status-offline)' }}>작업공간 오류</strong>
          </div>
          <p style={{ marginTop: '4px', color: 'var(--color-text-primary)' }}>{errorMessage}</p>
        </div>
      )}

      {isLoading ? (
        <div
          data-testid="workspaces-loading-state"
          style={{
            padding: '40px',
            textAlign: 'center',
            color: 'var(--color-text-muted)',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: 'var(--radius-lg)',
            border: '1px solid var(--color-border-subtle)',
          }}
        >
          작업공간 목록을 조회하는 중입니다...
        </div>
      ) : workspaces.length === 0 ? (
        <div
          data-testid="workspaces-empty-state"
          role="status"
          aria-live="polite"
          style={{
            padding: '40px',
            textAlign: 'center',
            backgroundColor: 'var(--color-bg-surface)',
            borderRadius: 'var(--radius-lg)',
            border: '1px dashed var(--color-border-subtle)',
          }}
        >
          <div style={{ fontSize: '1.5rem', marginBottom: '8px' }}>📂</div>
          <h3 style={{ fontSize: '1rem', fontWeight: 600, color: 'var(--color-text-primary)' }}>
            등록된 작업공간이 없습니다 (정상 조회 결과: 0개).
          </h3>
          <p style={{ color: 'var(--color-text-muted)', fontSize: '0.8125rem', marginTop: '4px' }}>
            프로젝트에 연결된 Workspace가 존재하지 않습니다. 상단 '+ 새 Workspace 생성' 버튼으로 격리 작업공간을 프로비저닝하십시오.
          </p>
          <Button variant="secondary" size="sm" onClick={onCreateWorkspace} style={{ marginTop: '16px' }}>
            + 새 Workspace 생성하기
          </Button>
        </div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: '16px' }}>
          {workspaces.map((wsp) => {
            const cfg = getWorkspaceStatusConfig(wsp.status);
            const canRetryReady =
              wsp.status === 'provisioning' &&
              Boolean(onRetryReady) &&
              (!wsp.allowedNext || wsp.allowedNext.includes('ready'));
            const isRetryingThis = retryingWorkspaceId === wsp.id;
            const retryErr = retryErrorByWorkspace[wsp.id];

            return (
              <div
                key={wsp.id}
                role="button"
                tabIndex={0}
                aria-label={`작업공간 ${wsp.name} 선택`}
                data-testid={`workspace-card-${wsp.id}`}
                onClick={(e) => {
                  if (e.target !== e.currentTarget && (e.target as HTMLElement).closest('button')) return;
                  onSelectWorkspace(wsp.id);
                }}
                onKeyDown={(e) => {
                  if (e.target !== e.currentTarget) return;
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    onSelectWorkspace(wsp.id);
                  }
                }}
                style={{
                  padding: '20px',
                  backgroundColor: 'var(--color-bg-surface)',
                  borderRadius: 'var(--radius-lg)',
                  border: '1px solid var(--color-border-subtle)',
                  boxShadow: 'var(--shadow-sm)',
                  cursor: 'pointer',
                  transition: 'border-color 0.2s, transform 0.15s',
                }}
                onMouseEnter={(e) => {
                  e.currentTarget.style.borderColor = 'var(--color-brand-primary)';
                  e.currentTarget.style.transform = 'translateY(-2px)';
                }}
                onMouseLeave={(e) => {
                  e.currentTarget.style.borderColor = 'var(--color-border-subtle)';
                  e.currentTarget.style.transform = 'translateY(0)';
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '12px' }}>
                  <div>
                    <h3 style={{ fontSize: '1rem', fontWeight: 600 }}>{wsp.name}</h3>
                    <code style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>{wsp.id}</code>
                  </div>
                  <span
                    data-testid={`wsp-status-${wsp.id}`}
                    style={{
                      padding: '2px 8px',
                      borderRadius: 'var(--radius-sm)',
                      fontSize: '0.6875rem',
                      fontWeight: 600,
                      backgroundColor: cfg.bg,
                      color: cfg.color,
                      border: `1px solid ${cfg.border}`,
                    }}
                  >
                    {cfg.label}
                  </span>
                </div>

                {wsp.status === 'ready' && (
                  <div
                    data-testid={`wsp-readiness-note-${wsp.id}`}
                    style={{
                      fontSize: '0.75rem',
                      color: 'var(--color-status-online)',
                      backgroundColor: 'var(--color-bg-subtle)',
                      border: '1px solid var(--color-border-subtle)',
                      borderRadius: 'var(--radius-sm)',
                      padding: '6px 10px',
                      marginBottom: '10px',
                    }}
                  >
                    상태: 준비 완료(ready) — 실행 및 파일 작업에 사용할 수 있습니다.
                  </div>
                )}

                {wsp.status === 'provisioning' && (
                  <div
                    data-testid={`wsp-readiness-note-${wsp.id}`}
                    style={{
                      fontSize: '0.75rem',
                      color: 'var(--color-status-degraded)',
                      backgroundColor: 'var(--color-bg-subtle)',
                      border: '1px solid var(--color-status-degraded)',
                      borderRadius: 'var(--radius-sm)',
                      padding: '8px 10px',
                      marginBottom: '10px',
                    }}
                  >
                    <div>저장소 준비 대기 중(provisioning) — 저장소 확인이 완료되기 전에는 실행 준비가 끝나지 않습니다.</div>
                    <div data-testid={`wsp-retry-owner-note-${wsp.id}`}>
                      준비 완료 재시도(ready 전환)는 프로젝트 소유자(owner) 권한이 필요합니다.
                    </div>
                    {canRetryReady && (
                      <div style={{ marginTop: '8px' }}>
                        <Button
                          type="button"
                          size="sm"
                          variant="secondary"
                          data-testid={`wsp-retry-ready-${wsp.id}`}
                          disabled={isRetryingThis}
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleRetryClick(wsp.id);
                          }}
                        >
                          {isRetryingThis ? '전환 확인 중...' : '준비 완료 재시도 (ready 전환)'}
                        </Button>
                      </div>
                    )}
                    {retryErr && (
                      <div
                        role="alert"
                        data-testid={`wsp-retry-error-${wsp.id}`}
                        style={{
                          marginTop: '6px',
                          color: 'var(--color-status-offline)',
                          fontSize: '0.75rem',
                        }}
                      >
                        ⚠️ {retryErr}
                      </div>
                    )}
                  </div>
                )}

                <div style={{ fontSize: '0.8125rem', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--color-text-muted)' }}>배치 노드:</span>
                    <strong>{getNodeHostname(wsp.targetNodeId)}</strong>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--color-text-muted)' }}>실행 도구:</span>
                    <code>{wsp.toolName || '미지정'}</code>
                  </div>
                  {Array.isArray(wsp.allowedNext) && (
                    <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                      <span style={{ color: 'var(--color-text-muted)' }}>허용 다음 상태:</span>
                      <code data-testid={`wsp-allowed-next-${wsp.id}`}>
                        {wsp.allowedNext.length > 0 ? wsp.allowedNext.join(', ') : '없음'}
                      </code>
                    </div>
                  )}
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--color-text-muted)' }}>생성 시각:</span>
                    <span style={{ color: 'var(--color-text-secondary)', fontSize: '0.75rem' }}>{wsp.createdAt}</span>
                  </div>
                  {wsp.isolationMode && (
                    <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                      <span style={{ color: 'var(--color-text-muted)' }}>격리 모드:</span>
                      <code>{wsp.isolationMode}</code>
                    </div>
                  )}
                  {typeof wsp.cpuLimitCores === 'number' && typeof wsp.memoryLimitBytes === 'number' && (
                    <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                      <span style={{ color: 'var(--color-text-muted)' }}>자원 한도:</span>
                      <span>
                        {wsp.cpuLimitCores} Cores / {(wsp.memoryLimitBytes / 1024 ** 3).toFixed(0)} GB
                      </span>
                    </div>
                  )}
                  {Array.isArray(wsp.allowedPaths) && wsp.allowedPaths.length > 0 && (
                    <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                      <span style={{ color: 'var(--color-text-muted)' }}>허용 경로:</span>
                      <span style={{ color: 'var(--color-text-secondary)', fontSize: '0.75rem' }}>
                        {wsp.allowedPaths.join(', ')}
                      </span>
                    </div>
                  )}
                </div>

                <div style={{ marginTop: '16px', paddingTop: '12px', borderTop: '1px solid var(--color-border-subtle)', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ fontSize: '0.75rem', color: 'var(--color-brand-primary)', fontWeight: 600 }}>
                    실행 결과 및 증거 보기 →
                  </span>
                  {onOpenStudio && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onOpenStudio(wsp.id);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.stopPropagation();
                          e.preventDefault();
                          onOpenStudio(wsp.id);
                        }
                      }}
                      style={{
                        padding: '4px 8px',
                        fontSize: '0.75rem',
                        fontWeight: 500,
                        borderRadius: 'var(--radius-sm)',
                        backgroundColor: 'var(--color-bg-subtle)',
                        border: '1px solid var(--color-border-strong)',
                        color: 'var(--color-text-primary)',
                        cursor: 'pointer',
                      }}
                    >
                      ⚡ Studio에서 열기
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
