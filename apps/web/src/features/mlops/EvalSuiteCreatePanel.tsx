import React, { useRef, useState } from 'react';
import { ApiError } from '@/shared/api/client';
import { createEvalSuite, EVAL_CASE_CATEGORIES, type EvalSuiteItem } from '@/shared/api/modelEvidence';
import { generateIdempotencyKey } from '@/shared/api/modelRegistryObservation';
import { Button } from '@/shared/ui/Button';
import { readProblem } from './useProjectList';

interface Props {
  projectId: string;
  canApprove: boolean;
  onCreated: (suite: EvalSuiteItem) => void;
}

const EMPTY_CASE = { key: '', category: 'structured_output', input: '', mustContain: '', mustNotContain: '' };
const MAX_CASES = 1000;
const lines = (value: string) => value.split('\n').map((line) => line.trim()).filter(Boolean);

export function EvalSuiteCreatePanel({ projectId, canApprove, onCreated }: Props) {
  const [name, setName] = useState('');
  const [version, setVersion] = useState('');
  const [description, setDescription] = useState('');
  const [cases, setCases] = useState([{ ...EMPTY_CASE }]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [created, setCreated] = useState<EvalSuiteItem | null>(null);
  // The same input keeps its key, so pressing again after a lost answer cannot create a second suite.
  const pending = useRef<{ body: string; key: string } | null>(null);

  const change = (index: number, field: keyof typeof EMPTY_CASE, value: string) =>
    setCases((known) => known.map((item, at) => (at === index ? { ...item, [field]: value } : item)));

  const missing = !name.trim() || !version.trim()
    ? '묶음 이름과 버전을 넣으세요.'
    : cases.some((item) => !item.key.trim() || !item.input.trim())
      ? '문항마다 이름과 질문을 넣으세요.'
      : new Set(cases.map((item) => item.key.trim())).size !== cases.length
        ? '문항 이름은 서로 달라야 합니다.'
        : cases.some((item) => !lines(item.mustContain).length && !lines(item.mustNotContain).length)
          ? '문항마다 답에 꼭 있어야 하는 말이나 있으면 안 되는 말을 하나 이상 넣으세요.'
          : '';

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy || missing || !canApprove || !projectId) return;
    const input = {
      name: name.trim(),
      version: version.trim(),
      ...(description.trim() && { description: description.trim() }),
      cases: cases.map((item) => ({
        key: item.key.trim(),
        category: item.category,
        definition: {
          input: item.input.trim(), mustContain: lines(item.mustContain), mustNotContain: lines(item.mustNotContain),
        },
      })),
    };
    const body = JSON.stringify(input);
    if (pending.current?.body !== body) pending.current = { body, key: generateIdempotencyKey('evs') };
    setBusy(true);
    setError('');
    setCreated(null);
    try {
      const suite = await createEvalSuite(projectId, input, pending.current.key);
      pending.current = null;
      setCreated(suite);
      onCreated(suite);
    } catch (reason) {
      const taken = reason instanceof ApiError && reason.problem.status === 409;
      setError(taken
        ? `[${reason.problem.code}] 같은 이름과 버전의 평가 묶음이 이미 있습니다. 다른 프로젝트의 묶음과도 겹칠 수 없으니 다른 이름이나 버전을 쓰세요.`
        : readProblem(reason));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-label="평가 묶음 만들기" data-testid="eval-suite-create-panel">
      <h4>1. 평가 묶음 만들기</h4>
      <p>질문과 채점 기준을 묶어 둡니다. 만든 뒤에는 바꿀 수 없으니 고치려면 새 버전으로 만드세요.</p>
      <form noValidate onSubmit={(event) => void create(event)}>
        <label>묶음 이름 <input data-testid="input-suite-name" value={name} maxLength={128} disabled={busy}
          onChange={(event) => setName(event.target.value)} /></label>{' '}
        <label>버전 <input data-testid="input-suite-version" value={version} maxLength={32} disabled={busy}
          onChange={(event) => setVersion(event.target.value)} /></label>{' '}
        <label>설명 (선택) <input data-testid="input-suite-description" value={description} maxLength={4096}
          disabled={busy} onChange={(event) => setDescription(event.target.value)} /></label>
        {cases.map((item, index) => (
          <fieldset key={index} disabled={busy} data-testid={`suite-case-${index}`}>
            <legend>문항 {index + 1}</legend>
            <label>문항 이름 <input data-testid={`input-suite-case-key-${index}`} value={item.key} maxLength={128}
              onChange={(event) => change(index, 'key', event.target.value)} /></label>{' '}
            <label>종류 <select data-testid={`select-suite-case-category-${index}`} value={item.category}
              onChange={(event) => change(index, 'category', event.target.value)}>
              {EVAL_CASE_CATEGORIES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>
            <div><label>질문 <textarea data-testid={`input-suite-case-input-${index}`} value={item.input} rows={2}
              onChange={(event) => change(index, 'input', event.target.value)} /></label></div>
            <div><label>답에 꼭 있어야 하는 말 (한 줄에 하나) <textarea rows={2} value={item.mustContain}
              data-testid={`input-suite-case-must-contain-${index}`}
              onChange={(event) => change(index, 'mustContain', event.target.value)} /></label></div>
            <div><label>답에 있으면 안 되는 말 (한 줄에 하나) <textarea rows={2} value={item.mustNotContain}
              data-testid={`input-suite-case-must-not-contain-${index}`}
              onChange={(event) => change(index, 'mustNotContain', event.target.value)} /></label></div>
            {cases.length > 1 && (
              <Button type="button" size="sm" variant="secondary" data-testid={`btn-remove-suite-case-${index}`}
                onClick={() => setCases((known) => known.filter((_, at) => at !== index))}>문항 {index + 1} 빼기</Button>
            )}
          </fieldset>
        ))}
        <Button type="button" size="sm" variant="secondary" data-testid="btn-add-suite-case"
          disabled={busy || cases.length >= MAX_CASES}
          onClick={() => setCases((known) => [...known, { ...EMPTY_CASE }])}>문항 더하기</Button>{' '}
        <Button type="submit" size="sm" data-testid="btn-create-suite" aria-describedby="suite-create-missing"
          disabled={busy || !canApprove || !projectId || !!missing}>{busy ? '만드는 중...' : '평가 묶음 만들기'}</Button>
        <p id="suite-create-missing" data-testid="suite-create-missing">
          {canApprove ? missing : '평가 묶음을 만들려면 이 프로젝트의 승인 권한이 필요합니다.'}
        </p>
      </form>
      {error && <p role="alert" data-testid="suite-create-error">{error}</p>}
      {created && (
        <p role="status" data-testid="suite-create-notice">
          평가 묶음 {created.name} {created.version}을(를) 만들고 아래에서 골랐습니다. 번호:{' '}
          <code data-testid="created-suite-id">{created.suiteId}</code>
        </p>
      )}
    </section>
  );
}
