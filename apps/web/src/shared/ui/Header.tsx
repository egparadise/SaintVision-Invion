import React, { useState, useEffect, useRef } from 'react';
import { Button } from './Button';
import { isDevSimulationEnabled, isSimulationTab } from '@/shared/config/simulationMode';

export interface HeaderProps {
  currentTheme: 'light' | 'dark';
  onToggleTheme: () => void;
  onlineNodesCount?: number | null;
  totalNodesCount?: number | null;
  /** The Node list was asked for but cannot tell how many are connected. */
  nodesUnavailable?: boolean;
  activeTab: string;
  onSelectTab: (tab: string) => void;
  currentUser?: { id: string; name: string; role: string } | null;
  onLogout?: () => void;
  onSwitchToDesktop?: () => void;
  allowDevSimulation?: boolean;
}

function formatUserDisplayName(name: string): string {
  if (typeof name === 'string' && name.startsWith('oidc:') && name.length > 16) {
    return `사용자 (${name.slice(5, 13)}…)`;
  }
  return name;
}

type GatewayState =
  | { kind: 'unknown' }
  | { kind: 'healthy'; rttMs: number }
  | { kind: 'degraded' }
  | { kind: 'offline' };

export const Header: React.FC<HeaderProps> = ({
  currentTheme,
  onToggleTheme,
  onlineNodesCount = null,
  totalNodesCount = null,
  nodesUnavailable = false,
  activeTab,
  onSelectTab,
  currentUser,
  onLogout,
  onSwitchToDesktop,
  allowDevSimulation,
}) => {
  const showSimulationTabs = isDevSimulationEnabled(allowDevSimulation);
  const [gatewayStatus, setGatewayStatus] = useState<GatewayState>({ kind: 'unknown' });
  const reqSeqRef = useRef(0);

  useEffect(() => {
    let isMounted = true;
    let activeAbortController: AbortController | null = null;

    const checkGateway = async () => {
      const reqId = ++reqSeqRef.current;

      activeAbortController = new AbortController();
      const currentController = activeAbortController;
      const timeoutId = setTimeout(() => {
        currentController.abort();
      }, 4000);

      const start = performance.now();
      try {
        const res = await fetch('/gateway-healthz', { signal: currentController.signal, cache: 'no-store', credentials: 'omit' });
        const contentType = res.headers.get('content-type') || '';

        if (!isMounted || reqId !== reqSeqRef.current) return;

        // Same-origin /gateway-healthz forwards the CP /healthz, not portal liveness.
        // HTML fallback (200 text/html) or 401/404/500/503 is not health success
        if (res.status === 200 && contentType.split(';')[0].trim().toLowerCase() === 'application/json') {
          let data: any = null;
          try {
            data = await res.json();
          } catch (jsonErr: any) {
            if (currentController.signal.aborted) {
              throw jsonErr;
            }
            data = null;
          }
          const rtt = Math.round(performance.now() - start);
          if (!isMounted || reqId !== reqSeqRef.current) return;
          if (data && data.status === 'ok') {
            setGatewayStatus({ kind: 'healthy', rttMs: rtt });
          } else {
            setGatewayStatus({ kind: 'degraded' });
          }
        } else {
          setGatewayStatus({ kind: 'degraded' });
        }
      } catch {
        if (!isMounted || reqId !== reqSeqRef.current) return;
        setGatewayStatus({ kind: 'offline' });
      } finally {
        clearTimeout(timeoutId);
      }
    };

    checkGateway();
    const interval = setInterval(checkGateway, 5000);
    return () => {
      isMounted = false;
      clearInterval(interval);
      activeAbortController?.abort();
    };
  }, []);

  const allTabs = [
    { id: 'dashboard', label: '클러스터 개요' },
    { id: 'studio', label: '🚀 개발 Studio (통합)' },
    { id: 'nodes', label: 'Nodes 인벤토리' },
    { id: 'fabric', label: '가상 패브릭 (CX-01)' },
    { id: 'workspaces', label: 'Workspaces (S03)' },
    { id: 'files', label: '파일' },
    { id: 'editor', label: '개발 에디터 (S06)' },
    { id: 'placement', label: '자원 배치 (S05)' },
    { id: 'recovery', label: '분산 복구 (S07 · 모의)' },
    { id: 'admin', label: '보안·감사 (S08)' },
    { id: 'agent', label: '자연어 요청 (S09 · 모의)' },
    { id: 'mlops', label: '모델 계보 (S10)' },
    { id: 'release', label: '배포 후보 (S11 · 모의)' },
    { id: 'deployment', label: '내부망 배포 (S12)' },
    { id: 'runs', label: 'Runs 실행' },
    { id: 'approvals', label: '승인 센터' },
    { id: 'terminal', label: '웹 터미널' },
    { id: 'login', label: 'SSO 로그인' },
  ];
  const tabs = showSimulationTabs
    ? allTabs
    : allTabs.filter((tab) => !isSimulationTab(tab.id));

  const ensureNavButtonInView = (button: HTMLButtonElement) => {
    const nav = button.parentElement;
    if (!nav) return;
    const navRect = nav.getBoundingClientRect();
    const btnRect = button.getBoundingClientRect();
    if (navRect.width <= 0 || btnRect.width <= 0) return;
    const focusMargin = 8;
    const visibleLeft = navRect.left + focusMargin;
    const visibleRight = navRect.right - focusMargin;
    if (btnRect.width + focusMargin * 2 > navRect.width) {
      nav.scrollLeft += Math.round(btnRect.left - visibleLeft);
    } else if (btnRect.right > visibleRight) {
      nav.scrollLeft += Math.ceil(btnRect.right - visibleRight);
    } else if (btnRect.left < visibleLeft) {
      nav.scrollLeft -= Math.ceil(visibleLeft - btnRect.left);
    }
  };

  return (
    <header
      style={{
        display: 'flex',
        flexWrap: 'wrap',
        alignItems: 'center',
        justifyContent: 'space-between',
        rowGap: '8px',
        columnGap: '16px',
        padding: '6px 16px',
        minHeight: '60px',
        width: '100%',
        maxWidth: '100%',
        boxSizing: 'border-box',
        backgroundColor: 'var(--color-bg-surface)',
        borderBottom: '1px solid var(--color-border-subtle)',
        position: 'sticky',
        top: 0,
        zIndex: 50,
      }}
    >
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', rowGap: '6px', columnGap: '16px', flex: '1 1 280px', minWidth: 0, maxWidth: '100%' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexShrink: 0 }}>
          <span style={{ fontSize: '1.25rem', fontWeight: 700, color: 'var(--color-brand-primary)' }}>
            SaintVision
          </span>
          <span
            style={{
              fontSize: '0.75rem',
              backgroundColor: 'var(--color-bg-subtle)',
              padding: '2px 6px',
              borderRadius: 'var(--radius-sm)',
              color: 'var(--color-text-muted)',
            }}
          >
            INV Portal
          </span>
        </div>

        <nav
          aria-label="포털 주요 탐색"
          style={{
            display: 'flex',
            gap: '8px',
            overflowX: 'auto',
            flex: '1 1 220px',
            minWidth: 0,
            maxWidth: '100%',
            padding: '5px 0 5px 8px',
            scrollPaddingInline: '8px',
            scrollbarWidth: 'none',
          }}
        >
          {tabs.map((tab, index) => {
            const isActive = activeTab === tab.id;
            const isLast = index === tabs.length - 1;
            return (
              <button
                key={tab.id}
                data-testid={`header-tab-${tab.id}`}
                aria-current={isActive ? 'page' : undefined}
                onClick={() => onSelectTab(tab.id)}
                onFocus={(e) => ensureNavButtonInView(e.currentTarget)}
                style={{
                  padding: '6px 12px',
                  fontSize: '0.875rem',
                  fontWeight: isActive ? 600 : 500,
                  color: isActive ? 'var(--color-brand-primary)' : 'var(--color-text-secondary)',
                  borderBottom: isActive ? '2px solid var(--color-brand-primary)' : '2px solid transparent',
                  background: 'none',
                  cursor: 'pointer',
                  borderRadius: 'var(--radius-sm) var(--radius-sm) 0 0',
                  whiteSpace: 'nowrap',
                  flexShrink: 0,
                  scrollMarginInline: '8px',
                  marginRight: isLast ? '8px' : undefined,
                }}
              >
                {tab.label}
              </button>
            );
          })}
        </nav>
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px', flex: '0 1 auto', minWidth: 0, maxWidth: '100%' }}>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '6px',
            fontSize: '0.8125rem',
            padding: '4px 10px',
            backgroundColor: 'var(--color-bg-subtle)',
            borderRadius: 'var(--radius-md)',
          }}
        >
          <span
            data-testid="cluster-status-dot"
            style={{
              width: '8px',
              height: '8px',
              borderRadius: '50%',
              backgroundColor:
                onlineNodesCount === null || totalNodesCount === null
                  ? 'var(--color-status-unknown)'
                  : onlineNodesCount > 0
                    ? 'var(--color-status-online)'
                    : 'var(--color-status-neutral)',
              display: 'inline-block',
            }}
          />
          <span style={{ color: 'var(--color-text-secondary)' }}>
            클러스터:{' '}
            {onlineNodesCount === null || totalNodesCount === null ? (
              <strong>{nodesUnavailable ? '확인할 수 없음' : '확인 중...'}</strong>
            ) : (
              <strong>
                {onlineNodesCount}/{totalNodesCount}
              </strong>
            )}{' '}
            Node 가동 중
          </span>
        </div>

        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '6px',
            fontSize: '0.8125rem',
            padding: '4px 10px',
            backgroundColor: 'var(--color-bg-subtle)',
            borderRadius: 'var(--radius-md)',
          }}
          title="Control Plane Gateway 실시간 RTT 지연시간"
        >
          <span
            data-testid="gateway-status-dot"
            style={{
              width: '8px',
              height: '8px',
              borderRadius: '50%',
              backgroundColor:
                gatewayStatus.kind === 'unknown'
                  ? 'var(--color-status-unknown)'
                  : gatewayStatus.kind === 'healthy'
                    ? 'var(--color-status-online)'
                    : 'var(--color-status-offline)',
              display: 'inline-block',
            }}
          />
          <span style={{ color: 'var(--color-text-secondary)' }}>
            Gateway:{' '}
            {gatewayStatus.kind === 'unknown' ? (
              <strong>확인 중...</strong>
            ) : gatewayStatus.kind === 'healthy' ? (
              <strong>{gatewayStatus.rttMs}ms</strong>
            ) : (
              <strong style={{ color: 'var(--color-status-offline)' }}>
                {gatewayStatus.kind === 'degraded' ? '비정상 응답' : 'Offline'}
              </strong>
            )}
          </span>
        </div>

        {currentUser ? (
          (() => {
            const formattedUserName = formatUserDisplayName(currentUser.name);
            return (
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'center',
              gap: '8px',
              padding: '4px 10px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-strong)',
              borderRadius: 'var(--radius-md)',
              fontSize: '0.8125rem',
              minWidth: 0,
              maxWidth: '100%',
            }}
          >
            <span
              title={formattedUserName}
              style={{
                fontWeight: 600,
                color: 'var(--color-brand-primary)',
                maxWidth: '180px',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
                display: 'inline-block',
                verticalAlign: 'bottom',
              }}
            >
              👤 {formattedUserName}
            </span>
            <span
              style={{
                fontSize: '0.6875rem',
                backgroundColor: 'var(--color-bg-surface)',
                padding: '1px 5px',
                borderRadius: 'var(--radius-sm)',
                color: 'var(--color-text-secondary)',
              }}
            >
              {currentUser.role}
            </span>
            {onLogout && (
              <Button variant="ghost" size="sm" onClick={onLogout} style={{ padding: '2px 6px', fontSize: '0.75rem', color: 'var(--color-status-offline)' }}>
                로그아웃
              </Button>
            )}
          </div>
            );
          })()
        ) : (
          <Button variant="primary" size="sm" onClick={() => onSelectTab('login')}>
            SSO 로그인
          </Button>
        )}

        {onSwitchToDesktop && (
          <Button
            variant="primary"
            size="sm"
            onClick={onSwitchToDesktop}
            aria-label="Web Desktop으로 전환"
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-brand-primary)',
              color: 'var(--color-brand-primary)',
            }}
          >
            <span>🖥️</span>
            <span>Web Desktop</span>
          </Button>
        )}

        <Button variant="secondary" size="sm" onClick={onToggleTheme} aria-label="테마 전환">
          {currentTheme === 'dark' ? '☀️ 라이트 모드' : '🌙 다크 모드'}
        </Button>
      </div>
    </header>
  );
};
