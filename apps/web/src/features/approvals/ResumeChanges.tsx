import type { ResumeApprovalChanges, ResumeFileChange } from '../../../../../packages/contracts-ts/src';

const KIND = { added: '추가', modified: '수정', removed: '삭제' } as const;

function describe(file: ResumeFileChange): string {
  const { before, after } = file;
  const size = before && after ? `${before.sizeBytes} → ${after.sizeBytes} B` : `${(after ?? before)?.sizeBytes ?? 0} B`;
  const mode = before && after && before.executable !== after.executable
    ? ` · 실행 권한 ${after.executable ? '추가됨' : '제거됨'}` : '';
  return `${KIND[file.change]} · ${size}${mode}`;
}

function omitted(file: ResumeFileChange): string {
  return file.before?.binary || file.after?.binary
    ? '글자로 된 파일이 아니라 내용 차이를 표시하지 않습니다. 파일이 바뀐 것은 확인되었습니다.'
    : '미리보기 한도를 넘어 내용 차이를 모두 표시하지 못했습니다. 파일이 바뀐 것은 확인되었습니다.';
}

/** What the approver allows to run: the stopped files compared by the server with the frozen ones. */
export function ResumeChanges({ changes }: { changes: ResumeApprovalChanges }) {
  if (!changes.comparable || !changes.files || !changes.directories || !changes.source) {
    return <p role="alert" data-testid="resume-changes-unavailable">
      {changes.reason === 'source_mismatch'
        ? '원래 저장점의 내용이 기록과 달라 바뀐 파일을 비교할 수 없습니다.'
        : '원래 저장점을 읽을 수 없어 바뀐 파일을 비교할 수 없습니다.'}
      {' '}바뀐 파일이 없다는 뜻이 아닙니다. 요청자에게 확인한 뒤 결정하세요.
    </p>;
  }
  const { files, directories, source } = changes;
  return <section aria-label="재개할 때 바뀐 파일" data-testid="resume-changes">
    <h4>저장점과 달라진 파일 {files.length}개{directories.length > 0 && `, 빈 폴더 ${directories.length}개`}</h4>
    <p>{source.attempt}차 실행의 저장점 <code>{source.stepId}</code>과 승인할 입력을 서버가 비교했습니다.</p>
    {files.length === 0 && directories.length === 0 && <p>저장점의 파일을 그대로 이어서 실행합니다.</p>}
    {directories.map((directory) => <p key={directory.path}>
      빈 폴더 <code>{directory.path}</code> · {KIND[directory.change]}
    </p>)}
    {files.map((file) => <details key={file.path} open data-testid={`resume-change-${file.path}`}>
      <summary><code>{file.path}</code> · {describe(file)}</summary>
      {file.textDiff ? <pre>{file.textDiff}</pre>
        : file.truncated && <p>{omitted(file)}</p>}
      <p>SHA-256 <code>{file.before?.sha256 ?? '없음'}</code> → <code>{file.after?.sha256 ?? '없음'}</code></p>
    </details>)}
  </section>;
}
