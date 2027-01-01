import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import type { NodeItem } from '@/contracts/types';
import { Button } from '@/shared/ui/Button';
import { apiClient } from '@/shared/api/client';
import { fetchProjectWorkspaces, type ProjectWorkspace } from '@/shared/api/projectObservation';
import { sessionOwner } from '@/shared/api/sessionOwner';
import {
  forgetStartIds, modelRunRecords, recallStartIds, rememberModelRun, rememberStartIds, type ModelRunRecord,
} from '@/shared/api/startRequestIds';
import {
  createModelRunOperation, ModelRunInputError, fetchModelRunBlock, fetchRetryEligibility, isRunId, modelRunBlock, modelRunRefusal,
  prepareModelRun, retryBlockText, type ModelRunForm, type ModelRunRefusal,
} from '@/shared/api/modelRuns';
import { StartBlockReasons } from '@/features/studio/StartBlockReasons';
import type { WorkspaceStartReadiness } from '../../../../../packages/contracts-ts/src';
import { useApprovalModeUnread, useSingleOperatorMode } from '@/shared/api/approvalMode';
import { SINGLE_OPERATOR_LABEL } from '@/shared/api/singleOperator';
import { ModelRunProgress } from './ModelRunProgress';
import { ModelRunRefusalNotice } from './ModelRunRefusalNotice';

const MIB = 1024 ** 2;
/** Works on the json-linear-v1 sample only: two weights in one JSON file, answered for the input 3. */
const SAMPLE_ARGS = ['-B', '-c',
  "import json,pathlib; w=json.loads(pathlib.Path('model/0000.bin').read_text()); result=w[0]*3+w[1]; "
  + "pathlib.Path('outputs').mkdir(); pathlib.Path('outputs/prediction.json').write_text(json.dumps({'prediction':result})); print(result)"];
/** What refuses a model run on every node; the other reasons concern one node or first runs of a workspace. */
const STOPS_EVERY_RUN = ['execution_stopped', 'result_storage_unavailable'];

// What was asked for in this page, so that a repeat of a failed run starts from the same values.
const asked = new Map<string, ModelRunForm>();

export function currentAccount(): { tenantId: string; accountId: string } | null {
  const owner = sessionOwner();
  if (!owner) return null;
  const [tenantId, accountId] = JSON.parse(owner) as [string, string];
  return { tenantId, accountId };
}

const EMPTY: ModelRunForm = {
  modelId: '', modelVersion: '', registryVersionId: '', workspaceId: '', nodeId: '', program: '', args: [],
  cpuMillis: 500, memoryBytes: 128 * MIB, timeoutSeconds: 15,
};

export interface ModelRunPanelProps {
  projectId: string;
  nodes?: NodeItem[];
  /** The failed run to repeat. Absent: the user prepares a first run or names the failed one. */
  parentRunId?: string;
  modelId?: string;
  modelVersion?: string;
  onNavigateApproval?: (runId: string) => void;
  onNavigateRun?: (runId: string) => void;
  onChanged?: () => void;
}

export const ModelRunPanel: React.FC<ModelRunPanelProps> = ({
  projectId, nodes = [], parentRunId, modelId = '', modelVersion = '', onNavigateApproval, onNavigateRun, onChanged,
}) => {
  const singleMode = useSingleOperatorMode();
  const modeUnread = useApprovalModeUnread();
  const account = currentAccount();
  const scope = account && { ...account, projectId };
  const name = useId();
  const [named, setNamed] = useState('');
  const [mode, setMode] = useState<'first' | 'retry'>('first');
  const isRetry = parentRunId !== undefined || mode === 'retry';
  const parent = parentRunId ?? (mode === 'retry' && isRunId(named.trim()) ? named.trim() : undefined);

  const [form, setForm] = useState<ModelRunForm>({ ...EMPTY, modelId, modelVersion });
  const [argsText, setArgsText] = useState('');
  const change = (values: Partial<ModelRunForm>) => setForm((now) => ({ ...now, ...values }));
  const [block, setBlock] = useState<{ checking: boolean; reason: string | null; code?: string | null }>({ checking: true, reason: null });
  const [workspaces, setWorkspaces] = useState<ProjectWorkspace[]>([]);
  const [readiness, setReadiness] = useState<WorkspaceStartReadiness | null>(null);
  const [setupError, setSetupError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<ModelRunRefusal | null>(null);
  const [busy, setBusy] = useState(false);
  const [shown, setShown] = useState<string | null>(null);
  const [opened, setOpened] = useState('');
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const records = scope ? modelRunRecords(scope) : [];
  const childRecord = parentRunId ? records.filter((item) => item.parentRunId === parentRunId).pop() : undefined;
  const visibleRun = shown ?? childRecord?.runId ?? (parentRunId ? null : records[records.length - 1]?.runId ?? null);

  useEffect(() => { change({ modelId, modelVersion }); }, [modelId, modelVersion]);

  // Whether the server can do it at all, and whether this run may be repeated. Reading reserves nothing.
  const retryNode = parent ? form.nodeId : '';
  const checks = useRef(0);
  const check = useCallback(async () => {
    const request = ++checks.current;
    setBlock({ checking: true, reason: null });
    let answer: { checking: boolean; reason: string | null; code?: string | null };
    try {
      if (parent) {
        const { eligible, reason } = await fetchRetryEligibility(projectId, parent, retryNode || undefined);
        answer = { checking: false, reason: eligible ? null : retryBlockText(reason), code: eligible ? null : reason };
      } else {
        answer = { checking: false, reason: await fetchModelRunBlock(projectId) };
      }
    } catch (error) {
      answer = { checking: false, reason: modelRunBlock(error) ?? checkFailure(error) };
    }
    if (request === checks.current) setBlock(answer);
  }, [projectId, parent, retryNode]);
  useEffect(() => { void check(); return () => { checks.current += 1; }; }, [check]);

  // The IDs of a preparation sent from here. If its answer was lost, the repeat the server speaks of may be that one.
  const pendingFor = (workspaceId: string) => scope && {
    ...scope, workspaceId: `model-run:${parent ? '' : workspaceId}:${parent ?? ''}`,
  };
  const hasRepeat = !!parent && block.code === 'MODEL-0003';
  const recheck = hasRepeat && !!scope && recallStartIds(pendingFor('')!) !== null;
  const usable = !block.checking && (block.reason === null || recheck);
  useEffect(() => {
    if (!usable) return;
    let current = true;
    fetchProjectWorkspaces(projectId).then((items) => {
      if (!current) return;
      setWorkspaces(items);
      const ready = items.find((item) => item.status === 'ready') ?? items[0];
      setForm((now) => (now.workspaceId || !ready ? now : { ...now, workspaceId: ready.workspaceId }));
      if (!ready) setSetupError('이 프로젝트에 작업 공간이 없습니다. 작업 공간을 먼저 만드세요.');
    }).catch((error) => { if (current) setSetupError(`작업 공간 목록을 읽지 못했습니다. ${messageOf(error)}`); });
    return () => { current = false; };
  }, [projectId, usable]);

  useEffect(() => {
    if (!usable || !form.workspaceId) return;
    let current = true;
    setReadiness(null);
    apiClient<WorkspaceStartReadiness>(`/v1/projects/${encodeURIComponent(projectId)}/start-readiness?workspaceId=${
      encodeURIComponent(form.workspaceId)}`).then((value) => {
      if (!current) return;
      setReadiness(value);
      setSetupError(null);
      const { profile } = value;
      setForm((now) => ({
        ...now,
        program: profile.commands.includes(now.program) ? now.program
          : profile.commands.find((command) => /python[\d.]*$/.test(command)) ?? profile.commands[0] ?? '',
        cpuMillis: Math.min(now.cpuMillis, profile.maxCpuMillis),
        memoryBytes: Math.min(now.memoryBytes, profile.maxMemoryBytes),
        timeoutSeconds: Math.min(now.timeoutSeconds, profile.maxTimeoutSeconds),
      }));
    }).catch((error) => { if (current) setSetupError(`서버의 실행 한도를 읽지 못했습니다. ${messageOf(error)}`); });
    return () => { current = false; };
  }, [projectId, usable, form.workspaceId]);

  // A repeat starts from what was asked for the failed run, when this page still knows it.
  const remembered = parent && account ? asked.get(`${account.tenantId}:${account.accountId}:${parent}`) : undefined;
  useEffect(() => {
    if (!remembered) return;
    setForm(remembered);
    setArgsText(remembered.args.join('\n'));
  }, [remembered]);

  const stopped = readiness?.blockedBy.filter((code) => STOPS_EVERY_RUN.includes(code)) ?? [];
  const cannotPrepare = !scope ? '로그인한 계정을 확인하지 못했습니다. 다시 로그인하세요.'
    : block.checking ? '이 서버에서 할 수 있는지 확인하고 있습니다.'
      : (recheck ? null : block.reason) ?? (isRetry && !parent ? '실패한 실행의 ID를 적어 주세요.'
        : setupError ?? (!readiness ? '서버의 실행 한도를 읽고 있습니다.' : null));

  const prepare = async () => {
    if (!scope || !readiness || busy) return;
    setBusy(true);
    setRefusal(null);
    const input = { ...form, args: argsText.split('\n').map((line) => line.replace(/\r$/, '')).filter((line) => line !== '') };
    const pending = pendingFor(input.workspaceId)!;
    const earlier = recallStartIds(pending);
    const askedName = `${scope.tenantId}:${scope.accountId}:${parent}`;
    const askedBefore = asked.get(askedName);
    try {
      const operation = await createModelRunOperation(
        { projectId, tenantId: scope.tenantId, parentRunId: parent }, input, readiness.profile, earlier);
      const { ids } = operation;
      if (recheck && ids.prepareKey !== earlier?.prepareKey) {
        throw new ModelRunInputError('앞서 보낸 재시도 준비와 값이 다릅니다. 그때와 똑같이 적어야 결과를 확인할 수 있습니다.');
      }
      if (parent) asked.set(askedName, input);
      rememberStartIds(pending, { ...ids, createKey: ids.prepareKey, startId: ids.workloadId });
      const prepared = await prepareModelRun(operation);
      const deadlines = prepared.leases.map((lease) => lease.expiresAt).sort(
        (left, right) => Date.parse(left) - Date.parse(right));
      rememberModelRun(scope, {
        runId: prepared.run.runId, parentRunId: parent ?? null, generation: prepared.generation,
        nodeId: prepared.nodeId, nodeChosen: !!input.nodeId, reservedUntil: deadlines[0],
      });
      // Only now is the run known here without the request: until then the same request must stay repeatable.
      forgetStartIds(pending);
      asked.set(`${scope.tenantId}:${scope.accountId}:${prepared.run.runId}`, input);
      onChanged?.();
      if (mounted.current) setShown(prepared.run.runId);
    } catch (error) {
      if (parent && (error as { problem?: { code?: string } } | null)?.problem?.code === 'MODEL-0003') {
        // A repeat exists already. It may be the earlier request whose answer was lost, so keep that one's IDs.
        if (earlier) {
          rememberStartIds(pending, earlier);
          if (askedBefore) asked.set(askedName, askedBefore);
        }
        if (mounted.current) void check();
      }
      if (mounted.current) setRefusal(modelRunRefusal(error, 'prepare', !!parent));
    } finally {
      if (mounted.current) setBusy(false);
    }
  };

  const repeat = (runId: string) => {
    setMode('retry');
    setNamed(runId);
    setShown(null);
    setRefusal(null);
  };

  // Most failed runs are not model runs; this section has nothing to say about them.
  if (parentRunId && block.code === 'MODEL-0004') return null;
  const record: ModelRunRecord | undefined = records.find((item) => item.runId === visibleRun);
  const nodeName = (id: string) => nodes.find((node) => node.id === id)?.hostname ?? id;

  return (
    <section className="model-run" aria-label={parentRunId ? '모델 실행 재시도' : '모델 실행'} data-testid="model-run-panel">
      <h4>{parentRunId ? '모델 실행 재시도' : '모델 실행과 재시도'}</h4>
      <p>
        준비를 누르면 자리를 5분 동안 잡아 두기만 합니다. {singleMode ? '운영자 한 사람이 승인하고' : modeUnread ? '승인을 받고' : '요청한 사람이 아닌 두 사람이 승인하고'}, 요청한 사람이 시작을 눌러야 실행됩니다.
        실패해도 저절로 다시 실행되지 않습니다. 재시도할 때마다 다시 준비하고 {singleMode ? '운영자의 승인을' : modeUnread ? '승인을' : '두 사람의 승인을'} 새로 받습니다.{singleMode && ` ${SINGLE_OPERATOR_LABEL}`}
      </p>

      {visibleRun && (
        <ModelRunProgress
          key={visibleRun} projectId={projectId} runId={visibleRun} record={record} accountId={account?.accountId ?? null}
          nodeName={nodeName} onNavigateApproval={onNavigateApproval} onNavigateRun={onNavigateRun} onChanged={onChanged}
          onRepeat={parentRunId ? undefined : repeat}
        />
      )}

      {!(parentRunId && childRecord) && (
        <form onSubmit={(event) => { event.preventDefault(); void prepare(); }}>
          {!parentRunId && (
            <fieldset>
              <legend>무엇을 준비할까요?</legend>
              <label><input type="radio" name={name} checked={mode === 'first'} data-testid="model-run-mode-first"
                onChange={() => { setMode('first'); setRefusal(null); }} /> 저장된 모델의 새 실행</label>
              <label><input type="radio" name={name} checked={mode === 'retry'} data-testid="model-run-mode-retry"
                onChange={() => { setMode('retry'); setRefusal(null); }} /> 실패한 모델 실행의 재시도</label>
            </fieldset>
          )}

          <div className="model-run-fields">
            {!isRetry && <>
              <label>모델 ID<input data-testid="model-run-model-id" value={form.modelId} maxLength={200}
                onChange={(event) => change({ modelId: event.target.value })} /></label>
              <label>모델 버전<input data-testid="model-run-model-version" value={form.modelVersion} maxLength={200}
                onChange={(event) => change({ modelVersion: event.target.value })} /></label>
            </>}
            {isRetry && !parentRunId && (
              <label>실패한 실행 ID<input data-testid="model-run-parent" value={named} maxLength={30} placeholder="run_…"
                onChange={(event) => setNamed(event.target.value)} /></label>
            )}
            {usable && readiness && <>
              <label>작업 공간<select data-testid="model-run-workspace" value={form.workspaceId}
                onChange={(event) => change({ workspaceId: event.target.value })}>
                {workspaces.map((item) => <option key={item.workspaceId} value={item.workspaceId}>{item.name}</option>)}
              </select></label>
              <label>실행할 노드<select data-testid="model-run-node" value={form.nodeId}
                onChange={(event) => change({ nodeId: event.target.value })}>
                <option value="">직접 정하지 않음 (서버가 배치)</option>
                {nodes.map((node) => <option key={node.id} value={node.id}>{node.hostname}</option>)}
              </select></label>
              <label>프로그램<select data-testid="model-run-program" value={form.program}
                onChange={(event) => change({ program: event.target.value })}>
                {readiness.profile.commands.map((command) => <option key={command}>{command}</option>)}
              </select></label>
              <label>CPU (mCPU, 최대 {readiness.profile.maxCpuMillis})<input type="number" min={1} data-testid="model-run-cpu"
                max={readiness.profile.maxCpuMillis} value={form.cpuMillis || ''}
                onChange={(event) => change({ cpuMillis: Number(event.target.value) })} /></label>
              <label>메모리 (MiB, 최대 {Math.floor(readiness.profile.maxMemoryBytes / MIB)})<input type="number" min={1}
                data-testid="model-run-memory" max={Math.floor(readiness.profile.maxMemoryBytes / MIB)}
                value={form.memoryBytes / MIB || ''} onChange={(event) => change({ memoryBytes: Number(event.target.value) * MIB })} /></label>
              <label>실행 시간 (초, 최대 {readiness.profile.maxTimeoutSeconds})<input type="number" min={1}
                data-testid="model-run-timeout" max={readiness.profile.maxTimeoutSeconds} value={form.timeoutSeconds || ''}
                onChange={(event) => change({ timeoutSeconds: Number(event.target.value) })} /></label>
              <label>등록 버전 ID (등록된 모델만 실행하는 서버에서 필요)<input data-testid="model-run-registry-version"
                value={form.registryVersionId} maxLength={200}
                onChange={(event) => change({ registryVersionId: event.target.value })} /></label>
            </>}
          </div>

          {usable && readiness && <>
            <label className="model-run-args">명령 인수 (한 줄에 하나씩)
              <textarea data-testid="model-run-args" rows={4} spellCheck={false} value={argsText}
                onChange={(event) => setArgsText(event.target.value)} /></label>
            <p>모델 파일은 작업 폴더의 <code>model/0000.bin</code>부터 차례로 놓입니다. 결과는 <code>outputs</code> 폴더에 쓰세요. GPU는 쓰지 않습니다.</p>
            {isRetry && !remembered && (
              <p>서버는 앞 실행의 명령을 돌려주지 않습니다. 앞 실행과 같은 명령으로 재시도하려면 같은 값을 다시 적으세요.</p>
            )}
            {/python[\d.]*$/.test(form.program) && (
              <p>
                <Button type="button" size="sm" data-testid="model-run-sample" onClick={() => setArgsText(SAMPLE_ARGS.join('\n'))}>
                  예제 명령 넣기
                </Button>{' '}
                json-linear-v1 형식의 작은 예제 모델용입니다. 입력 3의 결과만 계산하며 AI 모델의 성능 평가가 아닙니다.
              </p>
            )}
            {stopped.length > 0 && !recheck && (
              <div role="status" data-testid="model-run-blocked">지금은 준비할 수 없습니다.<StartBlockReasons codes={stopped} /></div>
            )}
          </>}

          {recheck && (
            <p role="status" data-testid="model-run-recheck-note">
              이 실행에는 이미 재시도가 하나 있습니다. 이 화면에서 보낸 준비의 응답을 받지 못했다면 그때와 똑같은 값을 적고
              ‘보낸 재시도 준비 확인’을 누르세요. 값이 같을 때만 앞 요청의 결과를 확인하며, 새 재시도는 만들지 않습니다.
            </p>
          )}
          {isRetry && usable && !recheck && (
            <p>실행 하나에는 재시도를 하나만 붙일 수 있습니다. 준비한 뒤 취소하거나 시간이 지나도 한 번으로 셉니다. 처음 실행을 포함해 세 번까지입니다.</p>
          )}
          {cannotPrepare && (
            <p role="status" data-testid="model-run-unavailable">
              {cannotPrepare}{' '}
              {!block.checking && block.reason && (
                <Button type="button" size="sm" data-testid="model-run-recheck" onClick={() => void check()}>다시 확인</Button>
              )}
            </p>
          )}
          <Button type="submit" variant="primary" data-testid="model-run-prepare"
            disabled={busy || cannotPrepare !== null || (stopped.length > 0 && !recheck)}>
            {busy ? '준비 요청 중…' : recheck ? '보낸 재시도 준비 확인' : isRetry ? '재시도 실행 준비' : '실행 준비'}
          </Button>
          {refusal && <ModelRunRefusalNotice refusal={refusal} />}
        </form>
      )}

      {hasRepeat && !visibleRun && (
        <p data-testid="model-run-find-repeat">
          이미 있는 재시도로 이어 가려면 ‘Runs 실행’ 목록에서 그 실행의 번호를 찾아 아래에 적고 여세요. 서버는 어느 실행이 재시도인지 목록에 알려 주지 않습니다.
          그 재시도가 취소됐거나 시간이 지났으면 AI Model Studio의 ‘저장된 모델의 새 실행’으로 준비하세요.
        </p>
      )}
      {(!parentRunId || (hasRepeat && !childRecord)) && (
        <form className="model-run-open" onSubmit={(event) => { event.preventDefault(); if (isRunId(opened.trim())) setShown(opened.trim()); }}>
          <label>이미 준비한 실행 이어서 보기<input data-testid="model-run-open-id" value={opened} maxLength={30} placeholder="run_…"
            onChange={(event) => setOpened(event.target.value)} /></label>
          <Button type="submit" size="sm" data-testid="model-run-open" disabled={!isRunId(opened.trim())}>열기</Button>
        </form>
      )}
    </section>
  );
};

/** On the detail of one run: its own start when it was prepared here, and its repeat when it failed. */
export const ModelRunSection: React.FC<Omit<ModelRunPanelProps, 'parentRunId' | 'modelId' | 'modelVersion'> & {
  runId: string; state: string;
}> = ({ runId, state, ...panel }) => {
  const account = currentAccount();
  const record = account ? modelRunRecords({ ...account, projectId: panel.projectId }).find((item) => item.runId === runId) : undefined;
  if (state === 'failed') return <ModelRunPanel key={runId} {...panel} parentRunId={runId} />;
  if (!record || ['succeeded', 'cancelled'].includes(state)) return null;
  return (
    <section className="model-run" aria-label="모델 실행">
      <h4>모델 실행</h4>
      <ModelRunProgress
        key={runId} projectId={panel.projectId} runId={runId} record={record} accountId={account!.accountId}
        nodeName={(id) => panel.nodes?.find((node) => node.id === id)?.hostname ?? id}
        onNavigateApproval={panel.onNavigateApproval} onChanged={panel.onChanged}
      />
    </section>
  );
};

const messageOf = (error: unknown): string => {
  const { problem, message } = (error ?? {}) as { problem?: { status: number; code?: string; detail?: string }; message?: string };
  return problem ? `[${problem.status}${problem.code ? ` ${problem.code}` : ''}] ${problem.detail ?? ''}` : message ?? '';
};

function checkFailure(error: unknown): string {
  const status = (error as { problem?: { status: number } } | null)?.problem?.status;
  if (status === 401 || status === 403) return `이 계정에는 이 프로젝트에서 실행을 요청할 권한이 없습니다. ${messageOf(error)}`;
  if (status === 404) return `이 프로젝트에서 그 실행을 찾지 못했습니다. ${messageOf(error)}`;
  return `이 서버에서 할 수 있는지 확인하지 못했습니다. ${messageOf(error)}`;
}
