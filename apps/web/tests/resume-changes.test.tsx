// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ApprovalReviewPanel } from '@/features/approvals/ApprovalReviewPanel';
import type { ApprovalItem } from '@/contracts/types';
import { beginServerRead, noteServerDate } from '@/shared/api/serverClock';
import * as client from '@/shared/api/client';
import { approvalReviewFixture } from './fixtures/approval-review';

const input = { resumeId: 'res_1', inputSha256: 'b'.repeat(64), inputSizeBytes: 900 };
const review = structuredClone(approvalReviewFixture) as any;
review.workload.workspaceResume = {
  ...input, checkoutId: 'chk_1', sourceAttempt: 1, sourceStepId: 'live-2', stepId: 'resume-1', checkpointAttempt: 1,
};
review.approval.expiresAt = new Date(Date.now() + 3_600_000).toISOString();
const a = review.approval;
const item: ApprovalItem = {
  id: a.approvalId, projectId: a.projectId, runId: a.runId, actionDigest: a.actionDigest, boundRunVersion: a.runVersion,
  requestedBy: a.requesterId, requiredApprovals: a.requiredApprovals, policyReason: a.policyVersion,
  expiresAt: a.expiresAt, status: a.status, riskLevel: review.riskLevel,
};
const side = (letter: string, more = {}) => ({ sha256: letter.repeat(64), sizeBytes: 10, executable: false, binary: false, truncated: false, ...more });
const answered = {
  approvalId: a.approvalId, actionDigest: a.actionDigest, ...input, comparable: true,
  source: { attempt: 1, stepId: 'live-2', sha256: 'c'.repeat(64) },
  files: [{ path: 'src/app.py', change: 'modified', before: side('d'), after: side('e', { sizeBytes: 12 }), truncated: false, textDiff: '-old line\n+new line\n' }],
  directories: [],
};

let changes: () => unknown;
let box: HTMLDivElement;
let root: Root;
beforeEach(() => {
  noteServerDate(new Date().toUTCString(), beginServerRead(true)); // A server has told the time.
  box = document.body.appendChild(document.createElement('div'));
  root = createRoot(box);
  vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => {
    if (path.endsWith('/review')) return structuredClone(review);
    if (path === `/v1/projects/${a.projectId}/approvals/${a.approvalId}/changes`) return changes() as never;
    throw new Error(path);
  });
});
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.restoreAllMocks(); });

async function show(answer: () => unknown) {
  changes = answer;
  await act(async () => root.render(
    <ApprovalReviewPanel key={Math.random()} approval={item} currentUserId="usr_reviewer" onApprove={async () => {}} onReject={async () => {}} />));
}
const button = () => [...box.querySelectorAll('button')].find((b) => b.textContent === '승인 확정')!;
const at = (id: string) => box.querySelector<HTMLElement>(`[data-testid="${id}"]`);

it('shows the approver which files changed and how before the approval opens', async () => {
  let arrive!: (value: unknown) => void;
  await show(() => new Promise((resolve) => { arrive = resolve; }));
  expect(button().disabled).toBe(true);
  await act(async () => arrive(answered));
  expect(at('resume-changes')?.textContent).toContain('달라진 파일 1개');
  expect(at('resume-change-src/app.py')?.textContent).toContain('+new line');
  expect(at('resume-change-src/app.py')?.textContent).toContain('10 → 12 B');
  expect(box.textContent).not.toContain('파일 변경 내역이 이 응답에 포함되어 있지 않습니다');
  expect(button().disabled).toBe(false);
});

it('tells a binary, a large and an empty file, a changed mode and folders apart', async () => {
  const file = (path: string, before: unknown, after: unknown, more: object) =>
    ({ path, change: before ? (after ? 'modified' : 'removed') : 'added', before, after, truncated: false, ...more });
  await show(() => ({ ...answered, directories: [{ path: 'old', change: 'removed' }], files: [
    file('a.bin', side('1', { binary: true, truncated: true }), null, { truncated: true }),
    file('big.txt', side('2'), side('3', { truncated: true }), { truncated: true }),
    file('empty', null, side('4', { sizeBytes: 0 }), { textDiff: '' }),
    file('run.sh', side('5'), side('5', { executable: true }), { textDiff: '' }),
  ] }));
  expect(at('resume-changes')?.textContent).toContain('파일 4개, 빈 폴더 1개');
  expect(box.textContent).toContain('빈 폴더 old · 삭제');
  expect(at('resume-change-a.bin')?.textContent).toContain('글자로 된 파일이 아니라');
  expect(at('resume-change-big.txt')?.textContent).toContain('미리보기 한도를 넘어');
  expect(at('resume-change-empty')?.textContent).toContain('추가 · 0 B');
  expect(at('resume-change-empty')?.textContent).not.toContain('표시하지');
  expect(at('resume-change-run.sh')?.textContent).toContain('실행 권한 추가됨');
});

it('says unchanged only when neither a file nor a folder differs', async () => {
  await show(() => ({ ...answered, files: [] }));
  expect(box.textContent).toContain('그대로 이어서 실행합니다');
  await show(() => ({ ...answered, files: [], directories: [{ path: 'old', change: 'removed' }] }));
  expect(box.textContent).not.toContain('그대로 이어서 실행합니다');
});

it('never calls an impossible comparison unchanged', async () => {
  const { source: _s, files: _f, directories: _d, ...rest } = answered;
  for (const [reason, text] of [['source_unavailable', '읽을 수 없어'], ['source_mismatch', '기록과 달라']]) {
    await show(() => ({ ...rest, comparable: false, reason }));
    expect(at('resume-changes-unavailable')?.textContent).toContain(text);
    expect(at('resume-changes-unavailable')?.textContent).toContain('없다는 뜻이 아닙니다');
    expect(at('resume-changes')).toBeNull();
  }
});

it('keeps the approval closed when the comparison is missing or belongs to another input', async () => {
  for (const answer of [
    () => { throw new TypeError('network'); },
    () => ({ ...answered, approvalId: 'apr_other' }), () => ({ ...answered, actionDigest: 'f'.repeat(64) }),
    () => ({ ...answered, inputSha256: 'f'.repeat(64) }), () => ({ ...answered, inputSizeBytes: 1 }),
    () => ({ ...answered, resumeId: 'res_2' }), () => ({ ...answered, directories: undefined }),
  ]) {
    await show(answer);
    expect(box.querySelector('[role="alert"]')?.textContent).toContain('승인이 보류됩니다');
    expect(at('resume-changes')).toBeNull();
    expect(button().disabled).toBe(true);
  }
});
