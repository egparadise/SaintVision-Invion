export interface StorageSampleOutcome {
  /** Whether the signed record itself checks out. It says nothing about the files. */
  evidenceVerified: boolean;
  evidenceLabel: string;
  sample: 'match' | 'mismatch' | 'unknown';
  sampleLabel: string;
  color: string;
}

/**
 * The record and the sample are two answers: a true record may well say that the files differ.
 * Only a verified record with a healthy, fully compared sample is shown as a match.
 */
export function storageSampleOutcome(observation: object): StorageSampleOutcome {
  const value = observation as Record<string, unknown>;
  const evidenceVerified = value.integrityVerified === true;
  const evidenceLabel = evidenceVerified ? '확인됨 (Evidence verified)' : '확인되지 않음 (Evidence not verified)';
  const mismatches = value.mismatches;
  if (typeof mismatches === 'number' && mismatches > 0) {
    return {
      evidenceVerified, evidenceLabel, sample: 'mismatch', color: 'var(--color-status-offline)',
      sampleLabel: `불일치 ${mismatches}건 있음 (Mismatch found: ${mismatches})`,
    };
  }
  if (evidenceVerified && value.sampleHealthy === true && mismatches === 0 && value.unverifiable === 0 &&
      typeof value.sampled === 'number' && value.sampled > 0) {
    return {
      evidenceVerified, evidenceLabel, sample: 'match', color: 'var(--color-status-online)',
      sampleLabel: '표본 정상 (Sample matches)',
    };
  }
  return {
    evidenceVerified, evidenceLabel, sample: 'unknown', color: 'var(--color-status-degraded)',
    sampleLabel: '정상인지 확인되지 않음 (Sample not confirmed)',
  };
}
