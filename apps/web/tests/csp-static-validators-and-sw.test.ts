import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';
import validateProjectNodeCertificateObservationResponse from '../src/contracts/node-certificate-validator.mjs';
import { validateTerminalBrowserOutput } from '../src/contracts/core-schema-validators.generated';

const webRoot = resolve(import.meta.dirname, '..');
const repoRoot = resolve(webRoot, '../..');

interface FakeResponse {
  status: number;
  ok: boolean;
  type: string;
  body: string;
  headers: { get: (name: string) => string | null };
  clone: () => FakeResponse;
}

function makeFakeResponse(body: string, cacheControl = ''): FakeResponse {
  const res: FakeResponse = {
    status: 200,
    ok: true,
    type: 'basic',
    body,
    headers: {
      get: (name: string) => (name.toLowerCase() === 'cache-control' ? cacheControl : null),
    },
    clone: () => makeFakeResponse(body, cacheControl),
  };
  return res;
}

function loadServiceWorkerHarness(fetchImpl: (input: unknown) => Promise<FakeResponse>) {
  const swSource = readFileSync(resolve(webRoot, 'public/sw.js'), 'utf8');
  const listeners = new Map<string, (event: any) => void>();
  const store = new Map<string, Map<string, FakeResponse>>();

  const cacheKeyOf = (req: unknown) => {
    if (typeof req === 'string') return req;
    const raw = (req as { url?: string })?.url ?? String(req);
    return new URL(raw, 'https://portal.sv.lan').pathname;
  };

  const cachesMock = {
    open: async (name: string) => {
      if (!store.has(name)) store.set(name, new Map());
      const bucket = store.get(name)!;
      return {
        put: async (req: unknown, resp: FakeResponse) => {
          bucket.set(cacheKeyOf(req), resp);
        },
        addAll: async () => {
          throw new Error('sw.js must not use unconditional cache.addAll() that bypasses no-store');
        },
      };
    },
    match: async (req: unknown) => {
      const key = cacheKeyOf(req);
      for (const bucket of store.values()) {
        if (bucket.has(key)) return bucket.get(key);
      }
      return undefined;
    },
    keys: async () => Array.from(store.keys()),
    delete: async (name: string) => store.delete(name),
  };

  const selfMock: any = {
    location: new URL('https://portal.sv.lan/sw.js'),
    addEventListener: (type: string, cb: (event: any) => void) => {
      listeners.set(type, cb);
    },
    skipWaiting: async () => undefined,
    clients: { claim: async () => undefined },
  };

  vm.runInNewContext(swSource, {
    self: selfMock,
    caches: cachesMock,
    fetch: fetchImpl,
    URL,
    Promise,
    Error,
  });

  return { listeners, store };
}

describe('strict deployment CSP static validators and service worker assets', () => {
  it('generated standalone validators contain no runtime eval, new Function, or CommonJS require', () => {
    const generatedJs = readFileSync(
      resolve(webRoot, 'src/contracts/core-schema-validators.generated.js'),
      'utf8',
    );
    expect(generatedJs).not.toMatch(/\beval\s*\(/);
    expect(generatedJs).not.toMatch(/new\s+Function\s*\(/);
    expect(generatedJs).not.toMatch(/\brequire\s*\(/);
  });

  it('precompiled ProjectNodeCertificateObservationResponse validator accepts canonical fixture and rejects contract drift', () => {
    const fixture = JSON.parse(
      readFileSync(
        resolve(repoRoot, 'contracts/fixtures/project-node-certificate-observation-response.json'),
        'utf8',
      ),
    );
    expect(validateProjectNodeCertificateObservationResponse(fixture)).toBe(true);

    const extraProp = { ...fixture, unexpectedField: true };
    expect(validateProjectNodeCertificateObservationResponse(extraProp)).toBe(false);

    const badTimestamp = { ...fixture, observedAt: 'not-a-timestamp' };
    expect(validateProjectNodeCertificateObservationResponse(badTimestamp)).toBe(false);
  });

  it('precompiled TerminalBrowserOutput validator enforces canonical schema bounds without runtime eval', () => {
    const validFrame = {
      sessionId: 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee',
      sequence: 0,
      cursor: 12,
      text: 'ready\r\n',
      outputMode: 'redacted-complete-lines',
    };
    expect(validateTerminalBrowserOutput(validFrame)).toBe(true);

    expect(
      validateTerminalBrowserOutput({ ...validFrame, outputMode: 'raw-unredacted' }),
    ).toBe(false);
    expect(
      validateTerminalBrowserOutput({ ...validFrame, sessionId: 'not-a-uuid' }),
    ).toBe(false);
    expect(
      validateTerminalBrowserOutput({ ...validFrame, extra: 1 }),
    ).toBe(false);
  });

  it('service worker and web manifest only reference existing public assets and avoid caching index.html or no-store', () => {
    const manifest = JSON.parse(readFileSync(resolve(webRoot, 'public/manifest.json'), 'utf8'));
    for (const icon of manifest.icons ?? []) {
      const relPath = String(icon.src || '').replace(/^\//, '');
      expect(relPath).not.toBe('vite.svg');
      expect(existsSync(resolve(webRoot, 'public', relPath))).toBe(true);
    }

    const swSource = readFileSync(resolve(webRoot, 'public/sw.js'), 'utf8');
    expect(swSource).not.toContain('/vite.svg');
    expect(swSource).toContain('/favicon.svg');
    expect(swSource).toContain('no-store');
    expect(swSource).not.toMatch(/STATIC_ASSETS\s*=\s*\[[^\]]*['"]\/index\.html['"]/s);
    expect(existsSync(resolve(webRoot, 'public/favicon.svg'))).toBe(true);
  });

  it('service worker honors Cache-Control: no-store during install and never replays stale manifest body', async () => {
    let manifestCall = 0;
    const { listeners, store } = loadServiceWorkerHarness(async (input) => {
      const path = typeof input === 'string' ? input : new URL((input as any).url).pathname;
      if (path === '/manifest.json') {
        manifestCall += 1;
        return makeFakeResponse(`{"rev":${manifestCall}}`, 'no-store');
      }
      return makeFakeResponse('<svg/>', 'no-store');
    });

    let installPromise: Promise<unknown> | undefined;
    listeners.get('install')!({ waitUntil: (p: Promise<unknown>) => { installPromise = p; } });
    await installPromise;

    const bucket = store.get('saintvision-portal-static-v2');
    expect(bucket?.size ?? 0).toBe(0);

    const fetchManifest = async () => {
      let responsePromise: Promise<FakeResponse> | undefined;
      listeners.get('fetch')!({
        request: { url: 'https://portal.sv.lan/manifest.json', method: 'GET', mode: 'cors' },
        respondWith: (p: Promise<FakeResponse>) => { responsePromise = p; },
      });
      return await responsePromise!;
    };

    const first = await fetchManifest();
    const second = await fetchManifest();
    expect(first.body).toBe('{"rev":2}');
    expect(second.body).toBe('{"rev":3}');
    expect(bucket?.size ?? 0).toBe(0);
  });

  it('service worker caches cacheable static assets at install and serves them on subsequent fetch', async () => {
    let manifestCall = 0;
    const { listeners, store } = loadServiceWorkerHarness(async (input) => {
      const path = typeof input === 'string' ? input : new URL((input as any).url).pathname;
      if (path === '/manifest.json') {
        manifestCall += 1;
        return makeFakeResponse(`{"rev":${manifestCall}}`, 'public, max-age=3600');
      }
      return makeFakeResponse('<svg/>', 'public, max-age=3600');
    });

    let installPromise: Promise<unknown> | undefined;
    listeners.get('install')!({ waitUntil: (p: Promise<unknown>) => { installPromise = p; } });
    await installPromise;

    const bucket = store.get('saintvision-portal-static-v2');
    expect(Array.from(bucket?.keys() ?? []).sort()).toEqual(['/favicon.svg', '/manifest.json']);

    let responsePromise: Promise<FakeResponse> | undefined;
    listeners.get('fetch')!({
      request: { url: 'https://portal.sv.lan/manifest.json', method: 'GET', mode: 'cors' },
      respondWith: (p: Promise<FakeResponse>) => { responsePromise = p; },
    });
    const cached = await responsePromise!;
    expect(cached.body).toBe('{"rev":1}');
    expect(manifestCall).toBe(1);
  });

  it('preserves strict deployment CSP directives without unsafe-eval or unsafe-inline', () => {
    const secHeaders = readFileSync(
      resolve(repoRoot, 'deploy/intranet/portal/security-headers.conf'),
      'utf8',
    );
    expect(secHeaders).toContain("script-src 'self'");
    expect(secHeaders).toContain("style-src 'self'");
    expect(secHeaders).not.toContain('unsafe-eval');
    expect(secHeaders).not.toContain('unsafe-inline');
  });
});
