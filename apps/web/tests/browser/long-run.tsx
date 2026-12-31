import '../../src/index.css';
import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { RunDetail } from '../../src/features/runs/RunDetail';
import { EvidenceViewer } from '../../src/features/evidence/EvidenceViewer';
import { LongRunGatePanel } from '../../src/features/admin/LongRunGatePanel';
import { LongRunTimeoutField } from '../../src/features/studio/LongRunTimeoutField';
import { setAuthToken } from '../../src/shared/api/client';
import { cancelKernelRun } from '../../src/shared/api/kernelMutations';

interface Input { projectId: string; runId: string; maxTimeoutSeconds: number; renewable?: boolean; evidence?: boolean }

function Harness({ projectId, runId, maxTimeoutSeconds, renewable = true, evidence = false }: Input) {
  const [timeout, setTimeout] = useState('');
  if (evidence) return <EvidenceViewer runId={runId} projectId={projectId} onBack={() => undefined} />;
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
      limits={{ maxTimeoutSeconds, renewable }}
    />
  </>;
}

document.documentElement.setAttribute('data-theme', 'dark');
const root = createRoot(document.getElementById('root')!);
(window as any).mountLongRunTest = (input: Input & { token: string }) => {
  setAuthToken(input.token);
  root.render(<Harness {...input} />);
};
