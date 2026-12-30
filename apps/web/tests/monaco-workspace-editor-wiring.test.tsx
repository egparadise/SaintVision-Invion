// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import { createHash } from 'node:crypto';
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { MonacoWorkspaceEditor } from '../src/features/editor/MonacoWorkspaceEditor';
import * as workspaceEditApi from '../src/shared/api/workspaceEditObservation';
import type { WorkspaceEditView } from '../src/contracts/types';

const actualContent = 'const actualWorkspaceValue = 1;\n';
const actualView = {
  projectId: 'prj_test',
  runId: 'run_test_01',
  checkoutId: 'chk_test_01',
  revision: 3,
  sha256: 'c'.repeat(64),
  files: [{ path: 'src/actual.ts', sha256: 'b'.repeat(64), size: actualContent.length, executable: false }],
  readOnly: false,
  snapshot: {
    format: 'workspace-snapshot:1',
    workspaceId: 'wsp_test_100',
    files: [{
      path: 'src/actual.ts',
      sha256: 'b'.repeat(64),
      sizeBytes: actualContent.length,
      executable: false,
      dataBase64: Buffer.from(actualContent).toString('base64'),
    }],
  },
} as unknown as WorkspaceEditView;

function setTextareaValue(textarea: HTMLTextAreaElement, value: string) {
  const descriptor = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
  descriptor?.set?.call(textarea, value);
  textarea.dispatchEvent(new Event('input', { bubbles: true }));
  textarea.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('화면 결함 5대 부류 치유 트랙 3차: MonacoWorkspaceEditor 커널 체크아웃 파일 저장 실배선, 가짜 저장·터미널 제거', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    vi.restoreAllMocks();
    vi.spyOn(workspaceEditApi, 'fetchWorkspaceEditView').mockResolvedValue(actualView);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  // Saving first digests the bytes off the main thread, which act() does not wait for.
  const saveShows = (testId: string) => vi.waitFor(async () => {
    await act(async () => {});
    expect(container.querySelector(`[data-testid="${testId}"]`)).not.toBeNull();
  });

  // =========================================================================
  // 1. 커널 체크아웃 파일 저장 실배선 (runId, checkoutId 컨텍스트 제공 시)
  // =========================================================================
  describe('Priority 6-A: 커널 체크아웃 파일 저장 실배선 및 성공 상태 표출', () => {
    it('runId와 checkoutId가 제공되면 커널 POST .../files API를 정합한 payload로 호출하고 성공 배너를 표출한다', async () => {
      const saved = Buffer.from('// modified content for kernel test\nconst x = 1;');
      const mockResult: WorkspaceEditView = {
        ...actualView,
        revision: 4,
        snapshot: {
          ...actualView.snapshot,
          files: [{ ...actualView.snapshot.files[0], sizeBytes: saved.length,
            dataBase64: saved.toString('base64'), sha256: createHash('sha256').update(saved).digest('hex') }],
        },
        sha256: 'a'.repeat(64),
      };

      const saveSpy = vi
        .spyOn(workspaceEditApi, 'saveWorkspaceEditView')
        .mockResolvedValue(mockResult);

      const onSaveSuccessSpy = vi.fn();

      await act(async () => {
        root.render(
          <MonacoWorkspaceEditor
            workspaceId="wsp_test_100"
            projectId="prj_test"
            runId="run_test_01"
            checkoutId="chk_test_01"
            currentRevision={3}
            currentSha256={'c'.repeat(64)}
            onSaveSuccess={onSaveSuccessSpy}
          />
        );
        await Promise.resolve();
      });

      // 1. 상단 모드 배너가 '커널 체크아웃 실배선 모드'를 안내해야 함
      const topNotice = container.querySelector('[data-testid="editor-unexposed-notice"]');
      expect(topNotice?.textContent).toContain('커널 체크아웃 실배선 모드');
      expect(topNotice?.textContent).toContain('/v1/projects/prj_test/runs/run_test_01/checkouts/chk_test_01/files');

      // 2. 저장 버튼 라벨이 'Save File (Kernel)'이어야 함
      const saveBtn = container.querySelector('[data-testid="editor-save-btn"]') as HTMLButtonElement;
      expect(saveBtn).not.toBeNull();
      expect(saveBtn.textContent?.trim()).toBe('Save File (Kernel)');

      // 3. 파일 내용 변경 (Dirty 상태 유도)
      const textarea = container.querySelector('textarea') as HTMLTextAreaElement;
      expect(textarea).not.toBeNull();
      await act(async () => {
        setTextareaValue(textarea, '// modified content for kernel test\nconst x = 1;');
      });

      // 4. 저장 버튼 클릭
      await act(async () => {
        saveBtn.click();
      });
      await saveShows('editor-save-success-notice');

      // 5. saveWorkspaceEditView가 정확한 계약으로 호출되었는지 검증
      expect(saveSpy).toHaveBeenCalledTimes(1);
      expect(saveSpy).toHaveBeenCalledWith(
        'prj_test',
        'run_test_01',
        'chk_test_01',
        expect.objectContaining({
          expectedRevision: 3,
          expectedSha256: 'c'.repeat(64),
          changes: expect.arrayContaining([
            expect.objectContaining({
              path: 'src/actual.ts',
              expectedSha256: actualView.snapshot.files[0].sha256,
              executable: false,
            }),
          ]),
        })
      );

      // 6. 성공 배너(editor-save-success-notice, role="status") 및 콜백 검증
      const successNotice = container.querySelector('[data-testid="editor-save-success-notice"]');
      expect(successNotice).not.toBeNull();
      expect(successNotice?.getAttribute('role')).toBe('status');
      expect(successNotice?.textContent).toContain('커널 체크아웃 파일 저장 완료');
      expect(successNotice?.textContent).toContain('Revision: 4');
      expect(onSaveSuccessSpy).toHaveBeenCalledWith(mockResult);

      // 7. 오류 배너나 미연결 경고 배너는 없어야 함
      expect(container.querySelector('[data-testid="editor-save-error-banner"]')).toBeNull();
      expect(container.querySelector('[data-testid="editor-context-notice"]')).toBeNull();
    });
  });

  // =========================================================================
  // 2. 커널 저장 실패 시 에러 은폐 차단 및 조기 성공 위장 금지
  // =========================================================================
  describe('Priority 6-B: 커널 저장 실패 시 에러 은폐 차단 및 조기 성공 위장 금지', () => {
    it('백엔드 저장 API 실패 시 에러 배너(role=alert)를 표시하고 성공을 위장하지 않는다', async () => {
      vi.spyOn(workspaceEditApi, 'saveWorkspaceEditView').mockRejectedValue(
        new Error('409 Conflict: revision mismatch on checkout')
      );

      await act(async () => {
        root.render(
          <MonacoWorkspaceEditor
            workspaceId="wsp_test_100"
            projectId="prj_test"
            runId="run_test_01"
            checkoutId="chk_test_01"
          />
        );
        await Promise.resolve();
      });

      // 파일 수정 후 저장
      const textarea = container.querySelector('textarea') as HTMLTextAreaElement;
      await act(async () => {
        setTextareaValue(textarea, '// conflict test');
      });

      const saveBtn = container.querySelector('[data-testid="editor-save-btn"]') as HTMLButtonElement;
      await act(async () => {
        saveBtn.click();
      });
      await saveShows('editor-save-error-banner');

      // 1. 에러 배너(editor-save-error-banner, role="alert") 표출
      const errorBanner = container.querySelector('[data-testid="editor-save-error-banner"]');
      expect(errorBanner).not.toBeNull();
      expect(errorBanner?.getAttribute('role')).toBe('alert');
      expect(errorBanner?.textContent).toContain('409 Conflict: revision mismatch on checkout');

      // 2. 성공 배너는 절대 존재하지 않아야 함
      expect(container.querySelector('[data-testid="editor-save-success-notice"]')).toBeNull();
    });
  });

  // =========================================================================
  // 3. 체크아웃 컨텍스트 부재 시 예시 파일·로컬 저장·시뮬레이션 조작 차단
  // =========================================================================
  describe('Priority 6-C: 체크아웃 미연결 시 예시 파일과 저장 차단', () => {
    it('runId나 checkoutId가 없으면 실제 파일 대신 예시를 보여 주거나 저장하지 않는다', () => {
      const saveSpy = vi.spyOn(workspaceEditApi, 'saveWorkspaceEditView');

      act(() => {
        root.render(<MonacoWorkspaceEditor workspaceId="wsp_standalone_01" projectId="prj_alpha" />);
      });

      const topNotice = container.querySelector('[data-testid="editor-unexposed-notice"]');
      expect(topNotice?.textContent).toContain('체크아웃이 연결되지 않았습니다');
      expect(container.querySelector('[data-testid="editor-no-files"]')?.textContent).toContain('예시 파일은 제공하지 않습니다');
      expect(container.textContent).not.toContain('src/server.ts');
      expect(container.textContent).not.toContain('Simulate 412 Conflict');
      expect(container.textContent).not.toContain('Simulate CP Restart');

      const saveBtn = container.querySelector('[data-testid="editor-save-btn"]') as HTMLButtonElement;
      expect(saveBtn.disabled).toBe(true);
      saveBtn.click();
      expect(saveSpy).not.toHaveBeenCalled();
      expect(container.querySelector('[data-testid="editor-context-notice"]')).toBeNull();
    });
  });

  // =========================================================================
  // 4. 서버에 없는 기능 제거
  // =========================================================================
  it('브라우저가 흉내 내던 터미널과 비어 있는 고정 스냅샷은 체크아웃을 열어도 없다', async () => {
    await act(async () => {
      root.render(
        <MonacoWorkspaceEditor workspaceId="wsp_test_100" projectId="prj_test" runId="run_test_01" checkoutId="chk_test_01" />
      );
      await Promise.resolve();
    });
    expect(container.querySelector('[data-testid="workspace-buffer"]')).not.toBeNull();
    expect(container.querySelector('input')).toBeNull();
    for (const text of ['PTY', 'CONNECTED', 'Checkpoint', 'Frozen', '스냅샷']) {
      expect(container.textContent).not.toContain(text);
    }
  });
});
