// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { Header } from '../src/shared/ui/Header';
import { ProjectSelectorControl } from '../src/shared/ui/ProjectSelectorControl';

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

  it('wraps header rows, formats 69-char OIDC subjectId without exposing raw hash in text or attributes, and keeps all controls accessible', async () => {
    const rawHex = 'a'.repeat(64);
    const longOidcSubject = `oidc:${rawHex}`;
    const expectedFormattedLabel = '사용자 (aaaaaaaa…)';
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

    // Formatted OIDC label must be used for BOTH text and title; raw subject must be absent from text and all DOM attributes
    const userNameSpan = container.querySelector<HTMLSpanElement>(`span[title="${expectedFormattedLabel}"]`);
    expect(userNameSpan).not.toBeNull();
    expect(userNameSpan?.textContent).toContain(expectedFormattedLabel);
    expect(userNameSpan?.style.textOverflow).toBe('ellipsis');
    expect(userNameSpan?.style.overflow).toBe('hidden');
    expect(userNameSpan?.style.whiteSpace).toBe('nowrap');
    expect(userNameSpan?.style.maxWidth).toBe('180px');

    expect(container.textContent).not.toContain(longOidcSubject);
    expect(container.textContent).not.toContain(rawHex);
    expect(container.innerHTML).not.toContain(longOidcSubject);
    expect(container.innerHTML).not.toContain(rawHex);
    for (const el of Array.from(container.querySelectorAll('*'))) {
      for (const attr of Array.from(el.attributes)) {
        expect(attr.value).not.toContain(longOidcSubject);
        expect(attr.value).not.toContain(rawHex);
      }
    }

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

  it('preserves ellipsis truncation and full long human display name in title without exposing raw OIDC id', async () => {
    const rawHex = 'b'.repeat(64);
    const rawOidcId = `oidc:${rawHex}`;
    const longHumanDisplayName = 'Dr. Elizabeth Montgomery-Worthington Chief Radiologist';

    await act(async () => {
      root.render(
        <Header
          currentTheme="dark"
          onToggleTheme={vi.fn()}
          onlineNodesCount={1}
          totalNodesCount={2}
          activeTab="dashboard"
          onSelectTab={vi.fn()}
          currentUser={{ id: rawOidcId, name: longHumanDisplayName, role: 'operator' }}
          onLogout={vi.fn()}
          onSwitchToDesktop={vi.fn()}
        />
      );
    });

    const userNameSpan = container.querySelector<HTMLSpanElement>(`span[title="${longHumanDisplayName}"]`);
    expect(userNameSpan).not.toBeNull();
    expect(userNameSpan?.textContent).toContain(longHumanDisplayName);
    expect(userNameSpan?.style.textOverflow).toBe('ellipsis');
    expect(userNameSpan?.style.overflow).toBe('hidden');
    expect(userNameSpan?.style.whiteSpace).toBe('nowrap');
    expect(userNameSpan?.style.maxWidth).toBe('180px');

    expect(container.textContent).not.toContain(rawOidcId);
    expect(container.textContent).not.toContain(rawHex);
    expect(container.innerHTML).not.toContain(rawOidcId);
    expect(container.innerHTML).not.toContain(rawHex);
    for (const el of Array.from(container.querySelectorAll('*'))) {
      for (const attr of Array.from(el.attributes)) {
        expect(attr.value).not.toContain(rawOidcId);
        expect(attr.value).not.toContain(rawHex);
      }
    }
  });

  it('constrains ProjectSelectorControl label and native select even when an unselected option has a long schema-valid displayName', async () => {
    const onSelectProject = vi.fn();
    const projects = [
      { id: 'prj_short', code: 'PRJ-0001', name: 'Header Responsive Fleet', status: 'active' },
      {
        id: 'prj_long',
        code: 'PRJ-0002',
        name: 'North America Manufacturing Quality Assurance and Validation Project',
        status: 'active',
      },
    ];

    await act(async () => {
      root.render(
        <ProjectSelectorControl
          projects={projects}
          projectId="prj_short"
          onSelectProject={onSelectProject}
        />
      );
    });

    const label = container.querySelector('label');
    const select = container.querySelector<HTMLSelectElement>('[data-testid="project-selector"]');
    expect(label).not.toBeNull();
    expect(select).not.toBeNull();

    // Label and native select must both constrain max-width & min-width so a long unselected option cannot widen 390px layout
    expect(label?.style.display).toBe('inline-flex');
    expect(label?.style.maxWidth).toBe('100%');
    expect(['0', '0px']).toContain(label?.style.minWidth);

    expect(select?.style.maxWidth).toBe('100%');
    expect(['0', '0px']).toContain(select?.style.minWidth);
    expect(select?.style.overflow).toBe('hidden');
    expect(select?.style.textOverflow).toBe('ellipsis');
    expect(select?.value).toBe('prj_short');
    expect(select?.title).toBe('Header Responsive Fleet');

    // Both options preserve their full canonical display names and selection remains functional
    const options = Array.from(select?.querySelectorAll('option') || []);
    expect(options.map((o) => o.textContent)).toEqual([
      '프로젝트 선택',
      'Header Responsive Fleet',
      'North America Manufacturing Quality Assurance and Validation Project',
    ]);

    await act(async () => {
      select!.value = 'prj_long';
      select!.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(onSelectProject).toHaveBeenCalledWith('prj_long');
  });

  it('scrolls nav synchronously on focus so clipped Terminal and backward-tabbed tabs plus focus rings stay fully inside nav', async () => {
    await act(async () => {
      root.render(
        <Header
          currentTheme="dark"
          onToggleTheme={vi.fn()}
          onlineNodesCount={1}
          totalNodesCount={1}
          activeTab="dashboard"
          onSelectTab={vi.fn()}
          currentUser={{ id: 'oidc:test', name: 'oidc:test', role: 'operator' }}
          onLogout={vi.fn()}
          onSwitchToDesktop={vi.fn()}
        />
      );
    });

    const nav = container.querySelector<HTMLElement>('header nav');
    const terminalBtn = container.querySelector<HTMLButtonElement>('[data-testid="header-tab-terminal"]');
    const dashboardBtn = container.querySelector<HTMLButtonElement>('[data-testid="header-tab-dashboard"]');
    const loginBtn = container.querySelector<HTMLButtonElement>('[data-testid="header-tab-login"]');
    expect(nav).not.toBeNull();
    expect(terminalBtn).not.toBeNull();
    expect(dashboardBtn).not.toBeNull();
    expect(loginBtn).not.toBeNull();

    // Nav must provide breathing room for the 4px (:focus-visible 2px outline + 2px offset) focus ring
    expect(nav!.style.padding).toContain('5px');
    expect(nav!.style.padding).toContain('8px');
    expect(loginBtn!.style.marginRight).toBe('8px');

    // Simulate Codex's exact 390px geometry where Terminal was clipped at right edge (338.08..421.94 vs nav 16..374)
    nav!.scrollLeft = 1200;
    vi.spyOn(nav!, 'getBoundingClientRect').mockReturnValue({
      left: 16,
      right: 374,
      top: 40,
      bottom: 85,
      width: 358,
      height: 45,
      x: 16,
      y: 40,
      toJSON: () => ({}),
    } as DOMRect);
    vi.spyOn(terminalBtn!, 'getBoundingClientRect').mockReturnValue({
      left: 338.08,
      right: 421.94,
      top: 45,
      bottom: 80,
      width: 83.86,
      height: 35,
      x: 338.08,
      y: 45,
      toJSON: () => ({}),
    } as DOMRect);

    await act(async () => {
      terminalBtn!.focus();
    });
    // Right overflow past visibleRight (374 - 8 = 366) is 421.94 - 366 = 55.94 -> ceil = 56
    expect(nav!.scrollLeft).toBe(1256);

    // Simulate backward Shift+Tab to a left-clipped tab (-20..60 vs nav 16..374)
    vi.spyOn(dashboardBtn!, 'getBoundingClientRect').mockReturnValue({
      left: -20,
      right: 60,
      top: 45,
      bottom: 80,
      width: 80,
      height: 35,
      x: -20,
      y: 45,
      toJSON: () => ({}),
    } as DOMRect);

    await act(async () => {
      dashboardBtn!.focus();
    });
    // Left deficit before visibleLeft (16 + 8 = 24) is 24 - (-20) = 44 -> scrollLeft decreases by 44
    expect(nav!.scrollLeft).toBe(1212);
  });
});
