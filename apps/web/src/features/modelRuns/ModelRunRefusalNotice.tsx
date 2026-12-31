import React from 'react';
import type { ModelRunRefusal } from '@/shared/api/modelRuns';

export const ModelRunRefusalNotice: React.FC<{ refusal: ModelRunRefusal }> = ({ refusal }) => (
  <div role="alert" className="studio-start-error" data-testid="model-run-refusal" data-kind={refusal.kind}>
    <strong>{refusal.title}</strong>
    <p>{refusal.advice}</p>
    <p>서버 응답: {refusal.detail}</p>
  </div>
);
