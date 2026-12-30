import React, { useRef, useState } from 'react';
import { ApiError } from '@/shared/api/client';
import { generateIdempotencyKey } from '@/shared/api/modelRegistryObservation';
import {
  createProjectModel, fetchProjectModels, MODEL_NAME_PATTERN, type ProjectModel,
} from '@/shared/api/projectModels';
import { Button } from '@/shared/ui/Button';

interface Props {
  projectId: string;
  modelId: string;
  canApprove: boolean;
  onSelect: (modelId: string) => void;
}

function problemText(error: unknown): string {
  if (!(error instanceof ApiError)) return error instanceof Error ? error.message : '알 수 없는 오류입니다.';
  const { status, code } = error.problem;
  if (status === 409) return `[${code}] 이미 쓰는 이름입니다. 다른 프로젝트의 모델과도 이름이 겹칠 수 없으니 다른 이름을 쓰세요.`;
  if (status === 403) return `[${code}] 이 프로젝트의 승인 권한이 있는 사람만 모델을 만들 수 있습니다.`;
  return `[${code}] ${error.problem.detail}`;
}

/** The first step of the model path: every later step needs the parent model that this creates. */
export function ModelCreatePanel({ projectId, modelId, canApprove, onSelect }: Props) {
  const [name, setName] = useState('');
  const [task, setTask] = useState('');
  const [description, setDescription] = useState('');
  const [models, setModels] = useState<ProjectModel[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  // The same input keeps its key, so pressing again after a lost answer cannot create a second model.
  const pending = useRef<{ body: string; key: string } | null>(null);

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError('');
    setNotice('');
    try { await work(); } catch (reason) { setError(problemText(reason)); } finally { setBusy(false); }
  };

  const create = (event: React.FormEvent) => {
    event.preventDefault();
    const input = {
      name: name.trim(),
      ...(task.trim() && { task: task.trim() }),
      ...(description.trim() && { description: description.trim() }),
    };
    if (!MODEL_NAME_PATTERN.test(input.name)) {
      setError('모델 이름은 128자까지이고 공백, @, /는 쓸 수 없습니다.');
      return;
    }
    const body = JSON.stringify(input);
    if (pending.current?.body !== body) pending.current = { body, key: generateIdempotencyKey('mdl') };
    const { key } = pending.current;
    void run(async () => {
      const created = await createProjectModel(projectId, input, key);
      pending.current = null;
      setModels((known) => known && [...known.filter((item) => item.modelId !== created.modelId), created]);
      onSelect(created.modelId);
      setNotice(`모델 ${created.name}을(를) 만들고 선택했습니다. 이어서 아래에서 버전을 등록하세요.`);
    });
  };

  return (
    <section aria-label="모델 만들기와 고르기" data-testid="model-create-panel">
      <h4>1. 모델 만들기</h4>
      <p>버전은 모델 아래에 등록합니다. 새 프로젝트라면 모델을 먼저 만드세요. 모델 이름은 나중에 바꿀 수 없습니다.</p>
      <form noValidate onSubmit={create}>
        <label>모델 이름 <input data-testid="model-create-name" value={name} maxLength={128} disabled={busy}
          onChange={(event) => setName(event.target.value)} /></label>{' '}
        <label>하는 일 (선택) <input data-testid="model-create-task" value={task} maxLength={64} disabled={busy}
          onChange={(event) => setTask(event.target.value)} /></label>{' '}
        <label>설명 (선택) <input data-testid="model-create-description" value={description} maxLength={4096}
          disabled={busy} onChange={(event) => setDescription(event.target.value)} /></label>{' '}
        <Button type="submit" size="sm" data-testid="model-create-submit"
          disabled={busy || !canApprove || !projectId || !name.trim()}>모델 만들기</Button>{' '}
        <Button size="sm" variant="secondary" type="button" data-testid="model-list-load" disabled={busy || !projectId}
          onClick={() => void run(async () => setModels(await fetchProjectModels(projectId)))}>
          이 프로젝트의 모델 보기
        </Button>
      </form>
      {!canApprove && <p>모델을 만들려면 이 프로젝트의 승인 권한이 필요합니다.</p>}
      {error && <p role="alert" data-testid="model-create-error">{error}</p>}
      {notice && <p role="status" data-testid="model-create-notice">{notice}</p>}
      {models && (models.length === 0 ? <p data-testid="model-list-empty">이 프로젝트에는 아직 모델이 없습니다.</p> : (
        <label>모델 고르기 <select data-testid="model-list" disabled={busy}
          value={models.some((item) => item.modelId === modelId) ? modelId : ''}
          onChange={(event) => { if (event.target.value) onSelect(event.target.value); }}>
          <option value="">고르세요</option>
          {models.map((item) => <option key={item.modelId} value={item.modelId}>{item.name} ({item.modelId})</option>)}
        </select></label>
      ))}
      <h4>2. 버전 등록</h4>
    </section>
  );
}
