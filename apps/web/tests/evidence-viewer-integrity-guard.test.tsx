// @vitest-environment happy-dom
(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { EvidenceViewer } from '@/features/evidence/EvidenceViewer';

describe('EvidenceViewer Integrity Contract Guard (허위 PASS 차단 및 정직한 미검증 고지)', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it('sealed이고 sha256 해시가 있어도 verified가 참이 아니면 결코 PASS를 위조하지 않고 UNVERIFIED와 안내 배너를 표출한다', async () => {
    // Mock backend returning sealed run with output hash, but NO verified=true
    const mockResult = {
      runId: 'run_test_unverified_01',
      projectId: 'prj_test_pacs',
      state: 'succeeded',
      sealed: true,
      output: {
        sha256: 'sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        sizeBytes: 1024,
        // verified is deliberately omitted/undefined
      },
      completedAt: '2026-09-22T04:00:00.000Z',
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      return {
        ok: true,
        status: 200,
        json: async () => mockResult,
      } as any;
    });

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_unverified_01"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });

    // Allow promise resolution
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const renderedText = container.textContent || '';

    // 1. Must display UNVERIFIED badge
    expect(renderedText).toContain('⚠️ 출력 무결성 미검증 (UNVERIFIED)');

    // 2. Must NOT display PASS badge
    expect(renderedText).not.toContain('✓ 출력 무결성 검증 통과 (PASS)');

    // 3. Must display honest notice banner explaining that hash exists and sealed, but cryptographic verification is pending
    const noticeEl = container.querySelector('[data-testid="evidence-unverified-notice"]');
    expect(noticeEl).not.toBeNull();
    expect(noticeEl?.textContent).toContain('봉인 및 해시 계산 완료 (SEALED)');
    expect(noticeEl?.textContent).toContain('미검증 (UNVERIFIED)');
  });

  it('res.output.verified === true 일 때만 비로소 PASS 뱃지를 표출한다', async () => {
    // Mock backend returning verified=true
    const mockResult = {
      runId: 'run_test_verified_02',
      projectId: 'prj_test_pacs',
      state: 'succeeded',
      sealed: true,
      output: {
        sha256: 'sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        sizeBytes: 1024,
        verified: true, // Cryptographically verified
      },
      completedAt: '2026-09-22T04:00:00.000Z',
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      return {
        ok: true,
        status: 200,
        json: async () => mockResult,
      } as any;
    });

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_verified_02"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });

    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const renderedText = container.textContent || '';

    // 1. Must display PASS badge
    expect(renderedText).toContain('✓ 출력 무결성 검증 통과 (PASS)');

    // 2. Must NOT display UNVERIFIED badge
    expect(renderedText).not.toContain('⚠️ 출력 무결성 미검증 (UNVERIFIED)');

    // 3. Notice banner should not be displayed
    const noticeEl = container.querySelector('[data-testid="evidence-unverified-notice"]');
    expect(noticeEl).toBeNull();
  });

  it('증거가 없는 실행 실패(0073 이전 failed, evidence === null)는 원인을 단정하지 않고 실패 증거 부재 안내와 해시 공백을 표출한다', async () => {
    const mockResult = {
      runId: 'run_test_failed_03',
      projectId: 'prj_test_pacs',
      state: 'failed',
      sealed: false,
      output: null,
      evidence: null,
      stopReceipt: null,
      outputAbsentReason: 'EXECUTION_ERROR',
      completedAt: '2026-09-22T04:00:00.000Z',
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      return {
        ok: true,
        status: 200,
        json: async () => mockResult,
      } as any;
    });

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_failed_03"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });

    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const renderedText = container.textContent || '';

    // 1. Must display RUN_FAILED badge (not misleading FAIL)
    expect(renderedText).toContain('✗ 실행 실패 · 출력 부재 (RUN_FAILED)');

    // 2. Must NOT display PASS badge
    expect(renderedText).not.toContain('✓ 출력 무결성 검증 통과 (PASS)');

    // 3. Must NOT assume process crash or non-tampering when no failure evidence exists
    const noticeEl = container.querySelector('[data-testid="evidence-run-failed-notice"]');
    expect(noticeEl).not.toBeNull();
    expect(noticeEl?.textContent).toContain('실패 증거가 기록되지 않아 원인을 여기서 확인할 수 없습니다');
    expect(noticeEl?.textContent).not.toContain('프로세스 비정상 종료');
    expect(noticeEl?.textContent).not.toContain('출력물 변조가 아니라');

    // 4. Both manifestDigest and outcomeRecordDigest must be absent
    const renderedJson = JSON.parse(container.querySelector('pre')?.textContent || '{}');
    expect(renderedJson.manifestDigest).toBeUndefined();
    expect(renderedJson.outcomeRecordDigest).toBeUndefined();
  });

  it('출력이 존재하나 verified === false인 경우 FAIL 뱃지와 다이제스트 불일치 경고 배너를 표출한다 (계약 확장 대비)', async () => {
    const mockResult = {
      runId: 'run_test_tampered_04',
      projectId: 'prj_test_pacs',
      state: 'succeeded',
      sealed: true,
      output: {
        sha256: 'sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        sizeBytes: 1024,
        verified: false, // Cryptographic verification failed
      },
      completedAt: '2026-09-22T04:00:00.000Z',
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      return {
        ok: true,
        status: 200,
        json: async () => mockResult,
      } as any;
    });

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_tampered_04"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });

    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const renderedText = container.textContent || '';

    // 1. Must display FAIL badge
    expect(renderedText).toContain('✗ 출력 무결성 검증 실패 (FAIL)');

    // 2. Must display cryptographic failure notice banner
    const failEl = container.querySelector('[data-testid="evidence-failed-notice"]');
    expect(failEl).not.toBeNull();
    expect(failEl?.textContent).toContain('출력 무결성 검증 실패 (FAIL)');
    expect(failEl?.textContent).toContain('암호학적 영수증 또는 체크섬 검증에 실패');
  });

  it('성공한 Run(succeeded)은 출력 산출물 해시를 manifestDigest로 표시하고 outcomeRecordDigest는 비운다', async () => {
    const outputHash = 'a'.repeat(64);
    const mockResult = {
      runId: 'run_test_succeeded_05',
      projectId: 'prj_test_pacs',
      state: 'succeeded',
      sealed: true,
      evidence: {
        evidenceId: 'evd_succeeded_05',
        tenantId: 'ten_01',
        runId: 'run_test_succeeded_05',
        traceId: 'a1'.repeat(16),
        timestamp: '2026-12-30T10:00:00.000Z',
        actorId: 'node-output-verifier:v1',
        action: 'verify-process-output',
        policyDecisionId: 'pol_05',
        inputSha256: '1'.repeat(64),
        outputSha256: outputHash,
        result: 'succeeded',
      },
      output: {
        sha256: outputHash,
        sizeBytes: 512,
        verified: true,
      },
      completedAt: '2026-12-30T10:00:00.000Z',
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => mockResult,
    }) as any);

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_succeeded_05"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const pre = container.querySelector('pre');
    expect(pre).not.toBeNull();
    const renderedJson = JSON.parse(pre!.textContent || '{}');
    expect(renderedJson.manifestDigest).toBe(outputHash);
    expect(renderedJson.outcomeRecordDigest).toBeUndefined();
    expect(renderedJson.outcomeRecordDigestKind).toBeUndefined();
    expect(renderedJson.evidenceResult).toBe('succeeded');
    expect(container.querySelector('[data-testid="evidence-status-pass"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="evidence-outcome-record-digest"]')).toBeNull();
  });

  it('실패한 Run(failed + stopReceipt)은 정지 영수증 해시를 manifestDigest에 넣지 않고 outcomeRecordDigest(stop_receipt)로 분리해 안내한다', async () => {
    const stopReceiptHash = 'b'.repeat(64);
    const mockResult = {
      runId: 'run_test_failed_receipt_06',
      projectId: 'prj_test_pacs',
      state: 'failed',
      sealed: false,
      output: null,
      outputAbsentReason: 'No committed output for this attempt',
      stopReceipt: {
        receiptId: 'rcp_failed_06',
        processStarted: true,
        exitCode: 137,
        reason: 'oom_killed',
        finishedAt: '2026-12-30T10:05:00.000Z',
      },
      evidence: {
        evidenceId: 'evd_failed_06',
        tenantId: 'ten_01',
        runId: 'run_test_failed_receipt_06',
        traceId: '2'.repeat(32),
        timestamp: '2026-12-30T10:05:00.000Z',
        actorId: 'node-output-verifier:v1',
        action: 'verify-process-output',
        policyDecisionId: 'pol_06',
        inputSha256: '3'.repeat(64),
        outputSha256: stopReceiptHash,
        result: 'failed',
      },
      completedAt: '2026-12-30T10:05:00.000Z',
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => mockResult,
    }) as any);

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_failed_receipt_06"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const pre = container.querySelector('pre');
    expect(pre).not.toBeNull();
    const renderedJson = JSON.parse(pre!.textContent || '{}');
    expect(renderedJson.manifestDigest).toBeUndefined();
    expect(renderedJson.outcomeRecordDigest).toBe(stopReceiptHash);
    expect(renderedJson.outcomeRecordDigestKind).toBe('stop_receipt');
    expect(renderedJson.evidenceResult).toBe('failed');

    const noticeEl = container.querySelector('[data-testid="evidence-run-failed-notice"]');
    expect(noticeEl).not.toBeNull();
    expect(noticeEl?.textContent).toContain('노드 정지 영수증 해시');
    expect(noticeEl?.textContent).toContain('출력 산출물 해시(manifestDigest)가 아닙니다');

    const digestCode = container.querySelector('[data-testid="evidence-outcome-record-digest"]');
    expect(digestCode?.textContent).toBe(stopReceiptHash);
  });

  it('실패한 Run(failed + stopReceipt 없음)은 실패 기록 해시를 manifestDigest에 넣지 않고 failure_record로 분리한다', async () => {
    const failureRecordHash = 'd'.repeat(64);
    const mockResult = {
      runId: 'run_test_failed_noreceipt_07',
      projectId: 'prj_test_pacs',
      state: 'failed',
      sealed: false,
      output: null,
      stopReceipt: null,
      outputAbsentReason: 'No committed output for this attempt',
      evidence: {
        evidenceId: 'evd_failed_07',
        tenantId: 'ten_01',
        runId: 'run_test_failed_noreceipt_07',
        traceId: '4'.repeat(32),
        timestamp: '2026-12-30T10:06:00.000Z',
        actorId: 'shard-completion:v1',
        action: 'aggregate-verified-shards',
        policyDecisionId: 'shard-completion:v1',
        inputSha256: '5'.repeat(64),
        outputSha256: failureRecordHash,
        result: 'failed',
      },
      completedAt: '2026-12-30T10:06:00.000Z',
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => mockResult,
    }) as any);

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_failed_noreceipt_07"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const pre = container.querySelector('pre');
    expect(pre).not.toBeNull();
    const renderedJson = JSON.parse(pre!.textContent || '{}');
    expect(renderedJson.manifestDigest).toBeUndefined();
    expect(renderedJson.outcomeRecordDigest).toBe(failureRecordHash);
    expect(renderedJson.outcomeRecordDigestKind).toBe('failure_record');
    expect(renderedJson.evidenceResult).toBe('failed');

    const noticeEl = container.querySelector('[data-testid="evidence-run-failed-notice"]');
    expect(noticeEl?.textContent).toContain('실패 기록 해시');
    expect(noticeEl?.textContent).toContain('출력 산출물 해시(manifestDigest)가 아닙니다');
  });

  it('거절된 Run(denied)은 거절 결정 기록 해시를 manifestDigest에 넣지 않고 outcomeRecordDigest(refusal_record)와 실행 거절 안내로 표출한다', async () => {
    const refusalHash = 'e'.repeat(64);
    const mockResult = {
      runId: 'run_test_denied_08',
      projectId: 'prj_test_pacs',
      state: 'failed',
      sealed: false,
      output: null,
      stopReceipt: null,
      outputAbsentReason: 'No committed output for this attempt',
      evidence: {
        evidenceId: 'evd_denied_08',
        tenantId: 'ten_01',
        runId: 'run_test_denied_08',
        traceId: '6'.repeat(32),
        timestamp: '2026-12-30T10:10:00.000Z',
        actorId: 'usr_approver_01',
        action: 'approval.rejected',
        policyDecisionId: 'pol_08',
        inputSha256: '7'.repeat(64),
        outputSha256: refusalHash,
        result: 'denied',
      },
      completedAt: null,
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => mockResult,
    }) as any);

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_denied_08"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const pre = container.querySelector('pre');
    expect(pre).not.toBeNull();
    const renderedJson = JSON.parse(pre!.textContent || '{}');
    expect(renderedJson.manifestDigest).toBeUndefined();
    expect(renderedJson.outcomeRecordDigest).toBe(refusalHash);
    expect(renderedJson.outcomeRecordDigestKind).toBe('refusal_record');
    expect(renderedJson.evidenceResult).toBe('denied');
    expect(renderedJson.evidenceAction).toBe('approval.rejected');

    const noticeEl = container.querySelector('[data-testid="evidence-run-failed-notice"]');
    expect(noticeEl).not.toBeNull();
    expect(noticeEl?.textContent).toContain('실행 거절 · 출력 부재 (RUN_FAILED / DENIED)');
    expect(noticeEl?.textContent).toContain('거절 결정 기록 해시');
    expect(noticeEl?.textContent).toContain('출력 산출물 해시(manifestDigest)가 아닙니다');

    const digestCode = container.querySelector('[data-testid="evidence-outcome-record-digest"]');
    expect(digestCode?.textContent).toBe(refusalHash);
  });

  it('denied와 stopReceipt가 함께 있을 때(예: 시작 권한 상실) 영수증이 아닌 거절 결정 기록 해시(refusal_record)로 분류한다', async () => {
    const refusalHash = 'f'.repeat(64);
    const mockResult = {
      runId: 'run_test_denied_with_receipt_09',
      projectId: 'prj_test_pacs',
      state: 'failed',
      sealed: false,
      output: null,
      outputAbsentReason: 'No committed output for this attempt',
      stopReceipt: {
        receiptId: 'rcp_late_09',
        processStarted: false,
        exitCode: 0,
        reason: 'start_authority_lost',
        finishedAt: '2026-12-30T10:12:00.000Z',
      },
      evidence: {
        evidenceId: 'evd_denied_09',
        tenantId: 'ten_01',
        runId: 'run_test_denied_with_receipt_09',
        traceId: '8'.repeat(32),
        timestamp: '2026-12-30T10:12:00.000Z',
        actorId: 'delivery-queue:v1',
        action: 'authorize-execution-start',
        policyDecisionId: 'pol_09',
        inputSha256: '9'.repeat(64),
        outputSha256: refusalHash,
        result: 'denied',
      },
      completedAt: null,
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => mockResult,
    }) as any);

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_denied_with_receipt_09"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const renderedJson = JSON.parse(container.querySelector('pre')?.textContent || '{}');
    expect(renderedJson.manifestDigest).toBeUndefined();
    expect(renderedJson.outcomeRecordDigest).toBe(refusalHash);
    expect(renderedJson.outcomeRecordDigestKind).toBe('refusal_record');

    const noticeEl = container.querySelector('[data-testid="evidence-run-failed-notice"]');
    expect(noticeEl?.textContent).toContain('거절 결정 기록 해시');
    expect(noticeEl?.textContent).not.toContain('노드 정지 영수증 해시');
    expect(container.querySelector('[data-testid="evidence-outcome-record-digest"]')?.textContent).toBe(refusalHash);
  });

  it('증거가 없는 취소 Run(state === cancelled)은 출력 해시 없이 취소로 끝나 출력이 없다고 안내한다', async () => {
    const mockResult = {
      runId: 'run_test_cancelled_10',
      projectId: 'prj_test_pacs',
      state: 'cancelled',
      sealed: false,
      output: null,
      evidence: null,
      stopReceipt: null,
      outputAbsentReason: 'No committed output for this attempt',
      completedAt: null,
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => mockResult,
    }) as any);

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_cancelled_10"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const renderedJson = JSON.parse(container.querySelector('pre')?.textContent || '{}');
    expect(renderedJson.manifestDigest).toBeUndefined();
    expect(renderedJson.outcomeRecordDigest).toBeUndefined();

    const noticeEl = container.querySelector('[data-testid="evidence-unverified-notice"]');
    expect(noticeEl).not.toBeNull();
    expect(noticeEl?.textContent).toContain('취소로 끝나 출력 산출물이 없습니다');
    expect(noticeEl?.textContent).not.toContain('완료 후 다시 조회');
    expect(noticeEl?.textContent).not.toContain('진행 중이거나');
  });

  it('exitCode 0으로 끝났지만 출력 검증이 실패한 Run은 비정상 종료나 출력 무변조로 단정하지 않는다', async () => {
    const receiptHash = 'c'.repeat(64);
    const mockResult = {
      runId: 'run_test_exit0_verify_fail_11',
      projectId: 'prj_test_pacs',
      state: 'failed',
      sealed: false,
      output: null,
      stopReceipt: {
        receiptId: 'rcp_exit0_11',
        processStarted: true,
        exitCode: 0,
        reason: 'completed',
        finishedAt: '2026-12-30T10:15:00.000Z',
      },
      evidence: {
        evidenceId: 'evd_exit0_11',
        tenantId: 'ten_01',
        runId: 'run_test_exit0_verify_fail_11',
        traceId: 'a'.repeat(32),
        timestamp: '2026-12-30T10:15:00.000Z',
        actorId: 'node-output-verifier:v1',
        action: 'verify-process-output',
        policyDecisionId: 'pol_11',
        inputSha256: 'b'.repeat(64),
        outputSha256: receiptHash,
        result: 'failed',
      },
      completedAt: '2026-12-30T10:15:00.000Z',
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => mockResult,
    }) as any);

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_exit0_verify_fail_11"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const noticeEl = container.querySelector('[data-testid="evidence-run-failed-notice"]');
    expect(noticeEl?.textContent).toContain('종료 코드 0');
    expect(noticeEl?.textContent).toContain('출력 검증');
    expect(noticeEl?.textContent).not.toContain('프로세스 비정상 종료');
    expect(noticeEl?.textContent).not.toContain('출력물 변조가 아니라');
  });

  it('before-execution.* (result=failed, state=cancelled, containment:v1, zero traceId)는 실행 실패로 표기하지 않고 결정 기록 해시·닫힌 대상·추적 없음으로 구분한다', async () => {
    const decisionHash = '1a'.repeat(32);
    const closedTargetHash = '2b'.repeat(32);
    const zeroTrace = '0'.repeat(32);
    const mockResult = {
      runId: 'run_test_before_exec_12',
      projectId: 'prj_test_pacs',
      state: 'cancelled',
      sealed: false,
      output: null,
      stopReceipt: {
        receiptId: 'rcp_unused_12',
        processStarted: false,
        exitCode: 0,
        reason: 'reservation_expired',
        finishedAt: '2026-12-30T10:20:00.000Z',
      },
      evidence: {
        evidenceId: 'evd_before_exec_12',
        tenantId: 'ten_01',
        runId: 'run_test_before_exec_12',
        traceId: zeroTrace,
        timestamp: '2026-12-30T10:20:00.000Z',
        actorId: 'scheduler:v1',
        action: 'before-execution.reservation-expired',
        policyDecisionId: 'containment:v1',
        inputSha256: closedTargetHash,
        outputSha256: decisionHash,
        result: 'failed',
      },
      completedAt: null,
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => mockResult,
    }) as any);

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_before_exec_12"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const renderedText = container.textContent || '';
    expect(renderedText).toContain('실행 전 종료 · 출력 부재 (PRE_EXECUTION)');
    expect(renderedText).toContain('자원 예약 만료');
    expect(renderedText).not.toContain('실행 실패');
    expect(renderedText).not.toContain(zeroTrace);

    const renderedJson = JSON.parse(container.querySelector('pre')?.textContent || '{}');
    expect(renderedJson.manifestDigest).toBeUndefined();
    expect(renderedJson.outcomeRecordDigest).toBe(decisionHash);
    expect(renderedJson.outcomeRecordDigestKind).toBe('decision_record');
    expect(renderedJson.specDigest).toBeUndefined();
    expect(renderedJson.closedTargetDigest).toBe(closedTargetHash);
    expect(renderedJson.traceId).toBeUndefined();
    expect(renderedJson.traceStatus).toBe('추적 없음');
  });

  it('containment.kill-switch(state=cancelled, result=denied, stopReceipt 동반)는 실행되지 않았다고 단정하지 않고 운영자 격리 중단과 결정 기록 해시로 표출한다', async () => {
    const decisionHash = '3c'.repeat(32);
    const closedTargetHash = '4d'.repeat(32);
    const mockResult = {
      runId: 'run_test_containment_13',
      projectId: 'prj_test_pacs',
      state: 'cancelled',
      sealed: false,
      output: null,
      stopReceipt: {
        receiptId: 'rcp_kill_13',
        processStarted: true,
        exitCode: 143,
        reason: 'killed',
        finishedAt: '2026-12-30T10:25:00.000Z',
      },
      evidence: {
        evidenceId: 'evd_containment_13',
        tenantId: 'ten_01',
        runId: 'run_test_containment_13',
        traceId: '0'.repeat(32),
        timestamp: '2026-12-30T10:25:00.000Z',
        actorId: 'usr_operator_01',
        action: 'containment.kill-switch',
        policyDecisionId: 'containment:v1',
        inputSha256: closedTargetHash,
        outputSha256: decisionHash,
        result: 'denied',
      },
      completedAt: null,
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => ({
      ok: true,
      status: 200,
      json: async () => mockResult,
    }) as any);

    await act(async () => {
      root.render(
        <EvidenceViewer
          runId="run_test_containment_13"
          projectId="prj_test_pacs"
          onBack={() => {}}
        />
      );
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });

    const renderedText = container.textContent || '';
    expect(renderedText).toContain('운영자 격리 중단 · 출력 부재 (CONTAINMENT)');
    expect(renderedText).toContain('실행이 이미 시작되었을 수 있으며');
    expect(renderedText).not.toContain('실행되지 않았다');
    expect(renderedText).not.toContain('실행되지 않아');

    const renderedJson = JSON.parse(container.querySelector('pre')?.textContent || '{}');
    expect(renderedJson.manifestDigest).toBeUndefined();
    expect(renderedJson.outcomeRecordDigest).toBe(decisionHash);
    expect(renderedJson.outcomeRecordDigestKind).toBe('decision_record');
    expect(renderedJson.specDigest).toBeUndefined();
    expect(renderedJson.closedTargetDigest).toBe(closedTargetHash);
    expect(renderedJson.traceId).toBeUndefined();
    expect(renderedJson.traceStatus).toBe('추적 없음');
  });
});
