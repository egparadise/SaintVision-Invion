// @vitest-environment happy-dom
// Where the bar stands and what it leaves uncovered needs a real layout: tests/integration/test_expiry_warning.py.
import { readFileSync } from 'node:fs';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/app/App';
import * as session from '../src/features/auth/session';
import * as client from '../src/shared/api/client';
import * as projects from '../src/shared/api/projectObservation';

let host: HTMLDivElement;
let root: Root;
const settle = () => act(async () => { await new Promise((go) => setTimeout(go, 30)); });
const bars = () => [...document.querySelectorAll('[data-testid="session-expiring"]')];
const warn = () => act(async () => { window.dispatchEvent(new Event('session-expiring')); });
const button = (text: string) => [...host.querySelectorAll('button')].find((b) => b.textContent?.includes(text))!;

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{"status":"ok"}', { headers: { 'content-type': 'application/json' } })));
  history.replaceState(null, '', '/callback');
  localStorage.clear();
  vi.spyOn(session, 'completeLogin').mockResolvedValue({ token: 't', user: { id: 'person', name: 'Person', role: 'r', tenantId: 'tenant' },
    expiresAt: Math.floor(Date.now() / 1000) + 1800 } as never);
  vi.spyOn(client, 'apiClient').mockRejectedValue(new Error('not read here'));
  vi.spyOn(projects, 'fetchProjects').mockResolvedValue([{ id: 'prj_01ARZ3NDEKTSV4RRFFQ69G5FAV', name: 'P', tenantId: 'tenant',
    createdAt: '2026-12-31T00:00:00Z' }] as never);
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  await act(async () => root.render(<App />));
  await settle();
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  client.onUnauthorized(null);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('the warning one minute before the login ends', () => {
  it('leaves the focus alone and is the same element in the portal, its pages and the Web Desktop', async () => {
    expect(bars()).toHaveLength(0);
    const at = button('Runs 실행');
    at.focus();
    await warn();
    expect(bars()).toHaveLength(1);
    const bar = bars()[0];
    expect(bar.getAttribute('role')).toBe('alert');
    expect(bar.textContent).toMatch(/^로그인이 1분 안에 끝납니다\./);
    expect(document.activeElement).toBe(at);
    await act(async () => at.click());
    await act(async () => button('Web Desktop').click());
    expect(host.querySelector('[data-testid="desktop-shell-container"]')).toBeTruthy();
    // A new element with the role alert would be read out again.
    expect(bars()).toEqual([bar]);
    await warn();
    expect(bars()).toEqual([bar]);
  });

  it('gives its height back when it goes', async () => {
    await warn();
    expect(document.documentElement.style.getPropertyValue('--expiry-bar')).toBe('0px'); // nothing is laid out here
    await act(async () => button('로그아웃').click());
    expect(bars()).toHaveLength(0);
    expect(document.documentElement.style.getPropertyValue('--expiry-bar')).toBe('');
  });

  it('everything that sticks or floats starts below it', () => {
    const css = readFileSync('src/index.css', 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
    expect(css).toMatch(/\.portal-header \{\s*position: sticky;\s*top: var\(--expiry-bar\);/);
    expect(css).toMatch(/\[aria-modal="true"\][^{]*\{\s*top: var\(--expiry-bar\) !important;/);
    expect(css).toMatch(/html \{\s*--expiry-bar: 0px;\s*scroll-padding-top: var\(--expiry-bar\);/);
  });
});
