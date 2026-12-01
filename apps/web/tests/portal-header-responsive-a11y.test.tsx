// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { Header } from '../src/shared/ui/Header';

describe('Shared Classic Portal Header Responsive Layout & Keyboard Accessibility', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ status: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it('wraps header rows, constrains 69-char OIDC subjectId with ellipsis/title, and keeps all controls accessible', async () => {
    const longOidcSubject = `oidc:${'a'.repeat(64)}`;
    const onSelectTab = vi.fn();
    const onSwitchToDesktop = vi.fn();
    const onToggleTheme = vi.fn();
    const onLogout = vi.fn();

    await act(async () => {
      root.render(
        <Header
          currentTheme="dark"
          onToggleTheme={onToggleTheme}
          onlineNodesCount={1}
          totalNodesCount={2}
          activeTab="dashboard"
          onSelectTab={onSelectTab}
          currentUser={{ id: longOidcSubject, name: longOidcSubject, role: '프로젝트별 권한' }}
          onLogout={onLogout}
          onSwitchToDesktop={onSwitchToDesktop}
        />
      );
    });

    const header = container.querySelector('header');
    expect(header).not.toBeNull();
    expect(header?.style.flexWrap).toBe('wrap');
    expect(header?.style.maxWidth).toBe('100%');
    expect(header?.style.boxSizing).toBe('border-box');
    expect(header?.style.minHeight).toBe('60px');

    const nav = header?.querySelector('nav');
    expect(nav).not.toBeNull();
    expect(nav?.getAttribute('aria-label')).toBe('포털 주요 탐색');
    expect(nav?.style.overflowX).toBe('auto');
    expect(['0', '0px']).toContain(nav?.style.minWidth);

    // Right status/actions container must wrap rather than forcing flexShrink: 0 / nowrap overflow
    const directDivs = Array.from(header?.children || []).filter((el) => el.tagName === 'DIV') as HTMLElement[];
    expect(directDivs.length).toBe(2);
    expect(directDivs[0].style.flexWrap).toBe('wrap');
    expect(directDivs[1].style.flexWrap).toBe('wrap');
    expect(directDivs[1].style.maxWidth).toBe('100%');

    // Long OIDC subjectId must preserve full text in title while truncating visually via maxWidth + ellipsis
    const userNameSpan = container.querySelector<HTMLSpanElement>(`span[title="${longOidcSubject}"]`);
    expect(userNameSpan).not.toBeNull();
    expect(userNameSpan?.style.textOverflow).toBe('ellipsis');
    expect(userNameSpan?.style.overflow).toBe('hidden');
    expect(userNameSpan?.style.maxWidth).toBe('180px');

    // Verify all primary interactive controls remain functional
    const fabricTab = container.querySelector<HTMLButtonElement>('[data-testid="header-tab-fabric"]');
    const desktopBtn = container.querySelector<HTMLButtonElement>('button[aria-label="Web Desktop으로 전환"]');
    const themeBtn = container.querySelector<HTMLButtonElement>('button[aria-label="테마 전환"]');
    const logoutBtn = Array.from(container.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('로그아웃')
    );

    expect(fabricTab).not.toBeNull();
    expect(desktopBtn).not.toBeNull();
    expect(themeBtn).not.toBeNull();
    expect(logoutBtn).toBeDefined();

    await act(async () => {
      fabricTab!.click();
      desktopBtn!.click();
      themeBtn!.click();
      logoutBtn!.click();
    });

    expect(onSelectTab).toHaveBeenCalledWith('fabric');
    expect(onSwitchToDesktop).toHaveBeenCalledTimes(1);
    expect(onToggleTheme).toHaveBeenCalledTimes(1);
    expect(onLogout).toHaveBeenCalledTimes(1);
  });
});
