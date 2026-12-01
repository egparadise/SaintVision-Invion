import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  validateProjectNodeCertificateObservationResponse,
  validateTerminalBrowserOutput,
} from '../src/contracts/core-schema-validators.generated';

const webRoot = resolve(import.meta.dirname, '..');
const repoRoot = resolve(webRoot, '../..');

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
    expect(swSource).toContain("no-store");
    expect(swSource).not.toMatch(/STATIC_ASSETS\s*=\s*\[[^\]]*['"]\/index\.html['"]/s);
    expect(existsSync(resolve(webRoot, 'public/favicon.svg'))).toBe(true);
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
