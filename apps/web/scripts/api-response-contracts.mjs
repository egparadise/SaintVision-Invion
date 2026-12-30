import { readFile, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { compileFromFile } from 'json-schema-to-typescript';

const scriptDir = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(scriptDir, '../../..');
const contracts = [
  {
    schema: 'discovery-candidates-response',
    output: 'discovery-candidates-response',
  },
  {
    schema: 'contribution-page-response',
    output: 'contribution-page-response',
  },
  {
    schema: 'data-location-page-response',
    output: 'data-location-page-response',
  },
  {
    schema: 'project-list-response',
    output: 'project-list-response',
  },
  {
    schema: 'project-workspaces-response',
    output: 'project-workspaces-response',
  },
  {
    schema: 'workspace-summary-response',
    output: 'workspace-summary-response',
  },
  {
    schema: 'execution-readiness-check-response',
    output: 'execution-readiness-check-response',
  },
  {
    schema: 'workspace-execution-readiness-response',
    output: 'workspace-execution-readiness-response',
  },
  { schema: 'pool-capacity-response', output: 'pool-capacity-response' },
  { schema: 'placement-preview-response', output: 'placement-preview-response' },
  { schema: 'pool-created-response', output: 'pool-created-response' },
  { schema: 'pool-member-response', output: 'pool-member-response' },
  { schema: 'pool-member-removal-response', output: 'pool-member-removal-response' },
  { schema: 'distributed-plan-response', output: 'distributed-plan-response' },
  { schema: 'node-page-response', output: 'node-page-response' },
  { schema: 'node-detail-response', output: 'node-detail-response' },
  { schema: 'conformance-status-response', output: 'conformance-status-response' },
  { schema: 'conformance-status-recorded-response', output: 'conformance-status-recorded-response' },
  { schema: 'adapter-conformance-not-observed-response', output: 'adapter-conformance-not-observed-response' },
  { schema: 'adapter-conformance-recorded-response', output: 'adapter-conformance-recorded-response' },
  { schema: 'run-record-response', output: 'run-record-response' },
  { schema: 'run-record-artifact-page-response', output: 'run-record-artifact-page-response' },
  { schema: 'artifact-pin-verification-response', output: 'artifact-pin-verification-response' },
  { schema: 'context-bundle-response', output: 'context-bundle-response' },
  { schema: 'model-deployment-approval-response', output: 'model-deployment-approval-response' },
  { schema: 'model-version-register-request', output: 'model-version-register-request' },
  { schema: 'model-version-response', output: 'model-version-response' },
  { schema: 'retention-pin-request', output: 'retention-pin-request' },
  { schema: 'retention-pin-response', output: 'retention-pin-response' },
  { schema: 'model-release-request', output: 'model-release-request' },
  { schema: 'model-release-response', output: 'model-release-response' },
  { schema: 'model-lineage-trace-response', output: 'model-lineage-trace-response' },
  { schema: 'model-verify-request', output: 'model-verify-request' },
  { schema: 'model-verify-response', output: 'model-verify-response' },
  { schema: 'eval-run-start-request', output: 'eval-run-start-request' },
  { schema: 'eval-run-response', output: 'eval-run-response' },
  { schema: 'release-manifest-response', output: 'release-manifest-response' },
  { schema: 'release-manifest-detail-response', output: 'release-manifest-detail-response' },
  { schema: 'release-manifest-page-response', output: 'release-manifest-page-response' },
  { schema: 'release-acceptance-response', output: 'release-acceptance-response' },
  { schema: 'release-component-response', output: 'release-component-response' },
  { schema: 'fresh-authentication-step-up-request', output: 'fresh-authentication-step-up-request' },
];
const mode = process.argv[2];

if (!['--check', '--write'].includes(mode) || process.argv.length !== 3) {
  process.stderr.write('Usage: node scripts/api-response-contracts.mjs (--check|--write)\n');
  process.exit(2);
}

const drift = [];
for (const contract of contracts) {
  const schemaPath = resolve(repoRoot, `contracts/${contract.schema}.schema.json`);
  const outputPath = resolve(repoRoot, `apps/web/src/contracts/${contract.output}.ts`);
  const generated = await compileFromFile(schemaPath, {
    bannerComment: `/* Generated from contracts/${contract.schema}.schema.json. Do not edit by hand. */`,
    style: { singleQuote: true, semi: true },
  });

  if (mode === '--write') {
    await writeFile(outputPath, generated, 'utf8');
    process.stdout.write(`WROTE: ${outputPath}\n`);
    continue;
  }

  let current;
  try {
    current = await readFile(outputPath, 'utf8');
  } catch {
    current = undefined;
  }
  if (current !== generated) drift.push(contract.output);
}

if (mode === '--write') process.exit(0);
if (drift.length) {
  process.stderr.write(`FAIL: stale generated API response type(s): ${drift.join(', ')}. Run npm run contracts:generate.\n`);
  process.exit(1);
}
process.stdout.write(`PASS: ${contracts.length} API response TypeScript types match their JSON Schemas.\n`);
