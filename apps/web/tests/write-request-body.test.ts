// @vitest-environment node
import { readFileSync, readdirSync } from 'node:fs';
import { join, relative } from 'node:path';
import ts from 'typescript';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { activateStorageContribution, addPoolMember } from '@/features/desktop/fabricControlApi';

/**
 * The server's HTTP boundary (services/control-plane/src/inv/app.py) refuses every POST, PUT
 * and PATCH whose body is not a JSON object with 422 VAL-0003, whatever the route reads.
 * DELETE is not checked there.
 */
const NEEDS_BODY = new Set(['POST', 'PUT', 'PATCH']);
const SRC = join(process.cwd(), 'src');

function nameOf(property: ts.ObjectLiteralElementLike): string | null {
  const name = property.name;
  return name && (ts.isIdentifier(name) || ts.isStringLiteral(name)) ? name.text : null;
}

/** Every HTTP method an expression can produce, or null when it cannot be read from the source. */
function methodsOf(node: ts.Expression): string[] | null {
  if (ts.isStringLiteralLike(node)) return [node.text.toUpperCase()];
  if (ts.isParenthesizedExpression(node) || ts.isAsExpression(node)) return methodsOf(node.expression);
  if (ts.isConditionalExpression(node)) {
    const [yes, no] = [methodsOf(node.whenTrue), methodsOf(node.whenFalse)];
    return yes && no ? [...yes, ...no] : null;
  }
  return null;
}

/** Request options that send a write without a body, as `file:line`. */
function bodilessWrites(file: string, text: string): { writes: number; faults: string[] } {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true,
    file.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const faults: string[] = [];
  let writes = 0;
  const visit = (node: ts.Node): void => {
    if (ts.isObjectLiteralExpression(node)) {
      const method = node.properties.find((p) => nameOf(p) === 'method');
      if (method) {
        const methods = ts.isPropertyAssignment(method) ? methodsOf(method.initializer) : null;
        if (!methods || methods.some((m) => NEEDS_BODY.has(m))) {
          writes += 1;
          const body = node.properties.find((p) => nameOf(p) === 'body');
          const empty = body && ts.isPropertyAssignment(body) &&
            (body.initializer.kind === ts.SyntaxKind.NullKeyword || body.initializer.getText() === 'undefined');
          if (!body || empty) {
            faults.push(`${file}:${source.getLineAndCharacterOfPosition(method.getStart()).line + 1}`);
          }
        }
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return { writes, faults };
}

describe('write requests carry the body the server requires', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('leaves no POST, PUT or PATCH in the web app without a body', () => {
    const files = (readdirSync(SRC, { recursive: true }) as string[])
      .filter((name) => /\.tsx?$/.test(name) && !name.endsWith('.d.ts'))
      .map((name) => join(SRC, name));
    const results = files.map((file) =>
      bodilessWrites(relative(SRC, file).replaceAll('\\', '/'), readFileSync(file, 'utf8')));
    expect(results.flatMap((r) => r.faults)).toEqual([]);
    // Guards the scan itself: an empty or misplaced source tree must not pass.
    expect(results.reduce((sum, r) => sum + r.writes, 0)).toBeGreaterThan(40);
  });

  it.each([
    ["apiClient('/v1/x', { method: 'POST' })", 1],
    ["apiClient('/v1/x', { method: 'put', idempotencyKey: k })", 1],
    ["apiClient('/v1/x', { method: 'PATCH', body: undefined })", 1],
    ["apiClient('/v1/x', { method: on ? 'PUT' : 'DELETE' })", 1],
    ["apiClient('/v1/x', { method })", 1],
    ["apiClient('/v1/x', { method: 'POST', body: '{}' })", 0],
    ["apiClient('/v1/x', { method: 'DELETE' })", 0],
    ["apiClient('/v1/x', { method: 'GET' })", 0],
  ])('judges %s', (code, faults) => {
    expect(bodilessWrites('sample.ts', code).faults).toHaveLength(faults);
  });

  it.each([
    ['storage activation', 'POST', () => activateStorageContribution('ctr_1')],
    ['pool member', 'PUT', () => addPoolMember('pol_1', 'nod_1')],
  ])('sends a JSON object for %s', async (_name, method, send) => {
    const fetch = vi.fn(async (_url: string, _init: RequestInit) =>
      new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }));
    vi.stubGlobal('fetch', fetch);
    await send();
    const init = fetch.mock.calls[0]![1];
    expect(init.method).toBe(method);
    expect(init.body).toBe('{}');
    expect(new Headers(init.headers).get('content-type')).toBe('application/json');
  });
});
