import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { ModelRetryPrepareInput, ModelRetryPrepareResult, NodeItem } from '@/contracts/types';
import type { ModelReleaseResponse } from '@/contracts/model-release-response';
import type { ModelVerifyResponse } from '@/contracts/model-verify-response';
import type { ModelVersionResponse } from '@/contracts/model-version-response';
import type { RetentionPinResponse } from '@/contracts/retention-pin-response';
import {
  computeBinarySha256Hex,
  extractProblemDetails,
  fetchModelExecutionManifest,
  fetchReplicaRepairPlan,
  formatModelStudioProblem,
  type ModelExecutionManifestObservation,
  type ReplicaRepairPlanResponse,
} from '@/shared/api/modelExecutionObservation';
import {
  extendRetentionPin,
  generateIdempotencyKey,
  registerModelVersion,
  releaseModelVersion,
  verifyModelVersion,
} from '@/shared/api/modelRegistryObservation';
import { formatModelRetryProblem, prepareModelRetry } from '@/shared/api/modelRetry';

export interface ModelStudioFabricWorkbenchProps {
  projectId: string;
  clusterNodes?: NodeItem[];
  activeModelId?: string;
  activeVersion?: string;
  activeSourceRunId?: string | null;
}

type WorkbenchTab = 'manifest' | 'repair-plan' | 'registry' | 'run-retry';

const SHA256_LOWER_HEX = /^[0-9a-f]{64}$/;
const MEASUREMENT_ID_REGEX = /^mvm_[0-9A-HJKMNP-TV-Z]{26}$/;

function formatByteCount(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const idx = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / Math.pow(1024, idx)).toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

function getRepairClassBadge(classification: string): {
  label: string;
  color: string;
  border: string;
} {
  if (classification === 'unreplicated') {
    return {
      label: '등록된 사본 기록 없음 (No replica records)',
      color: 'var(--color-status-unknown)',
      border: 'var(--color-status-unknown)',
    };
  }
  if (classification === 'at_risk') {
    return {
      label: '위험 (at_risk)',
      color: 'var(--color-status-degraded)',
      border: 'var(--color-status-degraded)',
    };
  }
  return {
    label: '복제 부족 (under_replicated)',
    color: 'var(--color-status-degraded)',
    border: 'var(--color-status-degraded)',
  };
}

export const ModelStudioFabricWorkbench: React.FC<ModelStudioFabricWorkbenchProps> = ({
  projectId,
  clusterNodes = [],
  activeModelId = '',
  activeVersion = '',
  activeSourceRunId = null,
}) => {
  const [activeTab, setActiveTab] = useState<WorkbenchTab>('manifest');

  // ---------------------------------------------------------------------------
  // 1. Execution Manifest Shard & Replica Observation State
  // ---------------------------------------------------------------------------
  const [manifestModelId, setManifestModelId] = useState(activeModelId);
  const [manifestVersion, setManifestVersion] = useState(activeVersion);
  const [manifestLoading, setManifestLoading] = useState(false);
  const [manifestError, setManifestError] = useState<string | null>(null);
  const [manifestData, setManifestData] = useState<ModelExecutionManifestObservation | null>(null);
  const manifestControllerRef = useRef<AbortController | null>(null);

  // ---------------------------------------------------------------------------
  // 2. Replica Repair Plan State (Read-Only Plan, repairPerformed: false)
  // ---------------------------------------------------------------------------
  const [repairFactorInput, setRepairFactorInput] = useState('2');
  const [repairPlanLoading, setRepairPlanLoading] = useState(false);
  const [repairPlanError, setRepairPlanError] = useState<string | null>(null);
  const [repairPlanData, setRepairPlanData] = useState<ReplicaRepairPlanResponse | null>(null);
  const repairPlanControllerRef = useRef<AbortController | null>(null);
  // An empty list says nothing by itself: there may be no location to look at.
  const repairPlanMet = !!repairPlanData && repairPlanData.locations > 0 && repairPlanData.healthy === repairPlanData.locations;

  // ---------------------------------------------------------------------------
  // 3. VF-CL-03 Registry Import / Register / Verify / Pin / Release State
  // ---------------------------------------------------------------------------
  const [regModelId, setRegModelId] = useState(activeModelId);
  const [regVersion, setRegVersion] = useState(activeVersion);
  const [regSha256, setRegSha256] = useState('');
  const [regByteSize, setRegByteSize] = useState('');
  const [regProducedByRunId, setRegProducedByRunId] = useState('');
  const [regHashing, setRegHashing] = useState(false);
  const [regFileName, setRegFileName] = useState<string | null>(null);

  const [verifyMeasurementId, setVerifyMeasurementId] = useState('');
  const [pinUntil, setPinUntil] = useState('');
  const [releaseLicensePolicy, setReleaseLicensePolicy] = useState('internal-medical-v1');
  const [releaseClassification, setReleaseClassification] = useState<'public' | 'internal' | 'restricted'>('restricted');

  const [registryBusy, setRegistryBusy] = useState<null | 'register' | 'verify' | 'pin' | 'release'>(null);
  const [registryError, setRegistryError] = useState<string | null>(null);
  const [registryNotice, setRegistryNotice] = useState<string | null>(null);

  const [registeredVersion, setRegisteredVersion] = useState<ModelVersionResponse | null>(null);
  const [verifiedVersion, setVerifiedVersion] = useState<ModelVerifyResponse | null>(null);
  const [pinnedVersion, setPinnedVersion] = useState<RetentionPinResponse | null>(null);
  const [releasedVersion, setReleasedVersion] = useState<ModelReleaseResponse | null>(null);

  // Explicit user-override tracking (Finding 1: preserve intentional workbench overrides without freezing on first char)
  const manifestModelDirtyRef = useRef(false);
  const manifestVersionDirtyRef = useRef(false);
  const regModelDirtyRef = useRef(false);
  const regVersionDirtyRef = useRef(false);
  const retryParentRunDirtyRef = useRef(false);

  // Monotonic target sequence + AbortController to guard against late responses repopulating another version (Finding 2)
  const registryTargetSeqRef = useRef(0);
  const registryControllerRef = useRef<AbortController | null>(null);

  // Idempotency key & post-commit duplicate-POST guards (pre-commit retry reuse + post-commit lock)
  const pendingRegKeyRef = useRef<{ fingerprint: string; key: string } | null>(null);
  const committedRegFingerprintRef = useRef<string | null>(null);

  const pendingVerifyKeyRef = useRef<{ fingerprint: string; key: string } | null>(null);
  const committedVerifyFingerprintRef = useRef<string | null>(null);

  const pendingPinKeyRef = useRef<{ fingerprint: string; key: string } | null>(null);
  const committedPinFingerprintRef = useRef<string | null>(null);

  const pendingReleaseKeyRef = useRef<{ fingerprint: string; key: string } | null>(null);
  const committedReleaseFingerprintRef = useRef<string | null>(null);

  // ---------------------------------------------------------------------------
  // 4. Run Journey: Model Retry Preparation State
  // ---------------------------------------------------------------------------
  const [retryParentRunId, setRetryParentRunId] = useState(activeSourceRunId || '');
  const [retryCpuMillis, setRetryCpuMillis] = useState('4000');
  const [retryMemoryBytes, setRetryMemoryBytes] = useState('8589934592');
  const [retryGpuCount, setRetryGpuCount] = useState('1');
  const [retryMinVramBytes, setRetryMinVramBytes] = useState('8589934592');
  const [retryRequiredBytes, setRetryRequiredBytes] = useState('4294967296');
  const [retryMaxHostLoad, setRetryMaxHostLoad] = useState('0.85');
  const [retryPolicyVersion, setRetryPolicyVersion] = useState('v1alpha1');
  const [retryLoading, setRetryLoading] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const [retryNotice, setRetryNotice] = useState<string | null>(null);
  const [retryResult, setRetryResult] = useState<ModelRetryPrepareResult | null>(null);

  const pendingRetryKeyRef = useRef<{ fingerprint: string; key: string } | null>(null);
  const committedRetryFingerprintRef = useRef<string | null>(null);

  function resetRegistryReceiptsForTargetChange(): void {
    registryTargetSeqRef.current += 1;
    registryControllerRef.current?.abort();
    registryControllerRef.current = null;
    setRegistryBusy(null);
    setRegistryError(null);
    setRegistryNotice(null);
    setRegisteredVersion(null);
    setVerifiedVersion(null);
    setPinnedVersion(null);
    setReleasedVersion(null);
    pendingRegKeyRef.current = null;
    committedRegFingerprintRef.current = null;
    pendingVerifyKeyRef.current = null;
    committedVerifyFingerprintRef.current = null;
    pendingPinKeyRef.current = null;
    committedPinFingerprintRef.current = null;
    pendingReleaseKeyRef.current = null;
    committedReleaseFingerprintRef.current = null;
  }

  // Sync confirmed queried model identity from parent ModelStudioView synchronously before paint
  // so workbench inputs never render a stale empty frame while protecting intentional overrides
  useLayoutEffect(() => {
    if (!activeModelId) return;
    if (!manifestModelDirtyRef.current) {
      setManifestModelId(activeModelId);
    }
    if (!regModelDirtyRef.current) {
      setRegModelId((prev) => {
        if (prev !== activeModelId) {
          resetRegistryReceiptsForTargetChange();
        }
        return activeModelId;
      });
    }
  }, [activeModelId]);

  useLayoutEffect(() => {
    if (!activeVersion) return;
    if (!manifestVersionDirtyRef.current) {
      setManifestVersion(activeVersion);
    }
    if (!regVersionDirtyRef.current) {
      setRegVersion((prev) => {
        if (prev !== activeVersion) {
          resetRegistryReceiptsForTargetChange();
        }
        return activeVersion;
      });
    }
  }, [activeVersion]);

  useLayoutEffect(() => {
    if (!activeSourceRunId) return;
    if (!retryParentRunDirtyRef.current) {
      setRetryParentRunId(activeSourceRunId);
    }
  }, [activeSourceRunId]);

  // Reset all project-scoped state cleanly on projectId change
  useEffect(() => {
    manifestControllerRef.current?.abort();
    repairPlanControllerRef.current?.abort();
    manifestModelDirtyRef.current = false;
    manifestVersionDirtyRef.current = false;
    regModelDirtyRef.current = false;
    regVersionDirtyRef.current = false;
    retryParentRunDirtyRef.current = false;
    setManifestLoading(false);
    setManifestError(null);
    setManifestData(null);
    setRepairPlanLoading(false);
    setRepairPlanError(null);
    setRepairPlanData(null);
    resetRegistryReceiptsForTargetChange();
    setRetryLoading(false);
    setRetryError(null);
    setRetryNotice(null);
    setRetryResult(null);
    pendingRetryKeyRef.current = null;
    committedRetryFingerprintRef.current = null;
    return () => {
      manifestControllerRef.current?.abort();
      repairPlanControllerRef.current?.abort();
      registryControllerRef.current?.abort();
    };
  }, [projectId]);

  const nodeHostById = useMemo(() => {
    const map = new Map<string, string>();
    for (const node of clusterNodes) {
      map.set(node.id, node.hostname);
    }
    return map;
  }, [clusterNodes]);

  // ---------------------------------------------------------------------------
  // Handlers
  // ---------------------------------------------------------------------------
  async function handleFetchExecutionManifest(): Promise<void> {
    const targetModelId = manifestModelId.trim();
    const targetVersion = manifestVersion.trim();
    if (!projectId.trim() || !targetModelId || !targetVersion) {
      setManifestError('프로젝트 ID, 관측 모델 ID, 관측 버전을 모두 입력하십시오.');
      return;
    }
    manifestControllerRef.current?.abort();
    const controller = new AbortController();
    manifestControllerRef.current = controller;

    setManifestLoading(true);
    setManifestError(null);
    try {
      const observed = await fetchModelExecutionManifest(
        projectId.trim(),
        targetModelId,
        targetVersion,
        controller.signal
      );
      if (manifestControllerRef.current !== controller) return;
      setManifestData(observed);
      setManifestError(null);
    } catch (err) {
      if (controller.signal.aborted) return;
      // Fail-closed: clear stale shard observation on error/revocation
      setManifestData(null);
      setManifestError(formatModelStudioProblem(err, '실행 매니페스트 · 샤드 관측 조회 실패'));
    } finally {
      if (manifestControllerRef.current === controller) {
        setManifestLoading(false);
      }
    }
  }

  async function handleFetchRepairPlan(): Promise<void> {
    const parsedFactor = Number.parseInt(repairFactorInput.trim(), 10);
    if (!Number.isInteger(parsedFactor) || parsedFactor < 1 || parsedFactor > 16) {
      setRepairPlanError('목표 복제 계수(replicaFactor)는 1에서 16 사이의 정수여야 합니다.');
      return;
    }
    repairPlanControllerRef.current?.abort();
    const controller = new AbortController();
    repairPlanControllerRef.current = controller;

    setRepairPlanLoading(true);
    setRepairPlanError(null);
    try {
      const plan = await fetchReplicaRepairPlan(projectId.trim(), {
        replicaFactor: parsedFactor,
        limit: 50,
        signal: controller.signal,
      });
      if (repairPlanControllerRef.current !== controller) return;
      setRepairPlanData(plan);
      setRepairPlanError(null);
    } catch (err) {
      if (controller.signal.aborted) return;
      setRepairPlanData(null);
      setRepairPlanError(formatModelStudioProblem(err, '복제본 복구 계획 조회 실패'));
    } finally {
      if (repairPlanControllerRef.current === controller) {
        setRepairPlanLoading(false);
      }
    }
  }

  async function handleWeightFileSelected(event: React.ChangeEvent<HTMLInputElement>): Promise<void> {
    const file = event.target.files?.[0];
    if (!file) return;
    setRegHashing(true);
    setRegistryError(null);
    setRegistryNotice(null);
    try {
      const sha256 = await computeBinarySha256Hex(file);
      setRegSha256(sha256);
      setRegByteSize(String(file.size));
      setRegFileName(file.name);
      pendingRegKeyRef.current = null;
      committedRegFingerprintRef.current = null;
    } catch (err) {
      setRegistryError(formatModelStudioProblem(err, '가중치 파일 바이너리 SHA-256 계산 실패'));
    } finally {
      setRegHashing(false);
    }
  }

  function resolvePendingKey(
    ref: React.MutableRefObject<{ fingerprint: string; key: string } | null>,
    prefix: string,
    fingerprint: string
  ): string {
    if (ref.current && ref.current.fingerprint === fingerprint) {
      return ref.current.key;
    }
    const nextKey = generateIdempotencyKey(prefix);
    ref.current = { fingerprint, key: nextKey };
    return nextKey;
  }

  async function handleRegisterModelVersion(event: React.FormEvent): Promise<void> {
    event.preventDefault();
    const mId = regModelId.trim();
    const ver = regVersion.trim();
    const sha = regSha256.trim().toLowerCase();
    const bytes = regByteSize.trim() ? Number.parseInt(regByteSize.trim(), 10) : 0;
    const runId = regProducedByRunId.trim() || null;

    if (!mId || !ver) {
      setRegistryError('등록 대상 모델 ID와 버전을 입력하십시오.');
      return;
    }
    if (!SHA256_LOWER_HEX.test(sha)) {
      setRegistryError('contentSha256은 64자 소문자 16진수 SHA-256 다이제스트여야 합니다.');
      return;
    }
    if (!Number.isInteger(bytes) || bytes < 0) {
      setRegistryError('바이트 크기(byteSize)는 0 이상의 정수여야 합니다.');
      return;
    }

    const fingerprint = JSON.stringify({
      projectId: projectId.trim(),
      modelId: mId,
      version: ver,
      contentSha256: sha,
      byteSize: bytes,
      producedByRunId: runId,
    });

    if (committedRegFingerprintRef.current === fingerprint && registeredVersion) {
      setRegistryError(null);
      setRegistryNotice(
        `이미 등록된 초안 버전입니다 (${registeredVersion.modelVersionId} · ${registeredVersion.uri}). 중복 POST를 차단했습니다.`
      );
      return;
    }

    const idempotencyKey = resolvePendingKey(pendingRegKeyRef, 'reg', fingerprint);
    const requestSeq = registryTargetSeqRef.current;
    registryControllerRef.current?.abort();
    const controller = new AbortController();
    registryControllerRef.current = controller;

    setRegistryBusy('register');
    setRegistryError(null);
    setRegistryNotice(null);
    try {
      const payload = {
        version: ver,
        contentSha256: sha,
        byteSize: bytes,
        ...(runId ? { producedByRunId: runId } : {}),
      };
      const res = await registerModelVersion(projectId.trim(), mId, payload, {
        idempotencyKey,
        signal: controller.signal,
      });
      if (registryTargetSeqRef.current !== requestSeq || controller.signal.aborted) return;
      if (res.modelId !== mId || res.version !== ver) return;
      setRegisteredVersion(res);
      committedRegFingerprintRef.current = fingerprint;
      pendingRegKeyRef.current = null;
      setRegistryNotice(`초안 버전 등록 확인됨: ${res.modelId}@${res.version} · ${res.modelVersionId} (${res.uri})`);
    } catch (err) {
      if (registryTargetSeqRef.current !== requestSeq || controller.signal.aborted) return;
      setRegistryError(formatModelStudioProblem(err, '모델 버전 등록 실패'));
    } finally {
      if (registryTargetSeqRef.current === requestSeq && registryControllerRef.current === controller) {
        setRegistryBusy(null);
      }
    }
  }

  async function handleVerifyModelVersion(): Promise<void> {
    const mId = regModelId.trim();
    const ver = regVersion.trim();
    const measurementId = verifyMeasurementId.trim();
    if (!mId || !ver) {
      setRegistryError('검증 대상 모델 ID와 버전을 입력하십시오.');
      return;
    }
    if (!MEASUREMENT_ID_REGEX.test(measurementId)) {
      setRegistryError('커널 계측 ID는 mvm_ 접두사 + 26자 ULID 형식이어야 합니다.');
      return;
    }

    const fingerprint = JSON.stringify({
      projectId: projectId.trim(),
      modelId: mId,
      version: ver,
      measurementId,
    });
    if (committedVerifyFingerprintRef.current === fingerprint && verifiedVersion) {
      setRegistryError(null);
      setRegistryNotice(
        `이미 적용된 계측 검증입니다 (${verifiedVersion.verifiedMeasurementId}). 중복 POST를 차단했습니다.`
      );
      return;
    }

    const idempotencyKey = resolvePendingKey(pendingVerifyKeyRef, 'w3', fingerprint);
    const requestSeq = registryTargetSeqRef.current;
    registryControllerRef.current?.abort();
    const controller = new AbortController();
    registryControllerRef.current = controller;

    setRegistryBusy('verify');
    setRegistryError(null);
    setRegistryNotice(null);
    try {
      const res = await verifyModelVersion(
        projectId.trim(),
        mId,
        ver,
        { measurementId },
        { idempotencyKey, signal: controller.signal }
      );
      if (registryTargetSeqRef.current !== requestSeq || controller.signal.aborted) return;
      if (res.modelId !== mId || res.version !== ver) return;
      setVerifiedVersion(res);
      committedVerifyFingerprintRef.current = fingerprint;
      pendingVerifyKeyRef.current = null;
      setRegistryNotice(
        `계측 검증 적용됨: ${res.modelId}@${res.version} · ${res.verifiedMeasurementId} (newlyVerified: ${String(res.newlyVerified)})`
      );
    } catch (err) {
      if (registryTargetSeqRef.current !== requestSeq || controller.signal.aborted) return;
      setRegistryError(formatModelStudioProblem(err, '모델 계측 검증 실패'));
    } finally {
      if (registryTargetSeqRef.current === requestSeq && registryControllerRef.current === controller) {
        setRegistryBusy(null);
      }
    }
  }

  async function handleExtendRetentionPin(): Promise<void> {
    const mId = regModelId.trim();
    const ver = regVersion.trim();
    const until = pinUntil.trim();
    if (!mId || !ver || !until) {
      setRegistryError('보존 핀 대상 모델 ID, 버전, 만료 시각(until)을 입력하십시오.');
      return;
    }

    const fingerprint = JSON.stringify({
      projectId: projectId.trim(),
      modelId: mId,
      version: ver,
      until,
    });
    if (committedPinFingerprintRef.current === fingerprint && pinnedVersion) {
      setRegistryError(null);
      setRegistryNotice(
        `이미 적용된 보존 핀입니다 (${pinnedVersion.retentionPinnedUntil}). 중복 POST를 차단했습니다.`
      );
      return;
    }

    const idempotencyKey = resolvePendingKey(pendingPinKeyRef, 'pin', fingerprint);
    const requestSeq = registryTargetSeqRef.current;
    registryControllerRef.current?.abort();
    const controller = new AbortController();
    registryControllerRef.current = controller;

    setRegistryBusy('pin');
    setRegistryError(null);
    setRegistryNotice(null);
    try {
      const res = await extendRetentionPin(
        projectId.trim(),
        mId,
        ver,
        { until },
        { idempotencyKey, signal: controller.signal }
      );
      if (registryTargetSeqRef.current !== requestSeq || controller.signal.aborted) return;
      if (res.modelId !== mId || res.version !== ver) return;
      setPinnedVersion(res);
      committedPinFingerprintRef.current = fingerprint;
      pendingPinKeyRef.current = null;
      setRegistryNotice(
        `보존 핀 확인됨: ${res.modelId}@${res.version} · ${res.retentionPinnedUntil} (extended: ${String(res.extended)})`
      );
    } catch (err) {
      if (registryTargetSeqRef.current !== requestSeq || controller.signal.aborted) return;
      setRegistryError(formatModelStudioProblem(err, '보존 핀 연장 실패'));
    } finally {
      if (registryTargetSeqRef.current === requestSeq && registryControllerRef.current === controller) {
        setRegistryBusy(null);
      }
    }
  }

  async function handleReleaseModelVersion(): Promise<void> {
    const mId = regModelId.trim();
    const ver = regVersion.trim();
    const licensePolicy = releaseLicensePolicy.trim();
    if (!mId || !ver || !licensePolicy) {
      setRegistryError('릴리스 대상 모델 ID, 버전, 라이선스 정책을 입력하십시오.');
      return;
    }

    const fingerprint = JSON.stringify({
      projectId: projectId.trim(),
      modelId: mId,
      version: ver,
      licensePolicy,
      classification: releaseClassification,
    });
    if (committedReleaseFingerprintRef.current === fingerprint && releasedVersion) {
      setRegistryError(null);
      setRegistryNotice(
        `이미 릴리스 승격이 완료된 버전입니다 (${releasedVersion.modelVersionId} · stage: ${releasedVersion.stage}). 중복 POST를 차단했습니다.`
      );
      return;
    }

    const idempotencyKey = resolvePendingKey(pendingReleaseKeyRef, 'rel', fingerprint);
    const requestSeq = registryTargetSeqRef.current;
    registryControllerRef.current?.abort();
    const controller = new AbortController();
    registryControllerRef.current = controller;

    setRegistryBusy('release');
    setRegistryError(null);
    setRegistryNotice(null);
    try {
      const res = await releaseModelVersion(
        projectId.trim(),
        mId,
        ver,
        {
          licensePolicy,
          classification: releaseClassification,
        },
        { idempotencyKey, signal: controller.signal }
      );
      if (registryTargetSeqRef.current !== requestSeq || controller.signal.aborted) return;
      if (res.modelId !== mId || res.version !== ver) return;
      setReleasedVersion(res);
      committedReleaseFingerprintRef.current = fingerprint;
      pendingReleaseKeyRef.current = null;
      setRegistryNotice(`릴리스 단계 승격 확인됨: ${res.modelId}@${res.version} · ${res.modelVersionId} (stage: ${res.stage})`);
    } catch (err) {
      if (registryTargetSeqRef.current !== requestSeq || controller.signal.aborted) return;
      setRegistryError(formatModelStudioProblem(err, '모델 릴리스 승격 실패'));
    } finally {
      if (registryTargetSeqRef.current === requestSeq && registryControllerRef.current === controller) {
        setRegistryBusy(null);
      }
    }
  }

  async function handlePrepareModelRetry(event: React.FormEvent): Promise<void> {
    event.preventDefault();
    const parentRunId = retryParentRunId.trim();
    const cpuMillis = Number.parseInt(retryCpuMillis.trim(), 10);
    const memoryBytes = Number.parseInt(retryMemoryBytes.trim(), 10);
    const gpuCount = Number.parseInt(retryGpuCount.trim(), 10);
    const minVramBytes = Number.parseInt(retryMinVramBytes.trim(), 10);
    const requiredBytes = Number.parseInt(retryRequiredBytes.trim(), 10);
    const maxHostLoad = Number.parseFloat(retryMaxHostLoad.trim());
    const policyVersion = retryPolicyVersion.trim();

    if (!parentRunId) {
      setRetryError('부모 실패 실행 ID(parentRunId)를 입력하십시오.');
      return;
    }
    if (
      !Number.isInteger(cpuMillis) ||
      cpuMillis < 1 ||
      !Number.isInteger(memoryBytes) ||
      memoryBytes < 1 ||
      !Number.isInteger(gpuCount) ||
      gpuCount < 0 ||
      !Number.isInteger(minVramBytes) ||
      minVramBytes < 0 ||
      !Number.isInteger(requiredBytes) ||
      requiredBytes < 0 ||
      !Number.isFinite(maxHostLoad) ||
      maxHostLoad < 0 ||
      maxHostLoad > 1 ||
      !policyVersion
    ) {
      setRetryError('재시도 실행 사양 입력값이 계약 범위(ModelRetryPrepareInput)를 벗어났습니다.');
      return;
    }

    const input: ModelRetryPrepareInput = {
      cpuMillis,
      memoryBytes,
      gpuCount,
      minVramBytes,
      requiredBytes,
      maxHostLoad,
      runtime: 'container',
      policyVersion,
    };

    const fingerprint = JSON.stringify({
      projectId: projectId.trim(),
      parentRunId,
      input,
    });
    if (committedRetryFingerprintRef.current === fingerprint && retryResult) {
      setRetryError(null);
      setRetryNotice(
        `이미 준비된 재시도 실행 계획입니다 (${retryResult.run.runId} · 세대 ${retryResult.generation}). 중복 POST를 차단했습니다.`
      );
      return;
    }

    const idempotencyKey = resolvePendingKey(pendingRetryKeyRef, 'retry', fingerprint);
    setRetryLoading(true);
    setRetryError(null);
    setRetryNotice(null);
    try {
      const res = await prepareModelRetry(projectId.trim(), parentRunId, input, { idempotencyKey });
      setRetryResult(res);
      committedRetryFingerprintRef.current = fingerprint;
      pendingRetryKeyRef.current = null;
      setRetryNotice(
        `새 재시도 실행 계획 준비됨: ${res.run.runId} (노드 ${res.placement.nodeId}, 승인/동결 입력 필요)`
      );
    } catch (err) {
      const problem = extractProblemDetails(err);
      if (problem) {
        setRetryError(formatModelRetryProblem(problem, projectId.trim()));
      } else {
        setRetryError(formatModelStudioProblem(err, 'Model Retry 준비 실패'));
      }
    } finally {
      setRetryLoading(false);
    }
  }

  const shardRows = useMemo(() => {
    if (!manifestData) return [];
    const byIndex = new Map<number, ModelExecutionManifestObservation['shardLocations']>();
    for (const loc of manifestData.shardLocations) {
      const list = byIndex.get(loc.shardIndex) ?? [];
      list.push(loc);
      byIndex.set(loc.shardIndex, list);
    }
    return manifestData.shards.map((shard) => ({
      shard,
      locations: byIndex.get(shard.index) ?? [],
    }));
  }, [manifestData]);

  const inputStyle: React.CSSProperties = {
    width: '100%',
    maxWidth: '100%',
    minWidth: 0,
    boxSizing: 'border-box',
    padding: '6px 10px',
    backgroundColor: 'var(--color-bg-subtle)',
    border: '1px solid var(--color-border-strong)',
    borderRadius: '4px',
    color: 'var(--color-text-primary)',
    fontSize: '0.8125rem',
  };

  const primaryBtnStyle: React.CSSProperties = {
    padding: '6px 12px',
    backgroundColor: 'var(--color-brand-primary-bg)',
    color: 'var(--color-brand-primary-fg)',
    border: '1px solid var(--color-brand-primary-bg)',
    borderRadius: '4px',
    fontSize: '0.8125rem',
    fontWeight: 600,
    cursor: 'pointer',
  };

  const secondaryBtnStyle: React.CSSProperties = {
    padding: '6px 12px',
    backgroundColor: 'var(--color-bg-subtle)',
    color: 'var(--color-text-primary)',
    border: '1px solid var(--color-border-strong)',
    borderRadius: '4px',
    fontSize: '0.8125rem',
    fontWeight: 600,
    cursor: 'pointer',
  };

  const cardStyle: React.CSSProperties = {
    padding: '14px',
    backgroundColor: 'var(--color-bg-surface)',
    border: '1px solid var(--color-border-strong)',
    borderRadius: '8px',
    display: 'flex',
    flexDirection: 'column',
    gap: '12px',
    boxSizing: 'border-box',
    maxWidth: '100%',
    minWidth: 0,
    overflowWrap: 'anywhere',
  };

  const fieldLabelStyle: React.CSSProperties = {
    display: 'flex',
    flexDirection: 'column',
    gap: '4px',
    fontSize: '0.75rem',
    color: 'var(--color-text-secondary)',
    minWidth: 0,
    flex: '1 1 180px',
  };

  const tabItems: Array<{ id: WorkbenchTab; label: string }> = [
    { id: 'manifest', label: '샤드·복제본 관측' },
    { id: 'repair-plan', label: '복제본 복구 계획' },
    { id: 'registry', label: '등록·검증·릴리스 (VF-CL-03)' },
    { id: 'run-retry', label: '실행 재시도 준비' },
  ];

  return (
    <section
      data-testid="model-studio-fabric-workbench"
      aria-label="모델 샤드·복제본 및 등록·복구·실행 워크벤치"
      style={cardStyle}
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', minWidth: 0 }}>
        <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 700, color: 'var(--color-text-primary)' }}>
          모델 샤드·복제본 및 등록·복구·실행 워크벤치
        </h3>
        <p style={{ margin: 0, fontSize: '0.75rem', color: 'var(--color-text-secondary)' }}>
          커널 실행 매니페스트 관측, 읽기 전용 복제본 복구 계획, VF-CL-03 모델 등록·검증·핀·릴리스 및 실패 실행 재시도 준비를 계약 라우트로 수행합니다.
        </p>
      </div>

      {/* Tab Strip */}
      <div
        role="tablist"
        aria-label="Model Studio 워크벤치 탭"
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          gap: '8px',
          maxWidth: '100%',
          minWidth: 0,
        }}
      >
        {tabItems.map((tab) => {
          const selected = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={selected}
              data-testid={`workbench-tab-${tab.id}`}
              onClick={() => setActiveTab(tab.id)}
              style={selected ? primaryBtnStyle : secondaryBtnStyle}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* =================================================================== */}
      {/* TAB 1: Execution Manifest Shard & Replica Observation               */}
      {/* =================================================================== */}
      {activeTab === 'manifest' && (
        <div
          role="tabpanel"
          data-testid="workbench-panel-manifest"
          style={{ display: 'flex', flexDirection: 'column', gap: '12px', minWidth: 0 }}
        >
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px', alignItems: 'flex-end' }}>
            <label style={fieldLabelStyle}>
              관측 모델 ID
              <input
                data-testid="manifest-model-id-input"
                value={manifestModelId}
                maxLength={30}
                placeholder="mdl_..."
                onChange={(e) => {
                  const val = e.target.value;
                  manifestModelDirtyRef.current = val.trim().length > 0;
                  setManifestModelId(val);
                }}
                style={inputStyle}
              />
            </label>
            <label style={fieldLabelStyle}>
              관측 버전
              <input
                data-testid="manifest-version-input"
                value={manifestVersion}
                maxLength={64}
                placeholder="1.0.0"
                onChange={(e) => {
                  const val = e.target.value;
                  manifestVersionDirtyRef.current = val.trim().length > 0;
                  setManifestVersion(val);
                }}
                style={inputStyle}
              />
            </label>
            <button
              type="button"
              data-testid="fetch-execution-manifest-btn"
              disabled={manifestLoading || !projectId.trim() || !manifestModelId.trim() || !manifestVersion.trim()}
              onClick={() => void handleFetchExecutionManifest()}
              style={primaryBtnStyle}
            >
              {manifestLoading ? '매니페스트 조회 중…' : '실행 매니페스트 조회'}
            </button>
          </div>

          {manifestError && (
            <div
              role="alert"
              data-testid="execution-manifest-error"
              style={{
                padding: '10px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-offline)',
                borderRadius: '6px',
                color: 'var(--color-status-offline)',
                fontSize: '0.8125rem',
                display: 'flex',
                flexWrap: 'wrap',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: '8px',
              }}
            >
              <span>{manifestError}</span>
              <button
                type="button"
                data-testid="retry-execution-manifest-btn"
                onClick={() => void handleFetchExecutionManifest()}
                style={secondaryBtnStyle}
              >
                관측 재시도
              </button>
            </div>
          )}

          {manifestData && (
            <div
              data-testid="execution-manifest-result"
              style={{ display: 'flex', flexDirection: 'column', gap: '10px', minWidth: 0 }}
            >
              <div
                style={{
                  display: 'flex',
                  flexWrap: 'wrap',
                  gap: '8px',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                }}
              >
                <span
                  data-testid="manifest-materialisable-badge"
                  role={manifestData.materialisable ? 'status' : 'alert'}
                  style={{
                    padding: '4px 8px',
                    borderRadius: '4px',
                    fontSize: '0.75rem',
                    fontWeight: 600,
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: `1px solid ${
                      manifestData.materialisable
                        ? 'var(--color-status-online)'
                        : 'var(--color-status-offline)'
                    }`,
                    color: manifestData.materialisable
                      ? 'var(--color-status-online)'
                      : 'var(--color-status-offline)',
                  }}
                >
                  {manifestData.materialisable
                    ? '구체화 가능 (materialisable: true)'
                    : '구체화 불가 (materialisable: false · 준비 복제본 누락 샤드 존재)'}
                </span>
                <span
                  data-testid="manifest-observed-at"
                  style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)' }}
                >
                  관측 시각: {manifestData.observedAt}
                </span>
              </div>

              <div
                data-testid="manifest-non-authority-notice"
                role="status"
                style={{
                  padding: '8px 10px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-unknown)',
                  borderRadius: '6px',
                  color: 'var(--color-status-unknown)',
                  fontSize: '0.75rem',
                }}
              >
                비권한 관측 (executionAuthorized: false · requiresExecutionRevalidation: true): 이 매니페스트 투영은 실행 허가가 아니며 실행 시 커널 재검증이 필요합니다.
              </div>

              <p
                style={{
                  margin: 0,
                  fontSize: '0.75rem',
                  color: 'var(--color-text-secondary)',
                  fontFamily: 'monospace',
                  overflowWrap: 'anywhere',
                }}
              >
                {manifestData.modelId}@{manifestData.version} · hash {manifestData.manifestHash} ·{' '}
                {manifestData.licensePolicy} · {manifestData.classification}
              </p>

              <div style={{ overflowX: 'auto', maxWidth: '100%' }}>
                <table
                  data-testid="execution-manifest-shards-table"
                  style={{
                    width: '100%',
                    borderCollapse: 'collapse',
                    fontSize: '0.75rem',
                    textAlign: 'left',
                  }}
                >
                  <thead>
                    <tr
                      style={{
                        borderBottom: '1px solid var(--color-border-strong)',
                        color: 'var(--color-text-secondary)',
                      }}
                    >
                      <th style={{ padding: '6px 8px' }}>샤드</th>
                      <th style={{ padding: '6px 8px' }}>범위 / 크기</th>
                      <th style={{ padding: '6px 8px' }}>SHA-256</th>
                      <th style={{ padding: '6px 8px' }}>위치 · 버전 · 준비 노드</th>
                      <th style={{ padding: '6px 8px' }}>상태</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shardRows.map(({ shard, locations }) => {
                      const shardMaterialisable = locations.some((l) => l.materialisable);
                      return (
                        <tr
                          key={shard.index}
                          data-testid={`manifest-shard-row-${shard.index}`}
                          style={{ borderBottom: '1px solid var(--color-border-strong)' }}
                        >
                          <td style={{ padding: '6px 8px', fontWeight: 600 }}>#{shard.index}</td>
                          <td style={{ padding: '6px 8px', fontFamily: 'monospace' }}>
                            {shard.offset}..{shard.offset + shard.byteLength} ({formatByteCount(shard.byteLength)})
                          </td>
                          <td
                            style={{ padding: '6px 8px', fontFamily: 'monospace' }}
                            title={shard.sha256}
                          >
                            {shard.sha256.slice(0, 12)}…
                          </td>
                          <td style={{ padding: '6px 8px' }}>
                            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                              {locations.map((loc) => (
                                <div
                                  key={`${loc.locationId}-${loc.locationVersion}`}
                                  data-testid={`manifest-location-${loc.locationId}`}
                                  style={{ display: 'flex', flexWrap: 'wrap', gap: '4px', alignItems: 'center' }}
                                >
                                  <span style={{ fontFamily: 'monospace', color: 'var(--color-text-primary)' }}>
                                    {loc.locationId} (v{loc.locationVersion})
                                  </span>
                                  {loc.readyNodes.length > 0 ? (
                                    loc.readyNodes.map((nodeId) => (
                                      <span
                                        key={nodeId}
                                        style={{
                                          padding: '1px 6px',
                                          borderRadius: '4px',
                                          backgroundColor: 'var(--color-bg-subtle)',
                                          border: '1px solid var(--color-status-online)',
                                          color: 'var(--color-status-online)',
                                        }}
                                      >
                                        {nodeHostById.get(nodeId) ?? nodeId}
                                      </span>
                                    ))
                                  ) : (
                                    <span
                                      style={{
                                        padding: '1px 6px',
                                        borderRadius: '4px',
                                        backgroundColor: 'var(--color-bg-subtle)',
                                        border: '1px solid var(--color-status-offline)',
                                        color: 'var(--color-status-offline)',
                                      }}
                                    >
                                      준비 노드 없음 (0)
                                    </span>
                                  )}
                                </div>
                              ))}
                            </div>
                          </td>
                          <td style={{ padding: '6px 8px' }}>
                            <span
                              data-testid={`manifest-shard-state-${shard.index}`}
                              style={{
                                padding: '2px 6px',
                                borderRadius: '4px',
                                fontWeight: 600,
                                backgroundColor: 'var(--color-bg-subtle)',
                                border: `1px solid ${
                                  shardMaterialisable
                                    ? 'var(--color-status-online)'
                                    : 'var(--color-status-offline)'
                                }`,
                                color: shardMaterialisable
                                  ? 'var(--color-status-online)'
                                  : 'var(--color-status-offline)',
                              }}
                            >
                              {shardMaterialisable ? '구체화 가능' : '복제본 부재'}
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}

      {/* =================================================================== */}
      {/* TAB 2: Replica Repair Plan (Read-Only, repairPerformed: false)       */}
      {/* =================================================================== */}
      {activeTab === 'repair-plan' && (
        <div
          role="tabpanel"
          data-testid="workbench-panel-repair-plan"
          style={{ display: 'flex', flexDirection: 'column', gap: '12px', minWidth: 0 }}
        >
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px', alignItems: 'flex-end' }}>
            <label style={fieldLabelStyle}>
              목표 복제 계수 (replicaFactor, 1~16)
              <input
                data-testid="repair-factor-input"
                type="number"
                min={1}
                max={16}
                value={repairFactorInput}
                onChange={(e) => setRepairFactorInput(e.target.value)}
                style={inputStyle}
              />
            </label>
            <button
              type="button"
              data-testid="fetch-repair-plan-btn"
              disabled={repairPlanLoading || !projectId.trim()}
              onClick={() => void handleFetchRepairPlan()}
              style={primaryBtnStyle}
            >
              {repairPlanLoading ? '복구 계획 조회 중…' : '복구 계획 조회'}
            </button>
          </div>

          {repairPlanError && (
            <div
              role="alert"
              data-testid="repair-plan-error"
              style={{
                padding: '10px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-offline)',
                borderRadius: '6px',
                color: 'var(--color-status-offline)',
                fontSize: '0.8125rem',
                display: 'flex',
                flexWrap: 'wrap',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: '8px',
              }}
            >
              <span>{repairPlanError}</span>
              <button
                type="button"
                data-testid="retry-repair-plan-btn"
                onClick={() => void handleFetchRepairPlan()}
                style={secondaryBtnStyle}
              >
                복구 계획 재시도
              </button>
            </div>
          )}

          {repairPlanData && (
            <div
              data-testid="replica-repair-plan-result"
              style={{ display: 'flex', flexDirection: 'column', gap: '10px', minWidth: 0 }}
            >
              <div
                role="status"
                data-testid="repair-plan-readonly-notice"
                style={{
                  padding: '8px 10px',
                  backgroundColor: 'var(--color-bg-subtle)',
                  border: '1px solid var(--color-status-degraded)',
                  borderRadius: '6px',
                  color: 'var(--color-status-degraded)',
                  fontSize: '0.75rem',
                }}
              >
                읽기 전용 복구 계획 (repairPerformed: false): 이 라우트는 바이트 전송이나 복구 실행을 수행하지 않습니다. 관측 시각: {repairPlanData.observedAt}
              </div>

              <div
                data-testid="repair-plan-summary"
                style={{
                  display: 'flex',
                  flexWrap: 'wrap',
                  gap: '8px',
                  fontSize: '0.75rem',
                  color: 'var(--color-text-secondary)',
                }}
              >
                <span>전체 위치: {repairPlanData.locations}</span>
                <span>정상: {repairPlanData.healthy}</span>
                <span>복제 부족: {repairPlanData.underReplicated}</span>
                <span>위험: {repairPlanData.atRisk}</span>
                <span>사본 기록 없음: {repairPlanData.unreplicated}</span>
                <span>목표 계수: {repairPlanData.replicaFactor}</span>
                {repairPlanData.truncated && <span>(결과 일부 생략됨 · truncated: true)</span>}
              </div>

              <p data-testid="repair-plan-basis" style={{ margin: 0, fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
                이 수는 저장된 기록을 집계한 값이며, 지금 파일을 검사한 결과가 아닙니다 (Counts of stored records, not a check of the files).
              </p>
              {repairPlanData.unreplicated > 0 && (
                <p role="status" data-testid="repair-plan-no-records-notice" style={{ margin: 0, fontSize: '0.75rem', color: 'var(--color-text-secondary)' }}>
                  위치 {repairPlanData.unreplicated}건에는 등록된 사본 기록이 없습니다. 실제 사본이 없다는 뜻은 아닙니다 (No replica records; this does not mean that no copy exists).
                </p>
              )}

              {repairPlanData.items.length === 0 ? (
                <div
                  role="status"
                  data-testid="repair-plan-empty"
                  style={{
                    padding: '10px 12px',
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: `1px solid ${repairPlanMet ? 'var(--color-status-online)' : 'var(--color-status-unknown)'}`,
                    borderRadius: '6px',
                    color: repairPlanMet ? 'var(--color-status-online)' : 'var(--color-status-unknown)',
                    fontSize: '0.8125rem',
                  }}
                >
                  {repairPlanMet
                    ? '기록상 모든 위치가 목표 복제 계수를 충족합니다 (All recorded locations meet the target · repairPerformed: false).'
                    : repairPlanData.locations === 0
                    ? '확인할 위치가 등록되지 않았습니다 (No locations registered · repairPerformed: false).'
                    : '목표에 못 미친 위치가 있지만 목록을 받지 못했습니다 (Locations below the target were not listed · repairPerformed: false).'}
                </div>
              ) : (
                <div style={{ overflowX: 'auto', maxWidth: '100%' }}>
                  <table
                    data-testid="replica-repair-plan-table"
                    style={{
                      width: '100%',
                      borderCollapse: 'collapse',
                      fontSize: '0.75rem',
                      textAlign: 'left',
                    }}
                  >
                    <thead>
                      <tr
                        style={{
                          borderBottom: '1px solid var(--color-border-strong)',
                          color: 'var(--color-text-secondary)',
                        }}
                      >
                        <th style={{ padding: '6px 8px' }}>위치 ID</th>
                        <th style={{ padding: '6px 8px' }}>분류</th>
                        <th style={{ padding: '6px 8px' }}>준비 / 목표 (부족)</th>
                        <th style={{ padding: '6px 8px' }}>복제 소스 노드</th>
                        <th style={{ padding: '6px 8px' }}>비정상 사본</th>
                      </tr>
                    </thead>
                    <tbody>
                      {repairPlanData.items.map((item) => {
                        const badge = getRepairClassBadge(item.classification);
                        const unusableSummary = item.unusable
                          ? Object.entries(item.unusable)
                              .map(([k, v]) => `${k}:${v}`)
                              .join(', ')
                          : '-';
                        return (
                          <tr
                            key={item.locationId}
                            data-testid={`repair-plan-row-${item.locationId}`}
                            style={{ borderBottom: '1px solid var(--color-border-strong)' }}
                          >
                            <td style={{ padding: '6px 8px', fontFamily: 'monospace' }}>
                              {item.locationId}
                            </td>
                            <td style={{ padding: '6px 8px' }}>
                              <span
                                style={{
                                  padding: '2px 6px',
                                  borderRadius: '4px',
                                  backgroundColor: 'var(--color-bg-subtle)',
                                  border: `1px solid ${badge.border}`,
                                  color: badge.color,
                                  fontWeight: 600,
                                }}
                              >
                                {badge.label}
                              </span>
                            </td>
                            <td style={{ padding: '6px 8px' }}>
                              {item.ready} / {item.desired} (부족 {item.deficit})
                            </td>
                            <td style={{ padding: '6px 8px', fontFamily: 'monospace' }}>
                              {item.sourceNodes && item.sourceNodes.length > 0
                                ? item.sourceNodes.map((id) => nodeHostById.get(id) ?? id).join(', ')
                                : item.classification === 'unreplicated' ? '기록 없음' : '생존 소스 노드 없음'}
                            </td>
                            <td style={{ padding: '6px 8px', fontFamily: 'monospace' }}>
                              {unusableSummary || '-'}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* =================================================================== */}
      {/* TAB 3: VF-CL-03 Model Import / Register / Verify / Pin / Release    */}
      {/* =================================================================== */}
      {activeTab === 'registry' && (
        <div
          role="tabpanel"
          data-testid="workbench-panel-registry"
          style={{ display: 'flex', flexDirection: 'column', gap: '14px', minWidth: 0 }}
        >
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px' }}>
            <label style={fieldLabelStyle}>
              등록 대상 모델 ID
              <input
                data-testid="vf-cl-03-model-id-input"
                value={regModelId}
                maxLength={30}
                placeholder="mdl_..."
                onChange={(e) => {
                  const val = e.target.value;
                  regModelDirtyRef.current = val.trim().length > 0;
                  setRegModelId(val);
                  resetRegistryReceiptsForTargetChange();
                }}
                style={inputStyle}
              />
            </label>
            <label style={fieldLabelStyle}>
              대상 버전
              <input
                data-testid="vf-cl-03-version-input"
                value={regVersion}
                maxLength={64}
                placeholder="1.0.0"
                onChange={(e) => {
                  const val = e.target.value;
                  regVersionDirtyRef.current = val.trim().length > 0;
                  setRegVersion(val);
                  resetRegistryReceiptsForTargetChange();
                }}
                style={inputStyle}
              />
            </label>
          </div>

          {registryError && (
            <div
              role="alert"
              data-testid="registry-workflow-error"
              style={{
                padding: '10px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-offline)',
                borderRadius: '6px',
                color: 'var(--color-status-offline)',
                fontSize: '0.8125rem',
              }}
            >
              {registryError}
            </div>
          )}

          {registryNotice && (
            <div
              role="status"
              data-testid="registry-workflow-notice"
              style={{
                padding: '10px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-online)',
                borderRadius: '6px',
                color: 'var(--color-status-online)',
                fontSize: '0.8125rem',
              }}
            >
              {registryNotice}
            </div>
          )}

          {/* Step A: Import & Register Draft */}
          <form
            onSubmit={(e) => void handleRegisterModelVersion(e)}
            style={{
              padding: '12px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-strong)',
              borderRadius: '6px',
              display: 'flex',
              flexDirection: 'column',
              gap: '10px',
            }}
          >
            <strong style={{ fontSize: '0.8125rem', color: 'var(--color-text-primary)' }}>
              1단계 · 가중치 해시 계산 및 초안 버전 등록 (POST /versions)
            </strong>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px', alignItems: 'flex-end' }}>
              <label style={fieldLabelStyle}>
                로컬 가중치 파일 (원시 바이트 SHA-256 계산)
                <input
                  type="file"
                  data-testid="register-weight-file-input"
                  onChange={(e) => void handleWeightFileSelected(e)}
                  style={inputStyle}
                />
              </label>
              {regFileName && (
                <span
                  data-testid="register-file-summary"
                  style={{ fontSize: '0.75rem', color: 'var(--color-text-secondary)' }}
                >
                  선택됨: {regFileName} ({regHashing ? '해시 계산 중…' : `${regByteSize} bytes`})
                </span>
              )}
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px' }}>
              <label style={{ ...fieldLabelStyle, flex: '2 1 260px' }}>
                콘텐츠 SHA-256 (64자 소문자 16진수)
                <input
                  data-testid="register-sha256-input"
                  value={regSha256}
                  maxLength={64}
                  placeholder="64자 소문자 16진수"
                  onChange={(e) => {
                    setRegSha256(e.target.value);
                    pendingRegKeyRef.current = null;
                    committedRegFingerprintRef.current = null;
                  }}
                  style={inputStyle}
                />
              </label>
              <label style={fieldLabelStyle}>
                바이트 크기 (byteSize)
                <input
                  data-testid="register-bytesize-input"
                  type="number"
                  min={0}
                  value={regByteSize}
                  placeholder="0"
                  onChange={(e) => {
                    setRegByteSize(e.target.value);
                    pendingRegKeyRef.current = null;
                    committedRegFingerprintRef.current = null;
                  }}
                  style={inputStyle}
                />
              </label>
              <label style={fieldLabelStyle}>
                생성 Run ID (선택 · producedByRunId)
                <input
                  data-testid="register-run-id-input"
                  value={regProducedByRunId}
                  maxLength={30}
                  placeholder="run_..."
                  onChange={(e) => {
                    setRegProducedByRunId(e.target.value);
                    pendingRegKeyRef.current = null;
                    committedRegFingerprintRef.current = null;
                  }}
                  style={inputStyle}
                />
              </label>
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center' }}>
              <button
                type="submit"
                data-testid="register-model-version-btn"
                disabled={registryBusy !== null || regHashing}
                style={primaryBtnStyle}
              >
                {registryBusy === 'register' ? '초안 등록 중…' : '초안 버전 등록'}
              </button>
              {registeredVersion &&
                registeredVersion.modelId === regModelId.trim() &&
                registeredVersion.version === regVersion.trim() && (
                  <span
                    data-testid="registered-version-receipt"
                    style={{ fontSize: '0.75rem', fontFamily: 'monospace', color: 'var(--color-text-primary)' }}
                  >
                    {registeredVersion.modelId}@{registeredVersion.version} · {registeredVersion.modelVersionId} · stage={registeredVersion.stage} · {registeredVersion.uri}
                  </span>
                )}
            </div>
          </form>

          {/* Step B: Verify Measurement */}
          <div
            style={{
              padding: '12px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-strong)',
              borderRadius: '6px',
              display: 'flex',
              flexDirection: 'column',
              gap: '8px',
            }}
          >
            <strong style={{ fontSize: '0.8125rem', color: 'var(--color-text-primary)' }}>
              2단계 · 커널 계측 검증 적용 (POST /verify) — 이번 판 미지원
            </strong>
            <p role="note" data-testid="node-verification-unsupported">
              이번 판에서는 노드 측정 검증을 지원하지 않습니다. 여기에 넣을 측정 ID를 만드는 기능이 없으니 이 단계는 건너뛰세요.
              저장소 실측과 확정은 그대로 쓸 수 있습니다.
            </p>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px', alignItems: 'flex-end' }}>
              <label style={fieldLabelStyle}>
                커널 계측 ID (mvm_...)
                <input
                  data-testid="verify-measurement-id-input"
                  value={verifyMeasurementId}
                  maxLength={30}
                  placeholder="mvm_..."
                  onChange={(e) => {
                    setVerifyMeasurementId(e.target.value);
                    pendingVerifyKeyRef.current = null;
                    committedVerifyFingerprintRef.current = null;
                  }}
                  style={inputStyle}
                />
              </label>
              <button
                type="button"
                data-testid="verify-model-btn"
                disabled={registryBusy !== null}
                onClick={() => void handleVerifyModelVersion()}
                style={secondaryBtnStyle}
              >
                {registryBusy === 'verify' ? '검증 적용 중…' : '계측 검증 적용'}
              </button>
            </div>
            {verifiedVersion &&
              verifiedVersion.modelId === regModelId.trim() &&
              verifiedVersion.version === regVersion.trim() && (
                <span
                  data-testid="verified-version-receipt"
                  style={{ fontSize: '0.75rem', fontFamily: 'monospace', color: 'var(--color-text-primary)' }}
                >
                  {verifiedVersion.modelId}@{verifiedVersion.version} · verifiedAt={verifiedVersion.verifiedAt} · measurement={verifiedVersion.verifiedMeasurementId} · newlyVerified={String(verifiedVersion.newlyVerified)}
                </span>
              )}
          </div>

          {/* Step C: Retention Pin */}
          <div
            style={{
              padding: '12px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-strong)',
              borderRadius: '6px',
              display: 'flex',
              flexDirection: 'column',
              gap: '8px',
            }}
          >
            <strong style={{ fontSize: '0.8125rem', color: 'var(--color-text-primary)' }}>
              3단계 · 보존 핀 연장 (POST /retention-pin)
            </strong>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px', alignItems: 'flex-end' }}>
              <label style={fieldLabelStyle}>
                보존 만료 시각 (ISO 8601 오프셋 필수)
                <input
                  data-testid="pin-until-input"
                  value={pinUntil}
                  onChange={(e) => {
                    setPinUntil(e.target.value);
                    pendingPinKeyRef.current = null;
                    committedPinFingerprintRef.current = null;
                  }}
                  style={inputStyle}
                />
              </label>
              <button
                type="button"
                data-testid="pin-model-btn"
                disabled={registryBusy !== null}
                onClick={() => void handleExtendRetentionPin()}
                style={secondaryBtnStyle}
              >
                {registryBusy === 'pin' ? '핀 연장 중…' : '보존 핀 연장'}
              </button>
            </div>
            {pinnedVersion &&
              pinnedVersion.modelId === regModelId.trim() &&
              pinnedVersion.version === regVersion.trim() && (
                <span
                  data-testid="pinned-version-receipt"
                  style={{ fontSize: '0.75rem', fontFamily: 'monospace', color: 'var(--color-text-primary)' }}
                >
                  {pinnedVersion.modelId}@{pinnedVersion.version} · pinnedUntil={pinnedVersion.retentionPinnedUntil} · extended={String(pinnedVersion.extended)}
                </span>
              )}
          </div>

          {/* Step D: Release */}
          <div
            style={{
              padding: '12px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-strong)',
              borderRadius: '6px',
              display: 'flex',
              flexDirection: 'column',
              gap: '8px',
            }}
          >
            <strong style={{ fontSize: '0.8125rem', color: 'var(--color-text-primary)' }}>
              4단계 · 모델 릴리스 승격 (POST /release)
            </strong>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px', alignItems: 'flex-end' }}>
              <label style={fieldLabelStyle}>
                라이선스 정책 (licensePolicy)
                <input
                  data-testid="release-license-input"
                  value={releaseLicensePolicy}
                  maxLength={200}
                  onChange={(e) => {
                    setReleaseLicensePolicy(e.target.value);
                    pendingReleaseKeyRef.current = null;
                    committedReleaseFingerprintRef.current = null;
                  }}
                  style={inputStyle}
                />
              </label>
              <label style={fieldLabelStyle}>
                분류 등급 (classification)
                <select
                  data-testid="release-classification-select"
                  value={releaseClassification}
                  onChange={(e) => {
                    setReleaseClassification(e.target.value as 'public' | 'internal' | 'restricted');
                    pendingReleaseKeyRef.current = null;
                    committedReleaseFingerprintRef.current = null;
                  }}
                  style={inputStyle}
                >
                  <option value="public">public</option>
                  <option value="internal">internal</option>
                  <option value="restricted">restricted</option>
                </select>
              </label>
              <button
                type="button"
                data-testid="release-model-btn"
                disabled={registryBusy !== null}
                onClick={() => void handleReleaseModelVersion()}
                style={primaryBtnStyle}
              >
                {registryBusy === 'release' ? '릴리스 승격 중…' : '릴리스 승격'}
              </button>
            </div>
            {releasedVersion &&
              releasedVersion.modelId === regModelId.trim() &&
              releasedVersion.version === regVersion.trim() && (
                <span
                  data-testid="released-version-receipt"
                  style={{ fontSize: '0.75rem', fontFamily: 'monospace', color: 'var(--color-text-primary)' }}
                >
                  {releasedVersion.modelId}@{releasedVersion.version} · {releasedVersion.modelVersionId} · stage={releasedVersion.stage} · sha256={releasedVersion.contentSha256.slice(0, 12)}…
                </span>
              )}
          </div>
        </div>
      )}

      {/* =================================================================== */}
      {/* TAB 4: Run Journey — Model Retry Preparation                        */}
      {/* =================================================================== */}
      {activeTab === 'run-retry' && (
        <form
          role="tabpanel"
          data-testid="workbench-panel-run-retry"
          onSubmit={(e) => void handlePrepareModelRetry(e)}
          style={{ display: 'flex', flexDirection: 'column', gap: '12px', minWidth: 0 }}
        >
          <p style={{ margin: 0, fontSize: '0.75rem', color: 'var(--color-text-secondary)' }}>
            실패 종단 상태의 모델 Run에 대해 새 자식 실행 계획을 준비합니다 (POST /v1/projects/{'{project}'}/runs/{'{parent}'}/model-retries).
          </p>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px' }}>
            <label style={fieldLabelStyle}>
              부모 실패 실행 ID (parentRunId)
              <input
                data-testid="retry-parent-run-input"
                value={retryParentRunId}
                maxLength={30}
                placeholder="run_..."
                onChange={(e) => {
                  const val = e.target.value;
                  retryParentRunDirtyRef.current = val.trim().length > 0;
                  setRetryParentRunId(val);
                  pendingRetryKeyRef.current = null;
                  committedRetryFingerprintRef.current = null;
                }}
                style={inputStyle}
              />
            </label>
            <label style={fieldLabelStyle}>
              정책 버전 (policyVersion)
              <input
                data-testid="retry-policy-version-input"
                value={retryPolicyVersion}
                maxLength={200}
                onChange={(e) => {
                  setRetryPolicyVersion(e.target.value);
                  pendingRetryKeyRef.current = null;
                  committedRetryFingerprintRef.current = null;
                }}
                style={inputStyle}
              />
            </label>
            <label style={fieldLabelStyle}>
              CPU (millis)
              <input
                data-testid="retry-cpu-input"
                type="number"
                min={1}
                value={retryCpuMillis}
                onChange={(e) => {
                  setRetryCpuMillis(e.target.value);
                  pendingRetryKeyRef.current = null;
                  committedRetryFingerprintRef.current = null;
                }}
                style={inputStyle}
              />
            </label>
            <label style={fieldLabelStyle}>
              메모리 (bytes)
              <input
                data-testid="retry-memory-input"
                type="number"
                min={1}
                value={retryMemoryBytes}
                onChange={(e) => {
                  setRetryMemoryBytes(e.target.value);
                  pendingRetryKeyRef.current = null;
                  committedRetryFingerprintRef.current = null;
                }}
                style={inputStyle}
              />
            </label>
            <label style={fieldLabelStyle}>
              GPU 개수 (gpuCount)
              <input
                data-testid="retry-gpu-input"
                type="number"
                min={0}
                value={retryGpuCount}
                onChange={(e) => {
                  setRetryGpuCount(e.target.value);
                  pendingRetryKeyRef.current = null;
                  committedRetryFingerprintRef.current = null;
                }}
                style={inputStyle}
              />
            </label>
            <label style={fieldLabelStyle}>
              최소 VRAM (bytes)
              <input
                data-testid="retry-vram-input"
                type="number"
                min={0}
                value={retryMinVramBytes}
                onChange={(e) => {
                  setRetryMinVramBytes(e.target.value);
                  pendingRetryKeyRef.current = null;
                  committedRetryFingerprintRef.current = null;
                }}
                style={inputStyle}
              />
            </label>
            <label style={fieldLabelStyle}>
              필요 저장 용량 (requiredBytes)
              <input
                data-testid="retry-required-bytes-input"
                type="number"
                min={0}
                value={retryRequiredBytes}
                onChange={(e) => {
                  setRetryRequiredBytes(e.target.value);
                  pendingRetryKeyRef.current = null;
                  committedRetryFingerprintRef.current = null;
                }}
                style={inputStyle}
              />
            </label>
            <label style={fieldLabelStyle}>
              최대 호스트 부하 (0~1)
              <input
                data-testid="retry-max-load-input"
                type="number"
                min={0}
                max={1}
                step="any"
                value={retryMaxHostLoad}
                onChange={(e) => {
                  setRetryMaxHostLoad(e.target.value);
                  pendingRetryKeyRef.current = null;
                  committedRetryFingerprintRef.current = null;
                }}
                style={inputStyle}
              />
            </label>
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center' }}>
            <button
              type="submit"
              data-testid="prepare-model-retry-btn"
              disabled={retryLoading || !projectId.trim() || !retryParentRunId.trim()}
              style={primaryBtnStyle}
            >
              {retryLoading ? '재시도 실행 계획 준비 중…' : '재시도 실행 계획 준비'}
            </button>
          </div>

          {retryError && (
            <div
              role="alert"
              data-testid="model-retry-error"
              style={{
                padding: '10px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-offline)',
                borderRadius: '6px',
                color: 'var(--color-status-offline)',
                fontSize: '0.8125rem',
              }}
            >
              {retryError}
            </div>
          )}

          {retryNotice && (
            <div
              role="status"
              data-testid="model-retry-notice"
              style={{
                padding: '10px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-status-online)',
                borderRadius: '6px',
                color: 'var(--color-status-online)',
                fontSize: '0.8125rem',
              }}
            >
              {retryNotice}
            </div>
          )}

          {retryResult && (
            <div
              data-testid="model-retry-result"
              style={{
                padding: '10px 12px',
                backgroundColor: 'var(--color-bg-subtle)',
                border: '1px solid var(--color-border-strong)',
                borderRadius: '6px',
                display: 'flex',
                flexDirection: 'column',
                gap: '4px',
                fontSize: '0.75rem',
                fontFamily: 'monospace',
                color: 'var(--color-text-primary)',
              }}
            >
              <span>
                childRunId={retryResult.run.runId} · state={retryResult.run.state} · generation={retryResult.generation}
              </span>
              <span>
                parentRunId={retryResult.parentRunId} · rootRunId={retryResult.rootRunId}
              </span>
              <span>
                nodeId={retryResult.placement.nodeId} · leases={retryResult.placement.leases.length} · policy={retryResult.placement.policyVersion}
              </span>
              <span
                data-testid="model-retry-approval-gate-notice"
                style={{ color: 'var(--color-status-degraded)', fontFamily: 'inherit' }}
              >
                requiresFrozenInputAndApproval: true — 새 실행 계획만 예약되었으며, 동결 입력 및 승인 없이 자동 실행되지 않습니다.
              </span>
            </div>
          )}
        </form>
      )}
    </section>
  );
};
