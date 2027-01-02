// @vitest-environment node
// Every write the web sends, compared with the routes the server really defines. A fake answer accepts a request
// that the server refuses for a missing header, so nothing here is faked: both sides are read from their source.
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import ts from 'typescript';
import { describe, expect, it } from 'vitest';

const web = resolve(__dirname, '..');
const repository = resolve(web, '../..');
const WRITES = ['POST', 'PUT', 'PATCH', 'DELETE'];
const filesIn = (folder: string, name: RegExp): string[] => readdirSync(folder, { withFileTypes: true }).flatMap((entry) =>
  entry.isDirectory() ? filesIn(join(folder, entry.name), name) : name.test(entry.name) ? [join(folder, entry.name)] : []);
const text = (file: string) => readFileSync(file, 'utf8').replaceAll('\r\n', '\n');

// ---- the server ----
interface Route { method: string; path: string; key: boolean; headers: string[]; raw: boolean; where: string }
const REQUIRES_KEY = /\bkey\(request\)|\b_require_idempotency_key\(/;

/** The value of a path written as literals, names and +, as the route definitions do. */
function pathValue(expression: string, source: string, before: number): string {
  return expression.split(/\s\+\s/).map((part) => {
    const [, literal, name, from, to] = part.trim().match(/^(?:f?"([^"]*)"|f?'(?:[^']*)'|(\w+)(?:\.replace\("([^"]*)", "([^"]*)"\))?)$/) ?? [];
    let value = literal;
    if (name) {
      const set = [...source.slice(0, before).matchAll(new RegExp(`^[ ]*${name} = (.+(?:\\n[ ]+".*)*|\\(\\n(?:[ ]+f?".*\\n)+\\))`, 'gm'))].at(-1);
      if (!set) throw new Error(`the path ${expression} names ${name}, which is not defined`);
      const pieces = set[1].replace(/^\(|\)$/g, '').trim();
      value = pieces.includes('\n') ? [...pieces.matchAll(/f?"([^"]*)"/g)].map((it) => it[1]).join('') : pathValue(pieces, source, set.index!);
      if (from !== undefined) value = value.replace(from, to);
    }
    if (value === undefined) throw new Error(`the path ${expression} cannot be read`);
    return value.replace(/\{([A-Z_]+)\}/g, (_all, constant) => pathValue(constant, source, before));
  }).join('');
}

/** The text of every function, and whether it asks for a key itself or through a function beside it. */
function functionsOf(source: string) {
  const lines = source.split('\n');
  const found = lines.flatMap((line, at) => {
    const [, indent, name] = line.match(/^( *)(?:async )?def (\w+)\(/) ?? [];
    if (name === undefined) return [];
    let end = at + 1;
    while (end < lines.length && (!lines[end].trim() || lines[end].search(/\S/) > indent.length || /^ *\)/.test(lines[end]))) end += 1;
    return [{ name, line: at, body: lines.slice(at, end).join('\n') }];
  });
  const asking = new Set(found.filter((it) => REQUIRES_KEY.test(it.body.replace(/^.*def _require_idempotency_key.*$/m, ''))).map((it) => it.name));
  return found.map((it) => ({ ...it,
    key: asking.has(it.name) || [...asking].some((name) => new RegExp(`(?<!def )\\b${name}\\(`).test(it.body)) }));
}

function serverRoutes(): Route[] {
  const files = [...filesIn(join(repository, 'services/control-plane/src/inv'), /^(app|user_upload_api)\.py$/), ...filesIn(join(repository, 'src/saintvision/api/v1'), /\.py$/)];
  return files.flatMap((file) => {
    const source = text(file);
    const functions = functionsOf(source);
    const prefix = file.includes('saintvision') ? '/v1' : '';
    const route = (method: string, path: string, handler: typeof functions[number] | undefined): Route => {
      if (!handler) throw new Error(`no function for ${method} ${path} in ${file}`);
      return {
        method, path: (prefix + path).replace(/\{[^}]+\}/g, '{}'), key: handler.key, raw: handler.body.includes('file_part_length'),
        headers: [...handler.body.matchAll(/Header\(alias="([^"]+)"\)/g)].map((it) => it[1]), where: `${relative(repository, file)} ${handler.name}`,
      };
    };
    const lineOf = (index: number) => source.slice(0, index).split('\n').length - 1;
    const decorated = [...source.matchAll(/^ *@\w+\.(post|put|patch|delete)\(\s*([^,\n]+?)\s*(?:,|\)\n|\n)/gm)].map((it) =>
      route(it[1].toUpperCase(), pathValue(it[2], source, it.index!), functions.find((fn) => fn.line > lineOf(it.index!))));
    const added = [...source.matchAll(/router\.add_api_route\(\s*((?:[^(),]|\([^)]*\))+),\s*(\w+),\s*methods=\["(\w+)"\]/g)]
      .filter((it) => WRITES.includes(it[3])).flatMap((it) => {
        const handler = functions.filter((fn) => fn.name === it[2] && fn.line < lineOf(it.index!)).at(-1) ?? functions.find((fn) => fn.name === it[2]);
        const paths = it[1] === 'path' ? [...source.matchAll(/_collection\(router, "([^"]+)"/g)].map((call) => call[1]) : [pathValue(it[1], source, it.index!)];
        return paths.map((path) => route(it[3], path, handler));
      });
    const written = [...source.matchAll(/^ *@\w+\.(?:post|put|patch|delete)\(|methods=\[[^\]]*"(?:POST|PUT|PATCH|DELETE)"/gm)].length;
    expect(decorated.length + added.filter((it, at) => added.findIndex((other) => other.where === it.where && other.method === it.method) === at).length,
      `every write route of ${file}`).toBe(written);
    return [...decorated, ...added];
  });
}

// ---- the web ----
const program = new Map<string, ts.SourceFile>();
const sourceOf = (file: string) => {
  if (!program.has(file)) program.set(file, ts.createSourceFile(file, text(file), ts.ScriptTarget.Latest, true));
  return program.get(file)!;
};
type Named = ts.VariableDeclaration | ts.ParameterDeclaration | ts.FunctionDeclaration;
const isNamed = (node: ts.Node): node is Named => ts.isVariableDeclaration(node) || ts.isParameter(node) || ts.isFunctionDeclaration(node);

function declared(name: string, from: ts.Node): Named | null {
  for (let scope: ts.Node | undefined = from; scope; scope = scope.parent) {
    let found: Named | null = null;
    const look = (node: ts.Node) => {
      if (isNamed(node) && node.name && ts.isIdentifier(node.name) && node.name.text === name) found ??= node;
      // What another function declares inside is not visible here.
      if (!ts.isFunctionLike(node) && !(ts.isBlock(node) && node !== scope)) ts.forEachChild(node, look);
    };
    if (ts.isFunctionLike(scope)) scope.parameters.forEach(look);
    else if (ts.isBlock(scope) || ts.isSourceFile(scope)) ts.forEachChild(scope, look);
    if (found) return found;
    if (ts.isSourceFile(scope)) {
      for (const it of scope.statements) {
        if (!ts.isImportDeclaration(it) || !ts.isStringLiteral(it.moduleSpecifier) || !it.importClause?.namedBindings || !ts.isNamedImports(it.importClause.namedBindings)) continue;
        const binding = it.importClause.namedBindings.elements.find((element) => element.name.text === name);
        const to = it.moduleSpecifier.text;
        if (!binding || !/^[.@]/.test(to)) continue;
        const base = to.startsWith('@/') ? join(web, 'src', to.slice(2)) : resolve(dirname(scope.fileName), to);
        const file = [`${base}.ts`, `${base}.tsx`, join(base, 'index.ts')].find((path) => sources.includes(path));
        return file ? declared((binding.propertyName ?? binding.name).text, sourceOf(file)) : null;
      }
    }
  }
  return null;
}

const join2 = (left: string[], right: string[]) => left.flatMap((a) => right.map((b) => a + b));
/** Every address an expression can stand for, with {} for what is only known at run time. */
function addresses(node: ts.Expression): string[] {
  if (ts.isStringLiteralLike(node)) return [node.text];
  if (ts.isParenthesizedExpression(node) || ts.isAsExpression(node)) return addresses(node.expression);
  if (ts.isTemplateExpression(node)) {
    return node.templateSpans.reduce((all, span) => join2(join2(all, addresses(span.expression)), [span.literal.text]), [node.head.text]);
  }
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) return join2(addresses(node.left), addresses(node.right));
  if (ts.isConditionalExpression(node)) return [...addresses(node.whenTrue), ...addresses(node.whenFalse)];
  if (ts.isIdentifier(node)) {
    const it = declared(node.text, node);
    if (it && ts.isVariableDeclaration(it) && it.initializer) return addresses(it.initializer);
  }
  if (ts.isCallExpression(node) && ts.isIdentifier(node.expression)) {
    const it = declared(node.expression.text, node);
    const body = it && (ts.isFunctionDeclaration(it) ? it.body : ts.isVariableDeclaration(it) && it.initializer && ts.isArrowFunction(it.initializer) ? it.initializer.body : undefined);
    if (body && !ts.isBlock(body)) return addresses(body);
    if (body) {
      const returned: string[] = [];
      const look = (child: ts.Node) => {
        if (ts.isReturnStatement(child) && child.expression) returned.push(...addresses(child.expression));
        else if (!ts.isFunctionLike(child)) ts.forEachChild(child, look);
      };
      look(body);
      return returned;
    }
  }
  return ['{}'];
}

/** The options of a call, as the objects they can be. */
function optionsOf(node: ts.Expression): ts.ObjectLiteralExpression[] {
  if (ts.isObjectLiteralExpression(node)) return [node];
  if (ts.isParenthesizedExpression(node) || ts.isAsExpression(node)) return optionsOf(node.expression);
  if (ts.isConditionalExpression(node)) return [...optionsOf(node.whenTrue), ...optionsOf(node.whenFalse)];
  const it = ts.isIdentifier(node) ? declared(node.text, node) : null;
  return it && ts.isVariableDeclaration(it) && it.initializer ? optionsOf(it.initializer) : [];
}
const member = (object: ts.ObjectLiteralExpression, name: string): ts.Expression | undefined => {
  const it = object.properties.find((property) => property.name && (ts.isIdentifier(property.name) || ts.isStringLiteral(property.name)) && property.name.text === name);
  return it && (ts.isPropertyAssignment(it) ? it.initializer : ts.isShorthandPropertyAssignment(it) ? it.name : undefined);
};
/** A key that may be left out is no key. */
const certain = (key: ts.Expression | undefined): boolean => {
  if (!key) return false;
  const it = ts.isIdentifier(key) ? declared(key.text, key) : null;
  return !(it && ts.isParameter(it) && (it.questionToken || /undefined|null/.test(it.type?.getText() ?? '')));
};

interface Write { where: string; method: string; paths: string[]; key: boolean; body: boolean; headers: string[] }
const sources = filesIn(join(web, 'src'), /\.tsx?$/).filter((file) => !/\.(test|d)\.tsx?$/.test(file));
function webWrites(): { writes: Write[]; unread: string[] } {
  const writes: Write[] = []; const unread: string[] = [];
  for (const file of sources) {
    const source = sourceOf(file);
    const taken = new Set<ts.Node>();
    // A method given anywhere else would reach the server on a way this test does not follow.
    const rest = (node: ts.Node) => {
      ts.forEachChild(node, rest);
      const value = (ts.isPropertyAssignment(node) && node.name.getText().replace(/['"]/g, '') === 'method' && node.initializer) ||
        (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken && /\.method$/.test(node.left.getText()) && node.right);
      if (value && !taken.has(value) && !(ts.isStringLiteralLike(value) && !WRITES.includes(value.text.toUpperCase()))) {
        unread.push(`${relative(web, file).replaceAll('\\', '/')}:${source.getLineAndCharacterOfPosition(value.getStart()).line + 1}`);
      }
    };
    const look = (node: ts.Node) => {
      ts.forEachChild(node, look);
      if (!ts.isCallExpression(node) || !/^(?:window\.|globalThis\.)?(?:apiClient|fetch)$/.test(node.expression.getText())) return;
      const where = `${relative(web, file).replaceAll('\\', '/')}:${source.getLineAndCharacterOfPosition(node.getStart()).line + 1}`;
      const [address, options] = node.arguments;
      if (!options) return;
      const found = optionsOf(options);
      for (const it of found) {
        const method = member(it, 'method');
        if (!method) continue;
        taken.add(method);
        if (!ts.isStringLiteralLike(method)) { unread.push(where); continue; }
        if (!WRITES.includes(method.text)) continue;
        const headers = member(it, 'headers');
        const names = headers && ts.isObjectLiteralExpression(headers) ? headers.properties.map((header) => header.name?.getText().replace(/['"]/g, '') ?? '') : [];
        writes.push({ where, method: method.text, paths: [...new Set(addresses(address).map((path) => path.split('?')[0]))],
          key: certain(member(it, 'idempotencyKey')) || names.includes('Idempotency-Key'), body: Boolean(member(it, 'body')),
          headers: [...names, ...(headers && /application\/octet-stream/.test(headers.getText()) ? ['raw'] : [])] });
      }
    };
    look(source);
    rest(source);
  }
  return { writes, unread };
}

/** Requests whose address is not the server's: the login provider's token endpoint. */
const LOGIN_PROVIDER = ['src/features/auth/approvalLogin.ts', 'src/features/auth/session.ts'];
const routes = serverRoutes();
const { writes, unread } = webWrites();
const toServer = writes.filter((it) => !LOGIN_PROVIDER.some((file) => it.where.startsWith(file)));
const matching = (method: string, path: string) => routes.filter((it) => it.method === method && it.path === path);

describe('what the web writes, against the routes of the server', () => {
  it('reads both sides', () => {
    expect(routes.length).toBeGreaterThan(80); expect(toServer.length).toBeGreaterThan(60);
    expect(matching('POST', '/v1/operations/containment-approvals/{}/decision')).toMatchObject([{ key: true }]);
    expect(matching('POST', '/v1/operations/containment-approvals/{}/challenge')).toMatchObject([{ key: false }]);
    expect(matching('POST', '/v1/projects/{}/models')).toMatchObject([{ key: true }]);
    expect(matching('POST', '/v1/discovery/announcements')).toMatchObject([{ headers: ['X-Inv-Tenant'] }]);
    expect(unread).toEqual([]);
    for (const it of writes.filter((write) => !toServer.includes(write))) expect(it.paths, it.where).toEqual(['{}']);
  });

  it('goes only to addresses the server has', () => {
    expect(toServer.flatMap((it) => it.paths.filter((path) => !matching(it.method, path).length).map((path) => `${it.where} ${it.method} ${path}`))).toEqual([]);
  });

  it('sends an Idempotency-Key wherever the server refuses a request without one', () => {
    expect(toServer.flatMap((it) => it.key ? [] : it.paths.filter((path) => matching(it.method, path).some((route) => route.key))
      .map((path) => `${it.where} ${it.method} ${path}`))).toEqual([]);
  });

  it('sends the other headers a route asks for', () => {
    expect(toServer.flatMap((it) => it.paths.flatMap((path) => matching(it.method, path)).flatMap((route) =>
      route.headers.filter((header) => !it.headers.includes(header)).map((header) => `${it.where} ${header}`)))).toEqual([]);
  });

  it('sends a JSON object with every write but DELETE, and raw bytes only as a part of a file', () => {
    expect(text(join(repository, 'services/control-plane/src/inv/app.py'))).toContain('if scope["method"] in {"POST", "PUT", "PATCH"}:');
    expect(toServer.filter((it) => it.method !== 'DELETE' && !it.body).map((it) => it.where)).toEqual([]);
    expect(toServer.filter((it) => it.headers.includes('raw')).flatMap((it) => it.paths)).toEqual(['/v1/projects/{}/storage/uploads/{}/parts/{}']);
  });
});
