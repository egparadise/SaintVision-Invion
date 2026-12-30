import React, { useRef, useState } from 'react';
import { Button } from '@/shared/ui/Button';
import { useModalA11y } from '@/shared/ui/useModalA11y';
import {
  PROJECT_CODE_REGEX,
  createProject,
  formatProjectWorkspaceProblem,
  type ProjectCreateResponse,
} from '@/shared/api/projectObservation';
import { generateIdempotencyKey } from '@/shared/api/modelRegistryObservation';

export interface ProjectCreateModalProps {
  isOpen: boolean;
  onClose: () => void;
  onCreated: (project: ProjectCreateResponse) => Promise<void> | void;
}

export const ProjectCreateModal: React.FC<ProjectCreateModalProps> = ({
  isOpen,
  onClose,
  onCreated,
}) => {
  const [code, setCode] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const codeInputRef = useRef<HTMLInputElement>(null);
  const pendingKeyRef = useRef<{ fingerprint: string; key: string } | null>(null);

  const { containerRef, handleKeyDown } = useModalA11y({
    isOpen,
    onClose,
    initialFocusRef: codeInputRef,
  });

  if (!isOpen) return null;

  const resolveKey = (fingerprint: string): string => {
    if (pendingKeyRef.current && pendingKeyRef.current.fingerprint === fingerprint) {
      return pendingKeyRef.current.key;
    }
    const nextKey = generateIdempotencyKey('prj');
    pendingKeyRef.current = { fingerprint, key: nextKey };
    return nextKey;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    const trimmedCode = code.trim();
    const trimmedName = displayName.trim();

    if (!PROJECT_CODE_REGEX.test(trimmedCode)) {
      setError('프로젝트 코드는 영소문자로 시작하고 영소문자·숫자·하이픈만 포함한 3~64자여야 합니다 (예: pacs-core).');
      return;
    }
    if (trimmedName.length < 1 || trimmedName.length > 200) {
      setError('프로젝트 이름은 1~200자여야 합니다.');
      return;
    }

    const fingerprint = JSON.stringify({ code: trimmedCode, displayName: trimmedName });
    const idempotencyKey = resolveKey(fingerprint);

    setIsSubmitting(true);
    try {
      const created = await createProject(
        { code: trimmedCode, displayName: trimmedName },
        { idempotencyKey }
      );
      pendingKeyRef.current = null;
      await onCreated(created);
      setCode('');
      setDisplayName('');
      onClose();
    } catch (err) {
      setError(formatProjectWorkspaceProblem(err, '프로젝트 생성에 실패했습니다.'));
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div
      ref={containerRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby="project-create-title"
      data-testid="project-create-modal"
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
          maxWidth: '520px',
          padding: '24px',
          boxShadow: 'var(--shadow-md)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
          <div>
            <h3 id="project-create-title" style={{ fontSize: '1.25rem', fontWeight: 600, margin: 0 }}>
              새 프로젝트 생성
            </h3>
            <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginTop: '4px', marginBottom: 0 }}>
              POST /v1/projects · 생성 시 현재 사용자가 프로젝트 소유 구성원으로 등록됩니다.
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

        {error && (
          <div
            role="alert"
            data-testid="project-create-error"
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

        <form onSubmit={handleSubmit} noValidate style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div>
            <label
              htmlFor="project-code-input"
              style={{ display: 'block', fontSize: '0.875rem', fontWeight: 600, marginBottom: '6px' }}
            >
              프로젝트 코드 (code, 필수)
            </label>
            <input
              ref={codeInputRef}
              id="project-code-input"
              data-testid="project-code-input"
              type="text"
              value={code}
              onChange={(e) => {
                setCode(e.target.value);
                setError(null);
              }}
              placeholder="예: pacs-core"
              maxLength={64}
              required
              style={{
                width: '100%',
                padding: '8px 12px',
                borderRadius: 'var(--radius-md)',
                border: '1px solid var(--color-border-strong)',
                backgroundColor: 'var(--color-bg-subtle)',
                color: 'var(--color-text-primary)',
                fontSize: '0.875rem',
                fontFamily: 'var(--font-mono, monospace)',
                boxSizing: 'border-box',
              }}
            />
            <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '4px', display: 'block' }}>
              영소문자로 시작, 영소문자·숫자·하이픈 3~64자 (예: clinical-ai-01)
            </span>
          </div>

          <div>
            <label
              htmlFor="project-display-name-input"
              style={{ display: 'block', fontSize: '0.875rem', fontWeight: 600, marginBottom: '6px' }}
            >
              프로젝트 이름 (displayName, 필수)
            </label>
            <input
              id="project-display-name-input"
              data-testid="project-display-name-input"
              type="text"
              value={displayName}
              onChange={(e) => {
                setDisplayName(e.target.value);
                setError(null);
              }}
              placeholder="예: PACS Core Pipeline"
              maxLength={200}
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
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '8px' }}>
            <Button variant="secondary" size="md" type="button" onClick={onClose} disabled={isSubmitting}>
              취소
            </Button>
            <Button variant="primary" size="md" type="submit" disabled={isSubmitting} data-testid="project-submit-btn">
              {isSubmitting ? '생성 중...' : '프로젝트 생성'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
};
