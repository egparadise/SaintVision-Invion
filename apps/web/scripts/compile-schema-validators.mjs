import { readFile, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import Ajv2020 from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';
import standaloneCode from 'ajv/dist/standalone/index.js';

const scriptDir = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(scriptDir, '../../..');
const schemaPath = resolve(repoRoot, 'contracts/v1alpha1/core.schema.json');
const jsOutputPath = resolve(repoRoot, 'apps/web/src/contracts/core-schema-validators.generated.js');
const dtsOutputPath = resolve(repoRoot, 'apps/web/src/contracts/core-schema-validators.generated.d.ts');

const mode = process.argv[2];
if (!['--check', '--write'].includes(mode) || process.argv.length !== 3) {
  process.stderr.write('Usage: node scripts/compile-schema-validators.mjs (--check|--write)\n');
  process.exit(2);
}

const coreSchema = JSON.parse(await readFile(schemaPath, 'utf8'));
const ajv = new Ajv2020({
  strict: false,
  code: { source: true, esm: true },
});
addFormats(ajv);
ajv.addSchema(coreSchema);

const targets = {
  validateProjectNodeCertificateObservationResponse: 'urn:saintvision:validator:ProjectNodeCertificateObservationResponse',
  validateTerminalBrowserOutput: 'urn:saintvision:validator:TerminalBrowserOutput',
};

ajv.addSchema({
  $id: targets.validateProjectNodeCertificateObservationResponse,
  $ref: `${coreSchema.$id}#/$defs/ProjectNodeCertificateObservationResponse`,
});
ajv.addSchema({
  $id: targets.validateTerminalBrowserOutput,
  $ref: `${coreSchema.$id}#/$defs/TerminalBrowserOutput`,
});

let rawCode = standaloneCode(ajv, targets).replace(/\r\n/g, '\n');

const esmImports = [];
if (rawCode.includes('require("ajv-formats/dist/formats").fullFormats')) {
  esmImports.push("import * as __ajvFormatsNs from 'ajv-formats/dist/formats.js';");
  esmImports.push(
    'const __ajvFullFormats = __ajvFormatsNs.fullFormats ?? __ajvFormatsNs.default?.fullFormats;',
  );
  rawCode = rawCode.replaceAll('require("ajv-formats/dist/formats").fullFormats', '__ajvFullFormats');
}
if (rawCode.includes('require("ajv/dist/runtime/ucs2length").default')) {
  esmImports.push("import * as __ajvUcs2LengthNs from 'ajv/dist/runtime/ucs2length.js';");
  esmImports.push(
    "const __ajvUcs2Length = typeof __ajvUcs2LengthNs.default === 'function' ? __ajvUcs2LengthNs.default : __ajvUcs2LengthNs.default?.default;",
  );
  rawCode = rawCode.replaceAll('require("ajv/dist/runtime/ucs2length").default', '__ajvUcs2Length');
}

if (/\brequire\s*\(/.test(rawCode)) {
  process.stderr.write('FAIL: unhandled CommonJS require() remained in generated standalone validators.\n');
  process.exit(1);
}
if (/\beval\s*\(|new\s+Function\s*\(/.test(rawCode)) {
  process.stderr.write('FAIL: generated standalone schema validators must not use eval() or new Function().\n');
  process.exit(1);
}

// Remove top-level "use strict"; directive (ES modules are always strict and imports must come first).
rawCode = rawCode.replace(/^"use strict";\s*/, '');

const jsGenerated = [
  '/* eslint-disable */',
  '/* Generated from contracts/v1alpha1/core.schema.json via ajv/dist/standalone. Do not edit by hand. */',
  ...esmImports,
  rawCode.trimEnd(),
  '',
].join('\n');

const dtsGenerated = [
  '/* Generated from contracts/v1alpha1/core.schema.json via ajv/dist/standalone. Do not edit by hand. */',
  "import type { ProjectNodeCertificateObservationResponse } from './node-certificate-observation';",
  "import type { TerminalBrowserOutput } from '../../../../packages/contracts-ts/src';",
  '',
  'export interface StandaloneSchemaValidator<T> {',
  '  (data: unknown): data is T;',
  '  errors?: Array<{ instancePath?: string; schemaPath?: string; keyword?: string; message?: string }> | null;',
  '}',
  '',
  'export declare const validateProjectNodeCertificateObservationResponse: StandaloneSchemaValidator<ProjectNodeCertificateObservationResponse>;',
  'export declare const validateTerminalBrowserOutput: StandaloneSchemaValidator<TerminalBrowserOutput>;',
  '',
].join('\n');

if (mode === '--write') {
  await writeFile(jsOutputPath, jsGenerated, 'utf8');
  await writeFile(dtsOutputPath, dtsGenerated, 'utf8');
  process.stdout.write(`WROTE: ${jsOutputPath}\nWROTE: ${dtsOutputPath}\n`);
  process.exit(0);
}

const drift = [];
for (const [label, path, expected] of [
  ['core-schema-validators.generated.js', jsOutputPath, jsGenerated],
  ['core-schema-validators.generated.d.ts', dtsOutputPath, dtsGenerated],
]) {
  let current;
  try {
    current = (await readFile(path, 'utf8')).replace(/\r\n/g, '\n');
  } catch {
    current = undefined;
  }
  if (current !== expected) drift.push(label);
}

if (drift.length) {
  process.stderr.write(
    `FAIL: stale generated schema validator(s): ${drift.join(', ')}. Run npm run contracts:generate.\n`,
  );
  process.exit(1);
}

process.stdout.write(
  `PASS: ${Object.keys(targets).length} standalone schema validators match contracts/v1alpha1/core.schema.json with zero runtime eval.\n`,
);
