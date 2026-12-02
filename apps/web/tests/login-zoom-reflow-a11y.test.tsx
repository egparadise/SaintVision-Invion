// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { Login } from '../src/features/auth/Login';
import * as sessionModule from '../src/features/auth/session';

describe('Public Login Zoom, Reflow, Landmark, and Focus-Ring Regressions (97d2cbbe)', () => {
  let container: HTMLDivElement;
  let root: Root;
  const originalLocation = window.location;
  const originalConfig = (window as unknown as Record<string, unknown>).__SAINTVISION_CONFIG__;
  const originalInnerHeight = window.innerHeight;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    vi.restoreAllMocks();

    delete (window as unknown as Record<string, unknown>).location;
    (window as unknown as Record<string, unknown>).location = {
      origin: 'https://portal.saintvision.lan',
      pathname: '/studio',
      search: '',
      assign: vi.fn(),
    };
    (window as unknown as Record<string, unknown>).__SAINTVISION_CONFIG__ = {
      clientId: 'sv-portal',
      issuer: 'https://idp.saintvision.lan:8443/realms/saintvision',
    };
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
    (window as unknown as Record<string, unknown>).location = originalLocation;
    (window as unknown as Record<string, unknown>).__SAINTVISION_CONFIG__ = originalConfig;
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalInnerHeight });
  });

  it('D1/D3/D4/D5: renders a single main landmark, flex column spacing, responsive padding/margin, and overflowWrap guards', async () => {
    await act(async () => {
      root.render(<Login onLoginSuccess={vi.fn()} />);
    });

    const mains = container.querySelectorAll('main');
    expect(mains.length).toBe(1);
    expect(mains[0].getAttribute('aria-label')).toBe('SaintVision 로그인');

    const section = mains[0].querySelector('section') as HTMLElement | null;
    expect(section).not.toBeNull();
    expect(section!.style.display).toBe('flex');
    expect(section!.style.flexDirection).toBe('column');
    expect(section!.style.gap).toBe('12px');
    expect(section!.style.maxWidth).toBe('480px');
    expect(section!.style.width).toBe('100%');
    expect(section!.style.overflowWrap).toBe('anywhere');

    const h1 = section!.querySelector('h1') as HTMLElement | null;
    expect(h1).not.toBeNull();
    expect(h1!.style.overflowWrap).toBe('anywhere');

    const button = section!.querySelector('button') as HTMLButtonElement | null;
    expect(button).not.toBeNull();
    expect(button!.type).toBe('button');
    expect(button!.style.maxWidth).toBe('100%');

    // Verify CSS functions/logical properties serialized by React (happy-dom strips clamp()/scroll-margin-block)
    const markup = renderToStaticMarkup(<Login onLoginSuccess={vi.fn()} />);
    expect(markup).toContain('margin:clamp(16px, 8vh, 80px) auto');
    expect(markup).toContain('padding:clamp(16px, 5vw, 32px)');
    expect(markup).toContain('font-size:clamp(1.375rem, 6vw, 2rem)');
    expect(markup).toContain('scroll-margin-block:16px');
  });

  it('D4/D5: styles login-error-alert with WCAG AA ACC-09 design tokens and overflowWrap', async () => {
    const longError = '로그인 요청이 없거나 만료됐습니다: https://idp.saintvision.lan/realms/saintvision/protocol/openid-connect/auth?error=invalid_request_very_long_token_segment';
    await act(async () => {
      root.render(<Login onLoginSuccess={vi.fn()} initialError={longError} />);
    });

    const alert = container.querySelector('[data-testid="login-error-alert"]') as HTMLElement | null;
    expect(alert).not.toBeNull();
    expect(alert!.getAttribute('role')).toBe('alert');
    expect(alert!.textContent).toBe(longError);
    expect(alert!.style.backgroundColor).toBe('var(--color-risk-l3-bg)');
    expect(alert!.style.color).toBe('var(--color-risk-l3-text)');
    expect(alert!.style.borderColor || alert!.getAttribute('style') || '').toContain('var(--color-risk-l3-border)');
    expect(alert!.style.width).toBe('100%');
    expect(alert!.style.overflowWrap).toBe('anywhere');
  });

  it('D2: scrolls flush-bottom and flush-top focused login buttons into view by 8px margin without scrolling when already clear', async () => {
    await act(async () => {
      root.render(<Login onLoginSuccess={vi.fn()} />);
    });

    const button = container.querySelector('button') as HTMLButtonElement;
    const scrollBySpy = vi.spyOn(window, 'scrollBy').mockImplementation(() => {});
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 256 });

    // Flush-bottom edge: rect.bottom === 256 -> needs +8px scroll to keep 4px focus ring unclipped
    vi.spyOn(button, 'getBoundingClientRect').mockReturnValue({
      x: 16, y: 219, left: 16, top: 219, right: 184, bottom: 256, width: 168, height: 37, toJSON: () => ({}),
    } as DOMRect);
    await act(async () => {
      button.focus();
    });
    expect(scrollBySpy).toHaveBeenCalledWith(0, 8);

    // Flush-top edge: rect.top === 0 -> needs -8px scroll
    scrollBySpy.mockClear();
    button.blur();
    vi.spyOn(button, 'getBoundingClientRect').mockReturnValue({
      x: 16, y: 0, left: 16, top: 0, right: 184, bottom: 37, width: 168, height: 37, toJSON: () => ({}),
    } as DOMRect);
    await act(async () => {
      button.focus();
    });
    expect(scrollBySpy).toHaveBeenCalledWith(0, -8);

    // Already comfortably in view -> no scroll
    scrollBySpy.mockClear();
    button.blur();
    vi.spyOn(button, 'getBoundingClientRect').mockReturnValue({
      x: 16, y: 80, left: 16, top: 80, right: 184, bottom: 117, width: 168, height: 37, toJSON: () => ({}),
    } as DOMRect);
    await act(async () => {
      button.focus();
    });
    expect(scrollBySpy).not.toHaveBeenCalled();
  });

  it('preserves normal login click initiation and error recovery without changing auth flow', async () => {
    const beginLoginSpy = vi
      .spyOn(sessionModule, 'beginLogin')
      .mockResolvedValueOnce('https://idp.saintvision.lan:8443/realms/saintvision/protocol/openid-connect/auth?state=ok');

    await act(async () => {
      root.render(<Login onLoginSuccess={vi.fn()} />);
    });

    const button = container.querySelector('button') as HTMLButtonElement;
    await act(async () => {
      button.click();
      await Promise.resolve();
    });
    expect(beginLoginSpy).toHaveBeenCalledTimes(1);
    expect(window.location.assign).toHaveBeenCalledWith(
      'https://idp.saintvision.lan:8443/realms/saintvision/protocol/openid-connect/auth?state=ok',
    );
  });

  it('clears loading and renders styled login-error-alert when beginLogin rejects', async () => {
    vi.spyOn(sessionModule, 'beginLogin').mockRejectedValueOnce(new Error('인가 엔드포인트 초기화 실패'));

    await act(async () => {
      root.render(<Login onLoginSuccess={vi.fn()} />);
    });

    const button = container.querySelector('button') as HTMLButtonElement;
    await act(async () => {
      button.click();
      await Promise.resolve();
    });
    const alert = container.querySelector('[data-testid="login-error-alert"]') as HTMLElement | null;
    expect(alert).not.toBeNull();
    expect(alert!.textContent).toBe('인가 엔드포인트 초기화 실패');
    expect(button.disabled).toBe(false);
  });
});
