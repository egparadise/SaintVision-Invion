import { useRunCommand } from './useRunCommand';
import { WebTerminal } from './WebTerminal';

export function RunTerminal({ projectId, workspaceId, runId }: {
  projectId: string; workspaceId: string; runId: string | null;
}) {
  const { commandId, message, ended, cancelled } = useRunCommand(projectId, runId);
  return <>
    {message && <p role="status" data-testid="terminal-run-command-status">{message}</p>}
    <WebTerminal workspaceId={workspaceId} commandId={commandId} runEnded={ended} runCancelled={cancelled} />
  </>;
}
