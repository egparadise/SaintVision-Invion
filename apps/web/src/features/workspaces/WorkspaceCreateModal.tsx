import React, { useState, useRef } from 'react';
import { Button } from '@/shared/ui/Button';
import { useModalA11y } from '@/shared/ui/useModalA11y';
import { generateIdempotencyKey } from '@/shared/api/modelRegistryObservation';

export interface WorkspaceCreateModalProps {
  projectId: string;
  isOpen: boolean;
  onClose: () => void;
  onCreate: (workspace: { name: string; idempotencyKey: string }) => Promise<void>;
}

export const WorkspaceCreateModal: React.FC<WorkspaceCreateModalProps> = ({
  projectId,
  isOpen,
  onClose,
  onCreate,
}) => {
  const [name, setName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const nameInputRef = useRef<HTMLInputElement>(null);
  const pendingKeyRef = useRef<{ fingerprint: string; key: string } | null>(null);

  const { containerRef, handleKeyDown } = useModalA11y({
    isOpen,
    onClose,
    initialFocusRef: nameInputRef,
  });

  if (!isOpen) return null;

  const resolveKey = (fingerprint: string): string => {
    if (pendingKeyRef.current && pendingKeyRef.current.fingerprint === fingerprint) {
      return pendingKeyRef.current.key;
    }
    const nextKey = generateIdempotencyKey('wsp');
    pendingKeyRef.current = { fingerprint, key: nextKey };
    return nextKey;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    const trimmedName = name.trim();
    if (trimmedName.length < 2) {
      setError('작업공간 명칭은 최소 2자 이상이어야 합니다 (백엔드 스키마 제약: 2–128자).');
      return;
    }
    if (trimmedName.length > 128) {
      setError('작업공간 명칭은 최대 128자 이하여야 합니다.');
      return;
    }

    const fingerprint = JSON.stringify({ projectId, name: trimmedName });
    const idempotencyKey = resolveKey(fingerprint);

    setIsSubmitting(true);
    try {
      await onCreate({
        name: trimmedName,
        idempotencyKey,
      });
      pendingKeyRef.current = null;
      setName('');
      onClose();
    } catch (err: any) {
      setError(err?.message || '작업공간 생성에 실패했습니다.');
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div
      ref={containerRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby="workspace-create-title"
      tabIndex={-1}
      onKeyDown={handleKeyDown}
      style={{
        position: 'fixed',
        inset: 0,
        backgroundColor: 'var(--color-bg-backdrop)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 1000,
        padding: '16px',
      }}
    >
      <div
        style={{
          backgroundColor: 'var(--color-bg-surface)',
          borderRadius: 'var(--radius-lg)',
          border: '1px solid var(--color-border-subtle)',
          width: '100%',
          maxWidth: '560px',
          padding: '24px',
          boxShadow: 'var(--shadow-md)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
          <div>
            <h3 id="workspace-create-title" style={{ fontSize: '1.25rem', fontWeight: 600 }}>작업공간 생성 (Workspace Provisioning)</h3>
            <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginTop: '2px' }}>
              프로젝트: <code>{projectId}</code> · POST /v1/projects/.../workspaces
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="닫기"
            style={{
              background: 'none',
              border: 'none',
              fontSize: '1.25rem',
              color: 'var(--color-text-muted)',
              cursor: 'pointer',
            }}
          >
            ✕
          </button>
        </div>

        {/* 정직한 준비 상태 안내 배너: 실제 저장소 확인 성공 시 ready, 미설정 시 provisioning 반환 */}
        <div
          role="status"
          data-testid="workspace-create-phase-notice"
          style={{
            padding: '12px 14px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-border-subtle)',
            borderRadius: 'var(--radius-md)',
            fontSize: '0.8125rem',
            lineHeight: '1.5',
            color: 'var(--color-text-secondary)',
            marginBottom: '16px',
          }}
        >
          <div style={{ fontWeight: 600, color: 'var(--color-text-primary)', marginBottom: '4px' }}>
            📌 생성 단계 안내 (Phase Notice)
          </div>
          <div>
            작업공간 생성(<code>POST /v1/projects/.../workspaces</code>) 시 서버가 실제 저장소 준비 상태를 확인합니다.
            저장이 준비된 경우 <strong>준비 완료(ready)</strong>로 전환되며, 저장소가 미설정된 경우 <strong>프로비저닝 중(provisioning)</strong> 초기 레코드만 등록됩니다.
          </div>
          <div style={{ marginTop: '4px', fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
            * 노드 배치와 격리 자원 할당은 이후 실행(Run) 준비(prepare) 커널 단계에서 확정됩니다. <code>provisioning</code>으로 남은 작업공간은 저장소 구성 후 목록의 <strong>준비 완료 재시도(PUT /v1/workspaces/.../status)</strong>로 <code>ready</code> 전환을 요청할 수 있습니다.
          </div>
        </div>

        {error && (
          <div
            role="alert"
            data-testid="workspace-create-error"
            style={{
              padding: '10px 14px',
              backgroundColor: 'var(--color-risk-l3-bg)',
              color: 'var(--color-risk-l3-text)',
              border: '1px solid var(--color-risk-l3-border)',
              borderRadius: 'var(--radius-md)',
              fontSize: '0.8125rem',
              marginBottom: '16px',
            }}
          >
            ⚠️ {error}
          </div>
        )}

        <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <div>
            <label
              htmlFor="wsp-name-input"
              style={{ display: 'block', fontSize: '0.875rem', fontWeight: 600, marginBottom: '6px' }}
            >
              Workspace 명칭 (필수)
            </label>
            <input
              ref={nameInputRef}
              id="wsp-name-input"
              data-testid="workspace-name-input"
              type="text"
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                setError(null);
              }}
              placeholder="예: wsp-pacs-core-sandbox"
              minLength={2}
              maxLength={128}
              required
              style={{
                width: '100%',
                padding: '8px 12px',
                borderRadius: 'var(--radius-md)',
                border: '1px solid var(--color-border-strong)',
                backgroundColor: 'var(--color-bg-subtle)',
                color: 'var(--color-text-primary)',
                fontSize: '0.875rem',
                boxSizing: 'border-box',
              }}
            />
            <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '4px', display: 'block' }}>
              * 2–128자의 고유한 작업공간 식별 명칭을 입력하십시오.
            </span>
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '8px' }}>
            <Button variant="secondary" size="md" type="button" onClick={onClose} disabled={isSubmitting}>
              취소
            </Button>
            <Button variant="primary" size="md" type="submit" disabled={isSubmitting} data-testid="workspace-submit-btn">
              {isSubmitting ? '생성 중...' : 'Workspace 생성'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
};
