import '../../src/index.css';
import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { RunDetail } from '../../src/features/runs/RunDetail';
import { LongRunGatePanel } from '../../src/features/admin/LongRunGatePanel';
import { LongRunTimeoutField } from '../../src/features/studio/LongRunTimeoutField';
import { setAuthToken } from '../../src/shared/api/client';
import { cancelKernelRun } from '../../src/shared/api/kernelMutations';

function Harness({ projectId, runId, maxTimeoutSeconds }: { projectId: string; runId: string; maxTimeoutSeconds: number }) {
  const [timeout, setTimeout] = useState('');
  return <>
    <RunDetail
      run={{ id: runId, projectId, state: 'running', attempt: 0, version: 1 }}
      onBack={() => undefined}
      onCancelRun={async (id) => { await cancelKernelRun(projectId, id); }}
    />
    <LongRunGatePanel />
    <LongRunTimeoutField
      id="browser-long-run-timeout"
      value={timeout}
      onChange={setTimeout}
      limits={{ maxTimeoutSeconds, renewable: true }}
    />
  </>;
}

document.documentElement.setAttribute('data-theme', 'dark');
const root = createRoot(document.getElementById('root')!);
(window as any).mountLongRunTest = (input: { token: string; projectId: string; runId: string; maxTimeoutSeconds: number }) => {
  setAuthToken(input.token);
  root.render(<Harness {...input} />);
};
