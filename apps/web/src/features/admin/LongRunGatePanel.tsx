import React, { useState } from 'react';
import { apiClient } from '@/shared/api/client';

export interface LongRunGateView {
  closed: boolean;
  version: number;
  confirmed: number | null;
  active: number;
  lostContact: number;
  latestTotalNotAfter: string | null;
  nodes: Array<{ nodeId: string; active: number }>;
  observedAt: string;
}

export const LongRunGatePanel: React.FC = () => {
  const [view, setView] = useState<LongRunGateView | null>(null);
  const [requested, setRequested] = useState(false);
  const [error, setError] = useState(false);
  const load = async () => {
    setRequested(true);
    try {
      const value = await apiClient<LongRunGateView>('/v1/operations/long-run-gate');
      setView(value);
      setError(false);
    } catch {
      setView(null);
      setError(true);
    }
  };
  return (
    <section aria-label="재배포 전 긴 작업 확인" data-testid="long-run-gate-panel" style={{
      padding: '14px 16px', borderRadius: '8px', backgroundColor: 'var(--color-bg-subtle)',
    }}>
      <button type="button" onClick={load} style={{ fontWeight: 600, marginBottom: requested ? '10px' : 0 }}>
        재배포 전 긴 작업 상태 조회
      </button>
      {requested && (error || !view) && (
        <p role="alert" style={{ margin: 0, color: 'var(--color-status-offline)' }}>
          실행 중인 긴 작업 수와 새 작업 차단 상태를 확인할 수 없습니다. 재배포를 보류하세요.
        </p>
      )}
      {requested && view && (
        <div style={{ fontSize: '0.8125rem' }}>
          <p data-testid="long-run-gate-active">실행 중인 긴 작업: <strong>{view.active}건</strong> · 연결 끊김 {view.lostContact}건</p>
          <p data-testid="long-run-gate-closed" role="status">새 긴 작업 시작: <strong>{view.closed ? '차단됨' : '열려 있음'}</strong></p>
          <p>가장 늦은 전체 기한: {view.latestTotalNotAfter ? new Date(view.latestTotalNotAfter).toLocaleString('ko-KR') : '해당 없음'}</p>
          <p style={{ marginBottom: 0, color: 'var(--color-text-muted)' }}>차단·해제·확인은 승인된 inv-long-run-gate 운영자 명령으로 실행합니다.</p>
        </div>
      )}
    </section>
  );
};
