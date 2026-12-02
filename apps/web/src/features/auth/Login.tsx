import React, { useEffect, useRef, useState } from 'react';
import { Button } from '@/shared/ui/Button';
import { clearAuthToken } from '@/shared/api/client';
import {
  authConfig,
  beginLogin,
  clearSessionExpiration,
  commitSession,
  completeLogin,
  completeStepUp,
  hasLoginCallback,
  isStepUpPending,
  type SessionUser,
} from './session';

export interface LoginProps {
  onLoginSuccess: (user: SessionUser) => void;
  initialError?: string | null;
}
export const Login: React.FC<LoginProps> = ({ onLoginSuccess, initialError }) => {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(initialError || null);

  useEffect(() => {
    if (initialError) setError(initialError);
  }, [initialError]);
  // StrictMode reattaches to one exchange; it must not reuse the authorization code.
  const exchange = useRef<ReturnType<typeof completeLogin> | null>(null);
  const success = useRef(onLoginSuccess); success.current = onLoginSuccess;
  useEffect(() => {
    let active = true;
    if (!exchange.current && hasLoginCallback()) {
      exchange.current = isStepUpPending() ? completeStepUp() : completeLogin();
    }
    if (exchange.current) {
      setLoading(true);
      exchange.current.then(({ token, user, expiresAt }) => {
        if (active) {
          commitSession(token, expiresAt);
          success.current(user);
        }
      }).catch(err => {
        if (active) {
          clearAuthToken();
          clearSessionExpiration();
          setError(err.message);
        }
      }).finally(() => {
        if (active) setLoading(false);
      });
    } else {
      try { authConfig(); } catch (err) { setError((err as Error).message); }
    }
    return () => { active = false; };
  }, []);
  const login = async () => {
    setLoading(true); setError(null);
    try { window.location.assign(await beginLogin()); }
    catch (err) { setError((err as Error).message); setLoading(false); }
  };
  const ensureButtonFocusRingInView = (event: React.FocusEvent<HTMLButtonElement>) => {
    const btn = event.currentTarget;
    if (typeof window === 'undefined' || typeof window.scrollBy !== 'function') return;
    const rect = btn.getBoundingClientRect();
    const viewportHeight = window.innerHeight;
    if (viewportHeight <= 0 || rect.height <= 0) return;
    const focusMargin = 8;
    if (rect.bottom + focusMargin > viewportHeight) {
      window.scrollBy(0, Math.ceil(rect.bottom + focusMargin - viewportHeight));
    } else if (rect.top - focusMargin < 0) {
      window.scrollBy(0, Math.floor(rect.top - focusMargin));
    }
  };
  return (
    <main aria-label="SaintVision 로그인">
      <section
        style={{
          maxWidth: '480px',
          width: '100%',
          margin: 'clamp(16px, 8vh, 80px) auto',
          padding: 'clamp(16px, 5vw, 32px)',
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'flex-start',
          gap: '12px',
          overflowWrap: 'anywhere',
        }}
      >
        <h1
          style={{
            fontSize: 'clamp(1.375rem, 6vw, 2rem)',
            lineHeight: 1.25,
            maxWidth: '100%',
            overflowWrap: 'anywhere',
          }}
        >
          SaintVision 로그인
        </h1>
        <p style={{ maxWidth: '100%', overflowWrap: 'anywhere' }}>
          조직에서 설정한 인증 제공자의 계정으로 로그인하세요.
        </p>
        <p style={{ maxWidth: '100%', overflowWrap: 'anywhere' }}>
          프로젝트 권한은 서버에서 확인합니다. 새로고침하거나 로그아웃하면 다시 로그인해야 합니다.
        </p>
        {error && (
          <p
            role="alert"
            data-testid="login-error-alert"
            style={{
              width: '100%',
              padding: '10px 12px',
              borderRadius: 'var(--radius-md)',
              backgroundColor: 'var(--color-risk-l3-bg)',
              color: 'var(--color-risk-l3-text)',
              border: '1px solid var(--color-risk-l3-border)',
              overflowWrap: 'anywhere',
            }}
          >
            {error}
          </p>
        )}
        <Button
          type="button"
          isLoading={loading}
          onClick={login}
          onFocus={ensureButtonFocusRingInView}
          style={{ scrollMarginBlock: '16px', maxWidth: '100%' }}
        >
          조직 계정으로 로그인
        </Button>
      </section>
    </main>
  );
};
