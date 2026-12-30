// Resolve actual browser calls, excluding comments, JSX captions and proxy examples.
const fs = require('node:fs');
const path = require('node:path');
const root = process.argv[2];
const ts = require(require.resolve('typescript', {paths: [root, process.cwd()]}));
const calls = [], unresolved = [];
function visitFile(file) {
  const src = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true);
  const filename = path.basename(file);
  function walk(n, vars) {

    function values(e, depth = 0) {
      if (!e || depth > 10) return [];
      const sub = x => values(x, depth+1);
      if (ts.isParenthesizedExpression(e) || ts.isAsExpression(e)) return sub(e.expression);
      if (ts.isStringLiteralLike(e)) return [e.text];
      if (ts.isIdentifier(e)) return vars.get(e.text) || [];
      if (ts.isConditionalExpression(e)) return [...sub(e.whenTrue), ...sub(e.whenFalse)];
      if (ts.isCallExpression(e) && ts.isIdentifier(e.expression)) {
        const fn = vars.get("fn:"+e.expression.text);
        if (fn) return sub(fn);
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
      if (ts.isConditionalExpression(options)) return [...verbs(options.whenTrue),...verbs(options.whenFalse)];
      if (!ts.isObjectLiteralExpression(options)) return [];
      const prop = options.properties.find(p => p.name?.getText(src).replace(/["']/g,"")==="method");
      if (prop) return values(prop.initializer).map(m=>m.toUpperCase());
      return options.properties.some(ts.isSpreadAssignment) ? [] : ["GET"];
    }
    if (ts.isFunctionDeclaration(n) && n.name && n.body) {
      const result = n.body.statements.find(ts.isReturnStatement);
      if (result) vars.set("fn:"+n.name.text, result.expression);
    }
    if (ts.isFunctionLike(n) || ts.isBlock(n)) vars = new Map(vars);
    if (ts.isParameter(n) && ts.isIdentifier(n.name) && n.type && ts.isTypeLiteralNode(n.type)
        && n.type.members.every(member => member.name?.getText(src) === 'signal'))
      vars.set("verbs:"+n.name.text, ["GET"]);
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name)) {
      const options = values(n.initializer);
      vars.set(n.name.text, options);
      vars.set("verbs:"+n.name.text, verbs(n.initializer));
      if (n.name.text==='expectedPath' && filename==='terminalTicket.ts')
        for (const value of options) calls.push(['WS',value]);
    }
    if (ts.isBinaryExpression(n) && n.operatorToken.kind===ts.SyntaxKind.EqualsToken && ts.isIdentifier(n.left))
      vars.set(n.left.text, values(n.right));
    if (ts.isCallExpression(n) || ts.isNewExpression(n)) {
      const kind = n.expression.getText(src);
      if (['apiClient','fetch','WebSocket','EventSource'].includes(kind) ||
          (kind==='get' && filename==='fabricObservation.ts')) {
        const [arg, options] = n.arguments || [];
        const paths = values(arg);
        const position = path.relative(root,file)+':'+(src.getLineAndCharacterOfPosition(n.getStart()).line+1);
        const methods = kind==="WebSocket" ? ["WS"] : kind==="get" ? ["GET"] : verbs(options);
        let found=false;
        for (let value of paths) {
          value=value.split('?')[0].replace(/([\w-])\{\}$/,'$1');
          if (!value.startsWith('/v1/')) continue;
          found=true;
          if (!methods.length) unresolved.push(position+' unknown method');
          for (const method of methods) calls.push([method,value]);
        }
        if (!found && kind==='apiClient' && !(filename==='fabricObservation.ts' && arg.getText(src)==='path'))
          unresolved.push(position+' unresolved API path');
      }
    }
    ts.forEachChild(n, child => walk(child,vars));
  }
  walk(src,new Map());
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
