"""Configured-factory measurement with real PostgreSQL and synthetic trust."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from jwt_support import jwt_fixture

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.postgres


def test_configured_cli_counts_only_registered_routes(env, tmp_path):
    identity = jwt_fixture(tmp_path, env.tenant)
    config = tmp_path / 'api.json'
    config.write_text(json.dumps({'identity': {
        'tenant_id': env.tenant, 'issuer': identity.issuer,
        'audience': identity.audience, 'client_ids': ['synthetic-web'],
        'jwks_file': str(identity.path),
    }}))
    config.chmod(0o600)
    client = tmp_path / 'client'
    client.mkdir()
    (client / 'calls.ts').write_text('''
        apiClient(`/v1/projects/${project}/approvals`);
        apiClient(`/v1/projects/${project}/runs/${run}/shards`);
        apiClient('/v1/fixture-only');
    ''')
    # A dormant fixture in the same input tree must not enter the served set.
    (client / 'demo.py').write_text('@app.get("/v1/fixture-only")\ndef demo(): pass\n')
    result = subprocess.run(
        [sys.executable, 'tools/route_coverage.py', '--configured-surface', '--client', str(client), '--json'],
        cwd=ROOT, env={**os.environ, 'INV_API_CONFIG': str(config),
                      'INV_RUNTIME_DSN': env.runtime, 'INV_RECOVERY_EPOCH': env.epoch,
                      'PYTHONPATH': os.pathsep.join(str(ROOT / p) for p in ('src', 'services/control-plane/src'))},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 1, 'Configured measurement failed; diagnostics suppressed'
    output = json.loads(result.stdout)
    assert output['measurement'] == 'configured-factory'
    assert output['operationalAcceptanceAssessed'] is False
    assert 'GET /v1/fixture-only' in output['unserved']
    served = output['servedByTree']['configured-factory']
    assert '/v1/fixture-only' not in served
    assert '/v1/projects/{}/approvals' in served
    assert '/v1/projects/{}/runs/{}/shards' in served
    assert '/v1/workspaces/{}/terminals/{}' in served


def test_browser_path_alternatives(tmp_path):
    from tools.route_coverage import browser_operations

    (tmp_path / "routes.ts").write_text("""
        export function pathFor(op: string, id: string) {
          function unrelated() { return '/v1/not-a-route'; }
          if (op === 'first') return '/v1/first';
          switch (op) {
            case 'a': return `/v1/nodes/${encodeURIComponent(id)}/resume`;
            case 'b': { return '/v1/second'; }
            default: throw new Error('unsupported');
          }
        }
        export const route = (flag: boolean) => {
          if (flag) return '/v1/third';
          return '/v1/fourth';
        };
    """)
    (tmp_path / "client.ts").write_text("""
        import {pathFor as byAction, route} from './routes';
        apiClient(byAction(action, node), {method: 'POST'});
        apiClient(route(flag));
        const local = (flag: boolean) => flag ? '/v1/one' : '/v1/two';
        apiClient(local(flag), {method: 'DELETE'});
    """)
    calls, unresolved = browser_operations(tmp_path)
    assert not unresolved
    assert calls == {
        ("POST", "/v1/first"), ("POST", "/v1/second"), ("POST", "/v1/nodes/{}/resume"),
        ("GET", "/v1/third"), ("GET", "/v1/fourth"),
        ("DELETE", "/v1/one"), ("DELETE", "/v1/two"),
    }
    (tmp_path / "partial.ts").write_text("""
        function some(ok) { if (ok) return '/v1/known'; return dynamicUrl(); }
        apiClient(some(flag));
        apiClient(flag ? '/v1/literal' : unknownUrl);
        apiClient('/v1/method', {method: flag ? 'PUT' : unknownMethod});
    """)
    calls, unresolved = browser_operations(tmp_path)
    assert ("GET", "/v1/known") in calls and ("PUT", "/v1/method") in calls
    assert sorted(unresolved) == [
        'partial.ts:3 unresolved API path', 'partial.ts:4 unresolved API path',
        'partial.ts:5 unknown method',
    ]
