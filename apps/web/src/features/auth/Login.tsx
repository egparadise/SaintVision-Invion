import React, { useEffect, useRef, useState } from 'react';
import { hasSuspendedEdits, resumeEdits, forgetEdits } from '@/features/editor/expiryDrafts';
import { Button } from '@/shared/ui/Button';
import { clearAuthToken, currentSessionGeneration } from '@/shared/api/client';
import {
  authConfig,
  signInForDraft,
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
  standalone?: boolean;
}
export const Login: React.FC<LoginProps> = ({ onLoginSuccess, initialError, standalone = true }) => {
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
  const attempt = useRef(0);
  useEffect(() => () => { attempt.current++; }, []);
  const waiting = hasSuspendedEdits();
  const login = async () => {
    const id = ++attempt.current;
    const generation = waiting ? currentSessionGeneration() : null;
    const active = () => attempt.current === id && (!waiting || generation === currentSessionGeneration());
    setLoading(true); setError(null);
    try {
      if (!waiting) { window.location.assign(await beginLogin()); return; }
      const { user, token, expiresAt } = await signInForDraft();
      if (!await resumeEdits(loginIdentity(user), token, expiresAt, active) || !active()) return;
      if (expiresAt <= Date.now() / 1000) throw new Error('다시 로그인하세요.');
      commitSession(token, expiresAt);
      success.current(user);
    }
    catch (err) {
      if (attempt.current !== id) return;
      if (waiting && active()) { clearAuthToken(); clearSessionExpiration(); }
      setError((err as Error).message);
      setLoading(false);
    }
  };
  const content = (
    <section style={{ maxWidth: 480, margin: '80px auto', padding: 32 }}>
      <h1>SaintVision 로그인</h1>
      <p>조직에서 설정한 인증 제공자의 계정으로 로그인하세요.</p>
      <p>프로젝트 권한은 서버에서 확인합니다. 새로고침하거나 로그아웃하면 다시 로그인해야 합니다.</p>
      {error && <p role="alert" data-testid="login-error-alert">{error}</p>}
      {waiting && <p role="status">이 탭에 저장 전 편집이 남아 있습니다. 로그인 창에서 같은 계정으로 로그인하고 같은 작업공간을 여세요. 다른 계정으로 로그인하거나 탭을 닫으면 편집이 사라집니다.</p>}
      {waiting && <Button disabled={loading} onClick={() => { forgetEdits(); setError('저장 전 편집을 버렸습니다.'); }}>저장 전 편집 버리기</Button>}
      <Button isLoading={loading} onClick={login}>조직 계정으로 로그인</Button>
    </section>
  );
  if (!standalone) return content;
  return <main aria-label="SaintVision 로그인">{content}</main>;
};

export function loginIdentity(user: { tenantId?: string; id: string }) {
  try {
    const issuer = authConfig().issuer;
    return issuer && user.tenantId && user.id ? JSON.stringify([issuer, user.tenantId, user.id]) : null;
  } catch { return null; }
}
