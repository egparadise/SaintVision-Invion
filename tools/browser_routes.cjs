// Resolve actual browser calls, excluding comments, JSX captions and proxy examples.
const fs = require('node:fs');
const path = require('node:path');
const root = process.argv[2];
const ts = require(require.resolve('typescript', {paths: [root, process.cwd(), path.resolve(__dirname, '../apps/web')]}));
const calls = [], unresolved = [];
// Keep a missing alternative visible even when another branch resolves.
const unknown = '\0';
function alternatives(branches, resolve) {
  const groups = branches.map(branch => resolve(branch));
  if (!groups.some(group => group.length)) return [];
  return [...new Set(groups.flatMap(group => group.length ? group : [unknown]))];
}

function returned(fn) {
  if (!fn.body) return [];
  if (!ts.isBlock(fn.body)) return [fn.body];
  const results = [];
  function visit(node) {
    if (ts.isFunctionLike(node) || ts.isClassLike(node)) return;
    if (ts.isReturnStatement(node)) results.push(node.expression);
    else ts.forEachChild(node, visit);
  }
  visit(fn.body);
  return results;
}

function bindings(src, vars, exportedOnly=false) {
  for (const stmt of src.statements) {
    if (exportedOnly && !stmt.modifiers?.some(m => m.kind === ts.SyntaxKind.ExportKeyword)) continue;
    if (ts.isFunctionDeclaration(stmt) && stmt.name) vars.set('fn:'+stmt.name.text, returned(stmt));
    if (ts.isVariableStatement(stmt)) {
      for (const d of stmt.declarationList.declarations)
        if (d.initializer && (ts.isArrowFunction(d.initializer) || ts.isFunctionExpression(d.initializer))) vars.set('fn:'+d.name.text, returned(d.initializer));
    }
  }
}

function visitFile(file) {
  const src = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true);
  const filename = path.basename(file);
  const initial = new Map(), argumentsByName = new Map();
  bindings(src, initial);
  for (const stmt of src.statements) {
    if (!ts.isImportDeclaration(stmt)) continue;
    const names = stmt.importClause?.namedBindings, spec = stmt.moduleSpecifier.text;
    if (!names || !ts.isNamedImports(names) || !/^(?:@|\.\.?)\//.test(spec)) continue;
    const base = spec.startsWith('@/') ? path.resolve(root, spec.slice(2)) : path.resolve(path.dirname(file), spec);
    if (path.relative(root, base).startsWith('..')) continue;
    const target = ['.ts','.tsx','.js'].map(ext=>base+ext).find(f=>fs.existsSync(f));
    if (!target) continue;
    const exports = new Map();
    bindings(ts.createSourceFile(target, fs.readFileSync(target,'utf8'), ts.ScriptTarget.Latest, true), exports, true);
    for (const name of names.elements) {
      const expr = exports.get('fn:'+(name.propertyName || name.name).text);
      if (expr) initial.set('fn:'+name.name.text, expr);
    }
  }
  let collecting = true;
  function walk(n, vars) {

    function values(e, depth = 0) {
      if (!e || depth > 10) return [];
      const sub = x => values(x, depth+1);
      if (ts.isParenthesizedExpression(e) || ts.isAsExpression(e)) return sub(e.expression);
      if (ts.isStringLiteralLike(e)) return [e.text];
      if (ts.isIdentifier(e)) return vars.get(e.text) || [];
      if (ts.isConditionalExpression(e)) return alternatives([e.whenTrue, e.whenFalse], sub);
      if (ts.isCallExpression(e) && ts.isIdentifier(e.expression)) {
        const fn = vars.get("fn:"+e.expression.text);
        if (fn) return alternatives(fn, sub);
      }
      if (ts.isBinaryExpression(e) && e.operatorToken.kind===ts.SyntaxKind.PlusToken)
        return sub(e.left).flatMap(x => (sub(e.right).length ? sub(e.right) : ['{}']).map(y => x+y));
      if (ts.isTemplateExpression(e)) {
        let result = [e.head.text];
        for (const span of e.templateSpans) {
          let items = sub(span.expression);
          if (!items.length) items = ['{}'];
          result = result.flatMap(a => items.map(b => a + b + span.literal.text));
        }
        return result;
      }
      return [];
    }
    function verbs(options) {
      if (!options) return ["GET"];
      if (ts.isIdentifier(options)) return vars.get("verbs:"+options.text) || [];
      if (ts.isConditionalExpression(options)) return alternatives([options.whenTrue, options.whenFalse], verbs);
      if (!ts.isObjectLiteralExpression(options)) return [];
      const prop = options.properties.find(p => p.name?.getText(src).replace(/["']/g,"")==="method");
      if (prop) return values(prop.initializer).map(m=>m.toUpperCase());
      return options.properties.some(ts.isSpreadAssignment) ? [] : ["GET"];
    }
    if (ts.isFunctionDeclaration(n) && n.name && n.body) {
      vars.set("fn:"+n.name.text, returned(n));
    }
    if (ts.isFunctionLike(n) || ts.isBlock(n)) vars = new Map(vars);
    if (!collecting && ts.isFunctionDeclaration(n) && n.name) {
      const args = argumentsByName.get(n.name.text);
      if (args) n.parameters.forEach((p,i) => {
        if (ts.isIdentifier(p.name) && args.every(a => a[i]?.length))
          vars.set(p.name.text, [...new Set(args.flatMap(a => a[i]))]);
      });
    }
    if (ts.isParameter(n) && ts.isIdentifier(n.name) && n.type
        && (ts.isUnionTypeNode(n.type) ? n.type.types : [n.type]).every(t =>
          t.kind === ts.SyntaxKind.UndefinedKeyword || ts.isTypeLiteralNode(t) && t.members.every(member => member.name?.getText(src) === 'signal')))
      vars.set("verbs:"+n.name.text, ["GET"]);
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name)) {
      if (n.initializer && (ts.isArrowFunction(n.initializer) || ts.isFunctionExpression(n.initializer)))
        vars.set("fn:"+n.name.text, returned(n.initializer));
      const options = values(n.initializer);
      vars.set(n.name.text, options);
      vars.set("verbs:"+n.name.text, verbs(n.initializer));
      if (!collecting && n.name.text==='expectedPath' && filename==='terminalTicket.ts')
        for (const value of options) calls.push(['WS',value]);
    }
    if (ts.isBinaryExpression(n) && n.operatorToken.kind===ts.SyntaxKind.EqualsToken && ts.isIdentifier(n.left))
      vars.set(n.left.text, values(n.right));
    if (ts.isCallExpression(n) || ts.isNewExpression(n)) {
      const kind = n.expression.getText(src);
      if (collecting) {
        if (initial.has('fn:'+kind)) {
          if (!argumentsByName.has(kind)) argumentsByName.set(kind, []);
          argumentsByName.get(kind).push((n.arguments || []).map(arg=>values(arg)));
        }
      } else if (['apiClient','fetch','WebSocket','EventSource'].includes(kind) ||
          (kind==='get' && filename==='fabricObservation.ts')) {
        const [arg, options] = n.arguments || [];
        const paths = values(arg);
        const position = path.relative(root,file)+':'+(src.getLineAndCharacterOfPosition(n.getStart()).line+1);
        const methods = kind==="WebSocket" ? ["WS"] : kind==="get" ? ["GET"] : verbs(options);
        let found=false, partial=false;
        for (let value of paths) {
          value=value.split('?')[0].replace(/([\w-])\{\}$/,'$1');
          if (!value.startsWith('/v1/') || value.includes(unknown)) {
            partial = true;
            continue;
          }
          found=true;
          if (!methods.length || methods.includes(unknown)) unresolved.push(position+' unknown method');
          for (const method of methods) if (method !== unknown) calls.push([method,value]);
        }
        if ((!found || partial) && kind==='apiClient' && !(filename==='fabricObservation.ts' && arg.getText(src)==='path'))
          unresolved.push(position+' unresolved API path');
      }
    }
    ts.forEachChild(n, child => walk(child,vars));
  }
  walk(src,new Map(initial));
  collecting = false;
  walk(src,new Map(initial));
}
function scan(dir) {
  for (const it of fs.readdirSync(dir,{withFileTypes:true})) {
    const file = path.join(dir,it.name);
    if (it.isDirectory() && !['node_modules','__tests__'].includes(it.name)) scan(file);
    if (it.isFile() && /\.[jt]sx?$/.test(file) && !/\.(test|spec)\./.test(file)) visitFile(file);
  }
}
scan(root);
process.stdout.write(JSON.stringify({calls,unresolved}));
