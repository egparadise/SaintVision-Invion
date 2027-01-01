import React, { useState } from 'react';
import { ApiError } from '@/shared/api/client';
import { gitProblem } from '@/shared/api/gitProblem';
import { Button } from '@/shared/ui/Button';
import { useModalA11y } from '@/shared/ui/useModalA11y';
export type UiGitFileStatus = 'modified' | 'clean';

export interface GitFileStatusConfigItem {
  colorVar: string;
  badgeColorVar: string;
  badgeText: string;
}

export const GIT_FILE_STATUS_CONFIG: Record<UiGitFileStatus, GitFileStatusConfigItem> = {
  modified: {
    colorVar: 'var(--color-status-degraded)',
    badgeColorVar: 'var(--color-status-degraded)',
    badgeText: '수정됨',
  },
  clean: {
    colorVar: 'var(--color-text-secondary)',
    badgeColorVar: 'var(--color-text-muted)',
    badgeText: '변경 없음',
  },
} as const satisfies Record<UiGitFileStatus, GitFileStatusConfigItem>;

export function getGitFileStatusConfig(status: string): GitFileStatusConfigItem {
  if (Object.hasOwn(GIT_FILE_STATUS_CONFIG, status)) {
    return GIT_FILE_STATUS_CONFIG[status as UiGitFileStatus];
  }
  return {
    colorVar: 'var(--color-status-unknown)',
    badgeColorVar: 'var(--color-status-unknown)',
    badgeText: `UNKNOWN (${status})`,
  };
}

export type UiGitStageState = 'staged' | 'unstaged';

export interface GitStageStateConfigItem {
  bgVar: string;
  label: string;
}

export const GIT_STAGE_STATE_CONFIG: Record<UiGitStageState, GitStageStateConfigItem> = {
  staged: {
    bgVar: 'var(--color-brand-subtle)',
    label: 'Staged',
  },
  unstaged: {
    bgVar: 'transparent',
    label: 'Unstaged',
  },
} as const satisfies Record<UiGitStageState, GitStageStateConfigItem>;

export function getGitStageStateConfig(state: string): GitStageStateConfigItem {
  if (Object.hasOwn(GIT_STAGE_STATE_CONFIG, state)) {
    return GIT_STAGE_STATE_CONFIG[state as UiGitStageState];
  }
  return {
    bgVar: 'transparent',
    label: `UNKNOWN (${state})`,
  };
}

interface GitCommitModalProps {
  files: Array<{ path: string; content: string; isDirty?: boolean }>;
  snapshotSha256: string;
  onCommit: (commit: string, alias: string) => Promise<void>;
  onCancel: () => void;
}

export const GitCommitModal: React.FC<GitCommitModalProps> = ({
  files,
  snapshotSha256,
  onCommit,
  onCancel,
}) => {
  const [commit, setCommit] = useState('');
  const valid = /^[a-f0-9]{40}$/.test(commit) && !files.some(file => file.isDirty);
  const [alias, setAlias] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const { containerRef, handleKeyDown } = useModalA11y({
    isOpen: true,
    onClose: onCancel,
  });

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isSubmitting || !valid || !alias.trim()) return;
    setIsSubmitting(true);
    setError(null);
    try {
      await onCommit(commit, alias.trim());
    } catch (reason: any) {
      setError(reason instanceof ApiError || reason instanceof TypeError ? gitProblem(reason)
        : reason?.message || 'Git 제안을 서버에 등록하지 못했습니다.');
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div
      ref={containerRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby="git-commit-modal-title"
      data-testid="git-commit-backdrop"
      onKeyDown={handleKeyDown}
      tabIndex={-1}
      style={{
        position: 'fixed',
        inset: 0,
        backgroundColor: 'var(--color-bg-backdrop)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 1000,
        padding: '20px',
      }}
    >
      <div
        data-testid="git-commit-dialog"
        style={{
          width: '100%',
          maxWidth: '650px',
          backgroundColor: 'var(--color-bg-surface)',
          border: '1px solid var(--color-border-subtle)',
          borderRadius: 'var(--radius-lg, 8px)',
          display: 'flex',
          flexDirection: 'column',
          boxShadow: 'var(--shadow-lg)',
          overflow: 'hidden',
        }}
      >
        {/* Header */}
        <div
          data-testid="git-commit-header"
          style={{
            padding: '16px 20px',
            borderBottom: '1px solid var(--color-border-subtle)',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
          }}
        >
          <div>
            <h3 id="git-commit-modal-title" style={{ margin: 0, fontSize: '16px', color: 'var(--color-text-primary)' }}>
              Git 게시 제안
            </h3>
            <p data-testid="git-commit-parent-info" style={{ margin: '4px 0 0 0', fontSize: '12px', color: 'var(--color-text-muted)' }}>
              서버에 저장된 체크아웃 전체를 제안합니다. 저장하지 않은 변경이 있으면 먼저 저장하세요.
            </p>
          </div>
          <Button size="sm" variant="secondary" onClick={onCancel}>
            취소
          </Button>
        </div>

        {/* Form Body */}
        <form onSubmit={handleSubmit} style={{ padding: '20px', display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <div>
            <label htmlFor="git-remote-alias">
              서버에 등록된 원격 저장소 alias *
            </label>
            <input
              id="git-remote-alias"
              data-testid="git-remote-alias-input"
              required
              value={alias}
              onChange={(event) => setAlias(event.target.value)}
            />
          </div>
          <div>
            <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: 'var(--color-text-muted)', marginBottom: '6px' }}>
              저장된 체크아웃 SHA-256
            </label>
            <input
              aria-label="저장된 체크아웃 SHA-256"
              data-testid="commit-snapshot-input"
              value={snapshotSha256}
              readOnly
              style={{
                width: '100%',
                padding: '8px 12px',
                backgroundColor: 'var(--color-bg-canvas)',
                border: '1px solid var(--color-border-subtle)',
                borderRadius: '6px',
                color: 'var(--color-text-primary)',
                fontSize: '13px',
              }}
            />
          </div>

          {/* 원격 기준 커밋 */}
          <div>
            <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: 'var(--color-text-muted)', marginBottom: '6px' }}>
              원격 기준 커밋 <span data-testid="commit-required-indicator" style={{ color: 'var(--color-status-offline)' }}>*</span>
            </label>
            <input
              aria-label="원격 기준 커밋" pattern="[a-f0-9]{40}"
              required
              data-testid="commit-base-input"
              placeholder="원격 브랜치의 현재 40자리 커밋 SHA"
              value={commit}
              onChange={(e) => setCommit(e.target.value.trim())}
              style={{
                width: '100%',
                padding: '8px 12px',
                backgroundColor: 'var(--color-bg-canvas)',
                border: '1px solid var(--color-border-subtle)',
                borderRadius: '6px',
                color: 'var(--color-text-primary)',
                fontSize: '13px',
                fontFamily: 'var(--font-mono, monospace)',
              }}
            />
          </div>

          {/* Checkout files */}
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
              <label style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text-muted)' }}>
                게시 대상 파일 전체 ({files.length})
              </label>
            </div>

            <div
              data-testid="staged-files-list"
              style={{
                maxHeight: '160px',
                overflowY: 'auto',
                backgroundColor: 'var(--color-bg-canvas)',
                border: '1px solid var(--color-border-subtle)',
                borderRadius: '6px',
                padding: '8px',
              }}
            >
              {files.map((file) => {

                const fileStatus = getGitFileStatusConfig(file.isDirty ? 'modified' : 'clean');
                const stageConfig = getGitStageStateConfig(file.isDirty ? 'staged' : 'unstaged');

                return (
                  <label
                    key={file.path}
                    data-testid={`file-row-${file.path.replace(/[^a-zA-Z0-9_-]/g, '_')}`}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '10px',
                      padding: '6px 8px',
                      borderRadius: '4px',
                      cursor: 'default',
                      fontSize: '13px',
                      backgroundColor: stageConfig.bgVar,
                    }}
                  >
                    <span style={{ fontFamily: 'var(--font-mono, monospace)', color: fileStatus.colorVar }}>
                      {file.path}
                    </span>
                    {file.isDirty && (
                      <span data-testid={`file-badge-${file.path.replace(/[^a-zA-Z0-9_-]/g, '_')}`} style={{ fontSize: '11px', color: fileStatus.badgeColorVar, marginLeft: 'auto' }}>
                        {fileStatus.badgeText}
                      </span>
                    )}
                  </label>
                );
              })}
            </div>
          </div>

          {error && <p role="alert" data-testid="git-commit-error">{error}</p>}
          {/* Footer Actions */}
          <div
            style={{
              display: 'flex',
              justifyContent: 'flex-end',
              gap: '10px',
              marginTop: '8px',
              borderTop: '1px solid var(--color-border-subtle)',
              paddingTop: '16px',
            }}
          >
            <Button type="button" variant="secondary" onClick={onCancel} disabled={isSubmitting}>
              취소
            </Button>
            <Button
              type="submit"
              variant="primary"
              data-testid="commit-submit-btn"
              disabled={isSubmitting || !valid || !alias.trim()}
            >
              {isSubmitting ? '서버 Git 제안 등록 중…' : `서버 Git 제안 등록 (${files.length})`}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
};
