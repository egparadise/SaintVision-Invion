import React from 'react';
import { PlacementExplainResult } from '@/contracts/types';

export interface PlacementExplainViewProps {
  explainResult: PlacementExplainResult;
}

export const PlacementExplainView: React.FC<PlacementExplainViewProps> = ({
  explainResult,
}) => {
  const { selectedNodeId, evaluations, policyVersion, snapshotVersion, decidedAt } =
    explainResult;
  const undecided = !selectedNodeId && evaluations.some((e) => e.undetermined);

  return (
    <div
      style={{
        padding: '24px',
        backgroundColor: 'var(--color-bg-surface)',
        borderRadius: 'var(--radius-lg)',
        border: '1px solid var(--color-border-subtle)',
        boxShadow: 'var(--shadow-sm)',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '20px' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <h3 style={{ fontSize: '1.125rem', fontWeight: 600 }}>후보 노드 평가 및 제외 Explain 원장 (AC-05)</h3>
            <span
              data-testid="placement-explain-simulation-badge"
              style={{
                padding: '2px 8px',
                borderRadius: '4px',
                fontSize: '0.6875rem',
                fontWeight: 600,
                backgroundColor: 'var(--color-bg-subtle)',
                color: 'var(--color-status-unknown)',
                border: '1px solid var(--color-status-unknown)',
              }}
            >
              [로컬 시뮬레이션 (UNVERIFIED · 모의)]
            </span>
          </div>
          <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginTop: '2px' }}>
            클라이언트 결정론적 가중치 시뮬레이션 (서버 API 점수 분해는 미측정 · Hard Filter 탈락 사유 추적)
          </p>
        </div>
        <div style={{ textAlign: 'right', fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
          <div>정책(모의): <code>{policyVersion}</code></div>
          <div>스냅샷(모의): <code>{snapshotVersion}</code></div>
          <div>결정 시각: {new Date(decidedAt).toLocaleTimeString('ko-KR')}</div>
        </div>
      </div>

      {/* Winner Summary Banner */}
      <div
        data-testid="placement-explain-winner-banner"
        style={{
          padding: '16px 20px',
          borderRadius: 'var(--radius-md)',
          backgroundColor: 'var(--color-bg-subtle)',
          border: `1px solid ${selectedNodeId ? 'var(--color-status-online)' : undecided || evaluations.length === 0 ? 'var(--color-border-subtle)' : 'var(--color-status-lost)'}`,
          marginBottom: '24px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <span style={{ fontSize: '1.5rem' }}>{selectedNodeId ? '🎯' : undecided || evaluations.length === 0 ? 'ℹ️' : '⚠️'}</span>
          <div>
            <div style={{ fontWeight: 700, fontSize: '1rem' }}>
              {selectedNodeId ? `최적 배치 노드 선정: ${selectedNodeId}` : evaluations.length === 0 ? '평가할 노드가 없습니다' : undecided ? '이 화면에서는 배치할 노드를 계산할 수 없습니다' : '배치 가능한 노드가 없습니다 (전원 탈락)'}
            </div>
            <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginTop: '2px' }}>
              {selectedNodeId
                ? '모든 Hard Filter를 통과하고 가중 종합 점수가 가장 높은 노드가 초과 예약 없이 선정되었습니다.'
                : evaluations.length === 0 ? '노드 목록에 표시할 노드가 없습니다.' : undecided ? '서버가 노드의 용량을 보내지 않아 점수를 매기지 못했습니다. 실제 배치는 실행을 요청할 때 서버가 정합니다.' : `노드 ${evaluations.length}대가 모두 조건에 맞지 않습니다. 아래 이유를 확인하세요.`}
            </p>
          </div>
        </div>
      </div>

      {/* Evaluations Breakdown Cards */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        {evaluations.map((cand) => {
          const isWinner = cand.nodeId === selectedNodeId;
          const passed = cand.hardFilterPassed;

          return (
            <div
              key={cand.nodeId}
              style={{
                padding: '16px',
                borderRadius: 'var(--radius-md)',
                backgroundColor: 'var(--color-bg-subtle)',
                border: `1px solid ${isWinner ? 'var(--color-status-online)' : 'var(--color-border-subtle)'}`,
                display: 'grid',
                gridTemplateColumns: '220px 1fr auto',
                gap: '16px',
                alignItems: 'center',
              }}
            >
              {/* Node Identifier & Status */}
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <span style={{ fontWeight: 700, fontSize: '0.9375rem' }}>{cand.hostname}</span>
                  <span
                    data-testid="placement-explain-candidate-badge"
                    style={{
                      padding: '2px 6px',
                      borderRadius: '4px',
                      fontSize: '0.6875rem',
                      fontWeight: 600,
                      backgroundColor: 'var(--color-bg-subtle)',
                      color: passed ? 'var(--color-status-online)' : cand.undetermined ? 'var(--color-text-secondary)' : 'var(--color-status-lost)',
                      border: `1px solid ${passed ? 'var(--color-status-online)' : cand.undetermined ? 'var(--color-border-strong)' : 'var(--color-status-lost)'}`,
                    }}
                  >
                    {passed ? '통과 (PASSED)' : cand.undetermined ? '판정 못 함' : '탈락 (REJECTED)'}
                  </span>
                </div>
                <code style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>
                  {cand.nodeId} ({cand.os.toUpperCase()})
                </code>
              </div>

              {/* Middle: Details (Rejection reasons OR Scores) */}
              <div>
                {!passed ? (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                    {cand.rejectionReasons.map((reason, idx) => (
                      <div
                        key={idx}
                        style={{
                          fontSize: '0.75rem',
                          color: 'var(--color-status-lost)',
                          display: 'flex',
                          alignItems: 'center',
                          gap: '6px',
                        }}
                      >
                        <span>✕</span> {reason}
                      </div>
                    ))}
                  </div>
                ) : (
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '8px', fontSize: '0.75rem' }}>
                    <div style={{ padding: '6px 8px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '4px' }}>
                      <span style={{ color: 'var(--color-text-muted)' }}>지역성(40%): </span>
                      <strong>{cand.scores?.localityScore}점</strong>
                    </div>
                    <div style={{ padding: '6px 8px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '4px' }}>
                      <span style={{ color: 'var(--color-text-muted)' }}>가용여유(30%): </span>
                      <strong>{cand.scores?.headroomScore}점</strong>
                    </div>
                    <div style={{ padding: '6px 8px', backgroundColor: 'var(--color-bg-surface)', borderRadius: '4px' }}>
                      <span style={{ color: 'var(--color-text-muted)' }}>네트워크(30%): </span>
                      <strong>{cand.scores?.networkCostScore}점</strong>
                    </div>
                  </div>
                )}
                {(cand.unknowns ?? []).map((unknown) => (
                  <div key={unknown} data-testid="placement-explain-unknown" style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)', marginTop: '4px' }}>
                    {unknown}
                  </div>
                ))}
              </div>

              {/* Right: Total Score */}
              <div style={{ textAlign: 'right', minWidth: '80px' }}>
                {passed && cand.scores && (
                  <div>
                    <span
                      data-testid="placement-explain-score-label"
                      style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', display: 'block' }}
                    >
                      로컬 모의 점수 (미측정)
                    </span>
                    <span
                      data-testid="placement-explain-score-value"
                      style={{
                        fontSize: '1.25rem',
                        fontWeight: 700,
                        color: isWinner ? 'var(--color-status-online)' : 'var(--color-text-primary)',
                      }}
                    >
                      {cand.scores.totalScore}점
                    </span>
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};
