import React, { useState, useMemo, useCallback, useEffect, useRef } from 'react';
import { InvFileItem, InvReplicaLocation, InvNamespace } from '@/contracts/virtualFabric';
import { NodeItem } from '@/contracts/types';
import { fetchWorkspaceEditView, mapWorkspaceFilesToInvItems } from '@/shared/api/workspaceEditObservation';
import {
  fabricObservation as api,
  replicaStates,
  extractInvUriVersion,
  formatStorageProblemMessage,
  type Location,
  type ProjectDataLocation,
  type ProjectLocationKind,
  type ReplicaObservation,
} from '@/shared/api/fabricObservation';
import { InvCatalogueUploadPanel } from './InvCatalogueUploadPanel';
import { InvUserFilesPanel, StorageOriginBadge, UserFileRow } from './InvUserFilesPanel';
import { isUserFileUri, resolveUserFile, userFileProblem, type UserFile } from '@/shared/api/userFiles';

export interface InvFileExplorerProps {
  projectId?: string;
  runId?: string;
  checkoutId?: string;
  initialUri?: string;
  initialNamespace?: InvNamespace;
  initialFiles?: InvFileItem[];
  clusterNodes?: NodeItem[];
  onOpenFile?: (file: InvFileItem) => void;
  onVerifyIntegrity?: (file: InvFileItem) => Promise<{ calculatedHash: string; matches: boolean }>;
  onRepairReplicas?: (
    fileUri: string,
    targetNodeId: string
  ) => Promise<{ success: boolean; repairedReplicas: InvReplicaLocation[]; message?: string }>;
  initialRepairError?: string;
}

import { calculateSha256 } from '@/shared/utils/crypto';
export { calculateSha256 };

export const InvFileExplorer: React.FC<InvFileExplorerProps> = ({
  projectId,
  runId,
  checkoutId,
  initialUri = 'inv://models',
  initialNamespace = 'models',
  initialFiles = [],
  clusterNodes = [],
  initialRepairError,
  onOpenFile,
  onVerifyIntegrity,
  onRepairReplicas,
}) => {
  const [currentUri, setCurrentUri] = useState<string>(initialUri);
  const [activeNamespace, setActiveNamespace] = useState<InvNamespace>(initialNamespace);
  const [files, setFiles] = useState<InvFileItem[]>(initialFiles);
  const [selectedFile, setSelectedFile] = useState<InvFileItem | null>(initialFiles[0] || null);
  const [targetNodeId, setTargetNodeId] = useState<string>('');
  const [checkoutLoading, setCheckoutLoading] = useState(false);
  const [checkoutError, setCheckoutError] = useState<string | null>(null);
  const [inputCheckoutId, setInputCheckoutId] = useState<string>(checkoutId || '');

  // Canonical live storage catalogue state (fabricObservation)
  const [items, setItems] = useState<Location[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [kindFilter, setKindFilter] = useState<'all' | ProjectLocationKind>('all');
  const [uri, setUri] = useState('');
  const [detail, setDetail] = useState<{
    location: Location;
    observation: ReplicaObservation | null;
    replicaError: string | null;
  } | null>(null);
  const [foundUserFile, setFoundUserFile] = useState<UserFile | null>(null);
  const [replicaRetrying, setReplicaRetrying] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [catalogueSyncedSeq, setCatalogueSyncedSeq] = useState(0);
  const request = useRef<AbortController | null>(null);
  const scopedProjectId = projectId?.trim() || '';

  const begin = useCallback(() => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError('');
    return controller;
  }, []);

  const fetchCataloguePage = useCallback(
    (nextCursor: string | undefined, signal: AbortSignal) => {
      if (scopedProjectId) {
        return api.projectLocations(
          scopedProjectId,
          { kind: kindFilter === 'all' ? undefined : kindFilter, cursor: nextCursor },
          signal
        );
      }
      return api.locations(nextCursor, signal);
    },
    [scopedProjectId, kindFilter]
  );

  useEffect(() => {
    const controller = begin();
    setItems([]);
    setCursor(null);
    setDetail(null);
    setFoundUserFile(null);
    fetchCataloguePage(undefined, controller.signal)
      .then((page) => {
        if (!controller.signal.aborted) {
          setItems(page.items);
          setCursor(page.nextCursor);
          setCatalogueSyncedSeq((n) => n + 1);
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setError(
            `저장소 조회에 실패했습니다. (${formatStorageProblemMessage(
              err,
              '로그인과 권한을 확인하세요.'
            )})`
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => {
      controller.abort();
      request.current?.abort();
    };
  }, [refresh, begin, fetchCataloguePage]);

  const fetchReplicaStatusForLocation = useCallback(
    (location: Location, signal?: AbortSignal) => {
      if (scopedProjectId) {
        return api.projectReplicas(scopedProjectId, location as ProjectDataLocation, signal);
      }
      return api.replicas(location, signal);
    },
    [scopedProjectId]
  );

  const open = useCallback(
    async (value: string) => {
      const trimmed = value.trim();
      if (!trimmed) return;
      const controller = begin();
      setUri(trimmed);
      setDetail(null);
      setFoundUserFile(null);
      if (scopedProjectId && isUserFileUri(trimmed)) {
        try {
          const found = await resolveUserFile(scopedProjectId, trimmed, controller.signal);
          if (!controller.signal.aborted) setFoundUserFile(found);
        } catch (err) {
          if (!controller.signal.aborted) setError(`파일을 조회할 수 없습니다. (${userFileProblem(err)})`);
        } finally {
          if (!controller.signal.aborted) setLoading(false);
        }
        return;
      }
      let resolvedLocation: Location;
      try {
        resolvedLocation = scopedProjectId
          ? await api.resolveProjectLocation(scopedProjectId, trimmed, controller.signal)
          : await api.resolve(trimmed, controller.signal);
      } catch (err) {
        if (!controller.signal.aborted) {
          setError(
            `파일을 조회할 수 없습니다. (${formatStorageProblemMessage(
              err,
              'URI와 접근 권한을 확인하세요.'
            )})`
          );
          setLoading(false);
        }
        return;
      }

      if (controller.signal.aborted) return;

      // Partial-failure resilience: preserve resolved location metadata even if replica-status fails
      try {
        const observation = await fetchReplicaStatusForLocation(
          resolvedLocation,
          controller.signal
        );
        if (!controller.signal.aborted) {
          setDetail({ location: resolvedLocation, observation, replicaError: null });
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setDetail({
            location: resolvedLocation,
            observation: null,
            replicaError: formatStorageProblemMessage(
              err,
              '복제본 상태 조회에 실패했습니다. 메타데이터는 유지되나 복제본 기록은 미확인 상태입니다.'
            ),
          });
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    },
    [begin, scopedProjectId, fetchReplicaStatusForLocation]
  );

  const retryReplicaObservation = useCallback(async () => {
    if (!detail?.location) return;
    const targetLocation = detail.location;
    setReplicaRetrying(true);
    try {
      const observation = await fetchReplicaStatusForLocation(targetLocation);
      setDetail((prev) =>
        prev && prev.location.locationId === targetLocation.locationId
          ? { location: prev.location, observation, replicaError: null }
          : prev
      );
    } catch (err) {
      setDetail((prev) =>
        prev && prev.location.locationId === targetLocation.locationId
          ? {
              location: prev.location,
              observation: null,
              replicaError: formatStorageProblemMessage(
                err,
                '복제본 상태 재조회에 실패했습니다.'
              ),
            }
          : prev
      );
    } finally {
      setReplicaRetrying(false);
    }
  }, [detail, fetchReplicaStatusForLocation]);

  const refreshCatalogueAfterCommit = useCallback(
    async (created: ProjectDataLocation): Promise<{ refreshError?: string }> => {
      try {
        const page = await api.projectLocations(scopedProjectId, {
          kind: kindFilter === 'all' ? undefined : kindFilter,
        });
        const merged = page.items.some((item) => item.locationId === created.locationId)
          ? page.items
          : [created, ...page.items];
        setItems(merged);
        setCursor(page.nextCursor);
        setError('');
        setCatalogueSyncedSeq((n) => n + 1);
        return {};
      } catch (err) {
        return {
          refreshError: formatStorageProblemMessage(
            err,
            '등록 후 저장소 목록 새로고침에 실패했습니다.'
          ),
        };
      }
    },
    [scopedProjectId, kindFilter]
  );

  const handleCatalogued = useCallback(
    async (created: ProjectDataLocation): Promise<{ refreshError?: string }> => {
      // Immediately retain the confirmed 201 location in the visible list even if refresh fails
      setItems((prev) => [created, ...prev.filter((item) => item.locationId !== created.locationId)]);
      setUri(created.uri);
      setError('');

      const refreshOutcome = await refreshCatalogueAfterCommit(created);

      // Also attempt replica observation without discarding the newly created location on partial failure
      try {
        const observation = await api.projectReplicas(scopedProjectId, created);
        setDetail({ location: created, observation, replicaError: null });
      } catch (err) {
        setDetail({
          location: created,
          observation: null,
          replicaError: formatStorageProblemMessage(
            err,
            '신규 등록 항목의 복제본 상태를 아직 조회하지 못했습니다.'
          ),
        });
      }

      return refreshOutcome;
    },
    [scopedProjectId, refreshCatalogueAfterCommit]
  );

  const more = useCallback(async () => {
    if (!cursor) return;
    const controller = begin();
    try {
      const page = await fetchCataloguePage(cursor, controller.signal);
      if (!controller.signal.aborted) {
        setItems((prev) => [...prev, ...page.items]);
        setCursor(page.nextCursor);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(
          `다음 목록 조회에 실패했습니다. (${formatStorageProblemMessage(err, '다시 시도하세요.')})`
        );
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [begin, cursor, fetchCataloguePage]);

  const loadCheckoutFiles = useCallback(async (pId: string, rId: string, cId: string) => {
    setCheckoutLoading(true);
    setCheckoutError(null);
    try {
      const view = await fetchWorkspaceEditView(pId, rId, cId);
      const invFiles = mapWorkspaceFilesToInvItems(view);
      setFiles((prev) => {
        const nonWorkspace = prev.filter((f) => f.namespace !== 'workspaces');
        return [...nonWorkspace, ...invFiles];
      });
      if (invFiles.length > 0) {
        setSelectedFile(invFiles[0]);
        setCurrentUri(invFiles[0].uri);
        setActiveNamespace('workspaces');
      }
    } catch (err: any) {
      setCheckoutError(err?.message || '체크아웃 파일 조회 실패');
    } finally {
      setCheckoutLoading(false);
    }
  }, []);

  useEffect(() => {
    if (checkoutId) {
      setInputCheckoutId(checkoutId);
    }
  }, [checkoutId]);

  useEffect(() => {
    if (projectId && runId && checkoutId) {
      loadCheckoutFiles(projectId, runId, checkoutId);
    }
  }, [projectId, runId, checkoutId, loadCheckoutFiles]);

  const handleLoadCheckout = useCallback(() => {
    const cid = inputCheckoutId.trim();
    if (!projectId?.trim() || !runId?.trim() || !cid) return;
    loadCheckoutFiles(projectId.trim(), runId.trim(), cid);
  }, [projectId, runId, inputCheckoutId, loadCheckoutFiles]);

  // ---------------------------------------------------------------------------
  // Integrity Verification State (Strict Tri-State: unverified | verified | mismatch | error)
  // ---------------------------------------------------------------------------
  const [integrityState, setIntegrityState] = useState<{
    status: 'unverified' | 'verifying' | 'verified' | 'mismatch' | 'error';
    expectedHash: string | null;
    calculatedHash: string | null;
    lastVerifiedAt: string | null;
    integrityError: string | null;
  }>({
    status: 'unverified',
    expectedHash: initialFiles[0]?.contentHash || null,
    calculatedHash: null,
    lastVerifiedAt: null,
    integrityError: null,
  });

  // ---------------------------------------------------------------------------
  // Replica Repair State
  // ---------------------------------------------------------------------------
  const [repairState, setRepairState] = useState<{
    isRepairing: boolean;
    repairMessage: string | null;
    repairError: string | null;
  }>({
    isRepairing: false,
    repairMessage: null,
    repairError: initialRepairError || null,
  });

  const formatBytes = (bytes: number | null | undefined) => {
    if (bytes === null || bytes === undefined) return '0 B';
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
  };

  // Filter files by current namespace / URI
  const filteredFiles = useMemo(() => {
    return files.filter((f) => {
      const fileNs = f.namespace || (f.uri?.startsWith('inv://') ? (f.uri.replace('inv://', '').split('/')[0] as InvNamespace) : undefined);
      if (activeNamespace && fileNs && fileNs !== activeNamespace) return false;
      if (currentUri && currentUri !== `inv://${activeNamespace}`) {
        return f.uri.startsWith(currentUri) || f.uri === currentUri;
      }
      return true;
    });
  }, [files, activeNamespace, currentUri]);

  // Select file handler
  const handleSelectFile = useCallback((file: InvFileItem) => {
    setSelectedFile(file);
    setCurrentUri(file.uri);
    setIntegrityState({
      status: 'unverified',
      expectedHash: file.contentHash,
      calculatedHash: null,
      lastVerifiedAt: null,
      integrityError: null,
    });
    setRepairState({
      isRepairing: false,
      repairMessage: null,
      repairError: null,
    });
  }, []);

  // Namespace navigation
  const navigateToNamespace = (ns: InvNamespace) => {
    setActiveNamespace(ns);
    const newUri = `inv://${ns}`;
    setCurrentUri(newUri);
    const matching = files.find((f) => f.namespace === ns);
    if (matching) {
      handleSelectFile(matching);
    } else {
      setSelectedFile(null);
    }
  };

  const handleAddressSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const parts = currentUri.replace('inv://', '').split('/');
    const ns = parts[0] as InvNamespace;
    if (['workspaces', 'models', 'datasets', 'artifacts'].includes(ns)) {
      setActiveNamespace(ns);
    }
    const matched = files.find((f) => f.uri === currentUri);
    if (matched) {
      handleSelectFile(matched);
    }
  };

  // ---------------------------------------------------------------------------
  // Requirement 1 & 2: Actual Hash Comparison & Strict Tri-State Verification
  // ---------------------------------------------------------------------------
  const handleVerifyIntegrity = async () => {
    if (!selectedFile) return;

    setIntegrityState((prev) => ({
      ...prev,
      status: 'verifying',
      integrityError: null,
    }));

    try {
      // Decode failure blocks verification: cannot verify un-decoded base64 bytes as file content
      if (selectedFile.decodeError) {
        setIntegrityState({
          status: 'error',
          expectedHash: selectedFile.contentHash,
          calculatedHash: null,
          lastVerifiedAt: null,
          integrityError: `본문 Base64 디코딩 실패로 무결성을 검증할 수 없습니다: ${selectedFile.decodeError}`,
        });
        return;
      }

      // Missing expected checksum is strictly UNVERIFIED, never VERIFIED
      if (!selectedFile.contentHash || selectedFile.contentHash.trim() === '') {
        setIntegrityState({
          status: 'unverified',
          expectedHash: null,
          calculatedHash: null,
          lastVerifiedAt: null,
          integrityError: '카탈로그에 등록된 SHA-256 체크섬이 없습니다. (검증 불가)',
        });
        return;
      }

      let calculated = '';
      let isMatch = false;

      if (onVerifyIntegrity) {
        const res = await onVerifyIntegrity(selectedFile);
        calculated = res.calculatedHash;
        // Strict equality comparison
        isMatch = res.matches && calculated.toLowerCase() === selectedFile.contentHash.toLowerCase();
      } else if (typeof selectedFile.content === 'string') {
        if (selectedFile.source !== 'kernel-checkout') {
          // Honest refusal: cannot verify in-memory demo or unconnected data as real storage integrity
          setIntegrityState({
            status: 'unverified',
            expectedHash: selectedFile.contentHash,
            calculatedHash: null,
            lastVerifiedAt: null,
            integrityError: '데모/미연결 데이터: 실제 저장소 바이트(WorkspaceEditView)가 연결되지 않아 무결성을 검증할 수 없습니다. (미검증 유지) 👉 [사용자 조치 필요]: 상단 커널 체크아웃 바에서 유효한 체크아웃 ID를 로드하십시오.',
          });
          return;
        }
        // Genuine client-side SHA-256 computation over actual file bytes
        calculated = await calculateSha256(selectedFile.content);
        isMatch = calculated.toLowerCase() === selectedFile.contentHash.toLowerCase();
      } else {
        // Honest refusal: cannot verify without bytes or verification adapter
        setIntegrityState({
          status: 'unverified',
          expectedHash: selectedFile.contentHash,
          calculatedHash: null,
          lastVerifiedAt: null,
          integrityError: '파일 본문 바이트(content) 또는 검증 어댑터가 부재하여 무결성을 검증할 수 없습니다. 👉 [사용자 조치 필요]: 상단 커널 체크아웃 바에서 파일을 로드하거나 프로젝트/실행을 연결하십시오.',
        });
        return;
      }

      // Requirement 1 & 2: Mismatch must NEVER be marked verified
      if (isMatch) {
        setIntegrityState({
          status: 'verified',
          expectedHash: selectedFile.contentHash,
          calculatedHash: calculated,
          lastVerifiedAt: new Date().toISOString(),
          integrityError: null,
        });
      } else {
        setIntegrityState({
          status: 'mismatch',
          expectedHash: selectedFile.contentHash,
          calculatedHash: calculated,
          lastVerifiedAt: new Date().toISOString(),
          integrityError: null,
        });
      }
    } catch (err: any) {
      // Requirement 3: Fresh failure MUST wipe out previous verified state
      setIntegrityState({
        status: 'error',
        expectedHash: selectedFile.contentHash,
        calculatedHash: null,
        lastVerifiedAt: null,
        integrityError: err?.message || '무결성 검증 통신 오류가 발생했습니다.',
      });
    }
  };

  // ---------------------------------------------------------------------------
  // Requirement 4: Surviving Nodes & Replica Repair Guard
  // ---------------------------------------------------------------------------
  const healthyReplicasCount = useMemo(() => {
    if (!selectedFile) return 0;
    return selectedFile.replicas.filter((r) => r.status === 'healthy').length;
  }, [selectedFile]);

  const isDegraded = useMemo(() => {
    if (!selectedFile) return false;
    return healthyReplicasCount < selectedFile.requiredReplicas;
  }, [selectedFile, healthyReplicasCount]);

  // Surviving nodes = online, not observationOnly, schedulable, not already hosting a healthy replica
  const survivingNodes = useMemo(() => {
    if (!selectedFile) return [];
    return (clusterNodes || []).filter(
      (n) =>
        n.status === 'online' &&
        !n.observationOnly &&
        n.schedulable !== false &&
        !selectedFile.replicas.some((r) => r.nodeId === n.id && r.status === 'healthy')
    );
  }, [clusterNodes, selectedFile]);

  const handleRepairReplicas = async () => {
    if (!selectedFile) return;

    if (survivingNodes.length === 0) {
      setRepairState({
        isRepairing: false,
        repairMessage: null,
        repairError: '생존 가용 노드가 없어 복구를 진행할 수 없습니다.',
      });
      return;
    }

    setRepairState({
      isRepairing: true,
      repairMessage: null,
      repairError: null,
    });

    try {
      const targetId = targetNodeId || survivingNodes[0]?.id;
      if (!onRepairReplicas) {
        setRepairState({
          isRepairing: false,
          repairMessage: null,
          repairError: '서버에 온디맨드 복구 실행 API가 부재하여 복구를 수행할 수 없습니다. (복구 불가 / 미수행) ℹ️ [제품 기능 미제공]: 파일 복제본 온디맨드 복구 API는 현재 백엔드 커널 사양에 구현되어 있지 않습니다. 일시적 시스템 장애가 아니므로 재시도해도 복구되지 않으며, 향후 커널 복구 기능 지원 시 제공될 예정입니다.',
        });
        return;
      }

      const repairResult = await onRepairReplicas(selectedFile.uri, targetId);

      // Case A: Repair failed on server
      if (!repairResult.success) {
        setRepairState({
          isRepairing: false,
          repairMessage: null,
          repairError: repairResult.message || '복구 작업이 서버에서 거절되었습니다.',
        });
        return;
      }

      // Update state
      const newHealthyCount = repairResult.repairedReplicas.filter((r) => r.status === 'healthy').length;
      const updatedFile = {
        ...selectedFile,
        replicas: repairResult.repairedReplicas,
      };
      setSelectedFile(updatedFile);
      setFiles((prev) => prev.map((f) => (f.uri === selectedFile.uri ? updatedFile : f)));

      // Case B: Succeeded but STILL degraded
      if (newHealthyCount < updatedFile.requiredReplicas) {
        setRepairState({
          isRepairing: false,
          repairMessage: `⚠️ 복구 부분 완료: ${newHealthyCount}/${updatedFile.requiredReplicas} 복제본 (여전히 저하 상태)`,
          repairError: null,
        });
      } else {
        // Case C: Succeeded and fully restored
        setRepairState({
          isRepairing: false,
          repairMessage: `✔ 복제본 복구 완료 (${newHealthyCount}/${updatedFile.requiredReplicas} 정상)`,
          repairError: null,
        });
      }
    } catch (err: any) {
      setRepairState({
        isRepairing: false,
        repairMessage: null,
        repairError: err?.message || '복구 요청 중 네트워크 오류가 발생했습니다.',
      });
    }
  };

  return (
    <section
      data-testid="inv-file-explorer-root"
      style={{
        padding: '16px',
        backgroundColor: 'var(--color-bg-surface)',
        color: 'var(--color-text-primary)',
        display: 'flex',
        flexDirection: 'column',
        gap: '16px',
        minHeight: '100%',
        width: '100%',
        maxWidth: '100%',
        minWidth: 0,
        boxSizing: 'border-box',
        overflow: 'auto',
      }}
      aria-label="내 저장소"
    >
      {/* 1. Header & Title (Preserves existing heading for regression compatibility) */}
      <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '8px', minWidth: 0, maxWidth: '100%' }}>
        <div style={{ minWidth: 0, flex: '1 1 200px' }}>
          <h2 style={{ fontSize: '1.25rem', fontWeight: 700, margin: 0 }}>내 저장소</h2>
          <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', margin: '2px 0 0 0' }}>
            서버에 올린 파일과, 기여 폴더에 있는 파일의 등록된 위치를 함께 보여 줍니다.
          </p>
        </div>
        <button
          type="button"
          data-testid="inv-catalogue-refresh-btn"
          onClick={() => setRefresh((n) => n + 1)}
          style={{
            padding: '6px 12px',
            fontSize: '0.75rem',
            borderRadius: '6px',
            border: '1px solid var(--color-border-subtle)',
            backgroundColor: 'var(--color-bg-subtle)',
            color: 'var(--color-text-muted)',
            cursor: 'pointer',
            flexShrink: 0,
          }}
        >
          목록 새로고침
        </button>
      </div>

      {scopedProjectId && <InvUserFilesPanel key={scopedProjectId} projectId={scopedProjectId} />}

      {/* Canonical Storage Catalogue Query Form & Live Status */}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void open(uri);
        }}
        style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', minWidth: 0, maxWidth: '100%' }}
      >
        <label style={{ fontSize: '0.8125rem', display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px', flex: '1 1 200px', minWidth: 0, maxWidth: '100%' }}>
          <span style={{ flexShrink: 0 }}>파일 URI</span>
          <input
            data-testid="inv-canonical-uri-input"
            value={uri}
            maxLength={2048}
            onChange={(event) => {
              request.current?.abort();
              setLoading(false);
              setDetail(null);
              setFoundUserFile(null);
              setError('');
              setUri(event.target.value);
            }}
            style={{
              flex: '1 1 160px',
              minWidth: 0,
              maxWidth: '100%',
              padding: '6px 10px',
              fontSize: '0.8125rem',
              borderRadius: '6px',
              border: '1px solid var(--color-border-subtle)',
              backgroundColor: 'var(--color-bg-subtle)',
              color: 'var(--color-text-primary)',
              boxSizing: 'border-box',
            }}
          />
        </label>
        <button
          type="submit"
          data-testid="inv-canonical-lookup-btn"
          disabled={!uri || loading}
          style={{
            padding: '6px 14px',
            fontSize: '0.8125rem',
            borderRadius: '6px',
            border: !uri || loading ? '1px solid var(--color-border-subtle)' : '1px solid transparent',
            backgroundColor: !uri || loading ? 'var(--color-bg-subtle)' : 'var(--color-brand-primary-bg)',
            color: !uri || loading ? 'var(--color-text-muted)' : 'var(--color-brand-primary-fg)',
            cursor: !uri || loading ? 'not-allowed' : 'pointer',
            flexShrink: 0,
          }}
        >
          조회
        </button>
      </form>
      {scopedProjectId && (
        <div
          role="group"
          aria-label="카탈로그 유형 필터"
          data-testid="inv-kind-filter-group"
          style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', minWidth: 0, maxWidth: '100%' }}
        >
          {(['all', 'dataset', 'model', 'workspace', 'artifact'] as const).map((k) => {
            const active = kindFilter === k;
            return (
              <button
                key={k}
                type="button"
                data-testid={`inv-kind-filter-${k}`}
                aria-pressed={active}
                onClick={() => setKindFilter(k)}
                style={{
                  padding: '4px 10px',
                  fontSize: '0.75rem',
                  fontWeight: active ? 700 : 500,
                  borderRadius: '4px',
                  border: active ? '1px solid var(--color-brand-hover)' : '1px solid var(--color-border-strong)',
                  backgroundColor: active ? 'var(--color-brand-subtle)' : 'transparent',
                  color: active ? 'var(--color-brand-hover)' : 'var(--color-text-secondary)',
                  cursor: 'pointer',
                }}
              >
                {k === 'all' ? '전체' : k}
              </button>
            );
          })}
        </div>
      )}
      {foundUserFile && scopedProjectId && (
        <div data-testid="inv-found-user-file"><UserFileRow key={foundUserFile.versionId} projectId={scopedProjectId} file={foundUserFile} /></div>
      )}
      <div>
        <h3 style={{ margin: 0, fontSize: '0.875rem', fontWeight: 700 }}>등록한 위치</h3>
        <p style={{ margin: '2px 0 0 0', fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>
          파일은 기여한 기기의 폴더에 있고 서버에는 위치와 크기만 있습니다. 여기서 내려받을 수 없습니다.
        </p>
      </div>
      {loading && <p role="status" data-testid="inv-catalogue-loading">조회 중…</p>}
      {error && (
        <div
          role="alert"
          data-testid="inv-catalogue-error"
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '8px',
            padding: '8px 12px',
            borderRadius: '6px',
            backgroundColor: 'var(--color-bg-subtle)',
            border: '1px solid var(--color-status-lost)',
            color: 'var(--color-status-lost)',
            fontSize: '0.8125rem',
            overflowWrap: 'anywhere',
          }}
        >
          <span>{error}</span>
          <button
            type="button"
            data-testid="inv-catalogue-error-retry-btn"
            onClick={() => setRefresh((n) => n + 1)}
            style={{
              padding: '4px 10px',
              fontSize: '0.75rem',
              borderRadius: '4px',
              border: '1px solid var(--color-status-lost)',
              backgroundColor: 'var(--color-bg-surface)',
              color: 'var(--color-status-lost)',
              cursor: 'pointer',
            }}
          >
            다시 시도
          </button>
        </div>
      )}
      {!loading && !error && items.length === 0 && <p data-testid="inv-catalogue-empty">등록된 파일이 없습니다.</p>}
      {items.length > 0 && (
        <ul
          data-testid="inv-catalogue-list"
          style={{ listStyle: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: '6px', minWidth: 0, maxWidth: '100%' }}
        >
          {items.map((item) => {
            const parsedVer = extractInvUriVersion(item.uri);
            return (
              <li
                key={item.locationId}
                data-testid={`inv-catalogue-item-${item.locationId}`}
                style={{
                  display: 'flex',
                  flexWrap: 'wrap',
                  alignItems: 'center',
                  gap: '6px',
                  fontSize: '0.8125rem',
                  minWidth: 0,
                  maxWidth: '100%',
                  overflowWrap: 'anywhere',
                }}
              >
                <StorageOriginBadge origin="contribution" />
                <button
                  type="button"
                  data-testid={`inv-catalogue-open-${item.locationId}`}
                  disabled={loading}
                  onClick={() => void open(item.uri)}
                  style={{
                    background: 'none',
                    border: 'none',
                    color: 'var(--color-status-active)',
                    cursor: 'pointer',
                    padding: 0,
                    fontSize: '0.8125rem',
                    textDecoration: 'underline',
                    textAlign: 'left',
                    overflowWrap: 'anywhere',
                    wordBreak: 'break-word',
                  }}
                >
                  {item.uri}
                </button>
                {parsedVer && (
                  <span
                    data-testid={`inv-location-version-${item.locationId}`}
                    style={{
                      fontSize: '0.6875rem',
                      fontWeight: 600,
                      padding: '1px 6px',
                      borderRadius: '4px',
                      backgroundColor: 'var(--color-brand-subtle)',
                      color: 'var(--color-brand-hover)',
                      border: '1px solid var(--color-brand-hover)',
                    }}
                  >
                    v{parsedVer}
                  </span>
                )}
                <span style={{ color: 'var(--color-text-muted)' }}>· {item.byteSize} bytes</span>
              </li>
            );
          })}
        </ul>
      )}
      {cursor && (
        <button
          type="button"
          data-testid="inv-catalogue-more-btn"
          disabled={loading}
          onClick={() => void more()}
          style={{
            alignSelf: 'flex-start',
            padding: '4px 8px',
            fontSize: '0.75rem',
            borderRadius: '4px',
            border: '1px solid var(--color-border-subtle)',
            backgroundColor: 'var(--color-bg-subtle)',
            color: 'var(--color-text-muted)',
            cursor: 'pointer',
          }}
        >
          더 보기
        </button>
      )}
      {detail && (
        <article
          data-testid="inv-canonical-detail"
          style={{
            padding: '12px 16px',
            borderRadius: '8px',
            border: '1px solid var(--color-border-subtle)',
            backgroundColor: 'var(--color-bg-subtle)',
            fontSize: '0.8125rem',
            minWidth: 0,
            maxWidth: '100%',
            boxSizing: 'border-box',
            overflowWrap: 'anywhere',
          }}
        >
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: '8px', marginBottom: '6px' }}>
            <h3 style={{ margin: 0, fontSize: '0.9375rem', overflowWrap: 'anywhere', wordBreak: 'break-word' }}>
              {detail.location.uri}
            </h3>
            {(extractInvUriVersion(detail.location.uri) || detail.observation?.locationVersion !== undefined) && (
              <span
                data-testid="inv-detail-version-badge"
                style={{
                  fontSize: '0.6875rem',
                  fontWeight: 600,
                  padding: '2px 6px',
                  borderRadius: '4px',
                  backgroundColor: 'var(--color-brand-subtle)',
                  color: 'var(--color-brand-hover)',
                  border: '1px solid var(--color-brand-hover)',
                }}
              >
                {extractInvUriVersion(detail.location.uri)
                  ? `v${extractInvUriVersion(detail.location.uri)}`
                  : `rev ${detail.observation?.locationVersion}`}
                {detail.observation?.locationVersion !== undefined && extractInvUriVersion(detail.location.uri)
                  ? ` · rev ${detail.observation.locationVersion}`
                  : ''}
              </span>
            )}
          </div>
          <p style={{ margin: '2px 0' }}>{detail.location.byteSize} bytes · kind: {detail.location.kind}</p>
          <p style={{ margin: '2px 0', overflowWrap: 'anywhere', wordBreak: 'break-word' }}>
            SHA-256: <code data-testid="inv-detail-sha256">{detail.location.checksumSha256 ?? '미확인'}</code>
          </p>
          <p style={{ margin: '2px 0' }}>현재 가용성: 미확인 · 실행 시 재검증 필요</p>
          {detail.observation ? (
            <>
              <p style={{ margin: '2px 0' }}>조회 시각: {detail.observation.observedAt}</p>
              <p style={{ margin: '6px 0 2px 0', fontWeight: 600 }}>기록된 복제본 상태 (현재 파일 검사 결과가 아님)</p>
              <ul data-testid="inv-detail-replica-counts" style={{ margin: '2px 0', paddingLeft: '16px' }}>
                {replicaStates.map((state) => (
                  <li key={state}>
                    {state}: {detail.observation!.recordedStates[state]}
                  </li>
                ))}
              </ul>
              <p style={{ margin: '4px 0 0 0' }}>전체 기록: {detail.observation.totalRecords}</p>
            </>
          ) : (
            <div
              role="alert"
              data-testid="inv-replica-partial-error"
              style={{
                marginTop: '8px',
                padding: '8px 10px',
                borderRadius: '6px',
                backgroundColor: 'var(--color-bg-surface)',
                border: '1px solid var(--color-status-degraded)',
                color: 'var(--color-status-degraded)',
                fontSize: '0.75rem',
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '8px',
              }}
            >
              <span>
                ⚠️ 부분 실패 (복제본 상태 미확인): {detail.replicaError || '복제본 기록을 불러오지 못했습니다. 메타데이터만 표시합니다.'}
              </span>
              <button
                type="button"
                data-testid="inv-replica-retry-btn"
                disabled={replicaRetrying}
                onClick={() => void retryReplicaObservation()}
                style={{
                  padding: '4px 10px',
                  fontSize: '0.75rem',
                  borderRadius: '4px',
                  border: '1px solid var(--color-status-degraded)',
                  backgroundColor: 'var(--color-bg-subtle)',
                  color: 'var(--color-status-degraded)',
                  cursor: replicaRetrying ? 'not-allowed' : 'pointer',
                }}
              >
                {replicaRetrying ? '재조회 중…' : '복제본 상태 다시 조회'}
              </button>
            </div>
          )}
        </article>
      )}

      {/* Records where a file already is; it does not send the file (VF-CL-01 Card 253) */}
      {scopedProjectId && (
        <InvCatalogueUploadPanel
          projectId={scopedProjectId}
          defaultRunId={runId}
          catalogueSyncedSeq={catalogueSyncedSeq}
          onCatalogued={handleCatalogued}
          onRetryCatalogueRefresh={refreshCatalogueAfterCommit}
        />
      )}

      {/* 2. Address Bar & Namespace Tabs */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', minWidth: 0, maxWidth: '100%' }}>
        <form onSubmit={handleAddressSubmit} style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', minWidth: 0, maxWidth: '100%' }}>
          <span style={{ fontSize: '1.25rem', flexShrink: 0 }}>📁</span>
          <input
            data-testid="inv-address-bar"
            type="text"
            value={currentUri}
            maxLength={2048}
            onChange={(e) => setCurrentUri(e.target.value)}
            placeholder="inv://models/..."
            style={{
              flex: '1 1 160px',
              minWidth: 0,
              maxWidth: '100%',
              padding: '8px 12px',
              borderRadius: '6px',
              backgroundColor: 'var(--color-bg-subtle)',
              border: '1px solid var(--color-border-subtle)',
              color: 'var(--color-text-primary)',
              fontSize: '0.8125rem',
              fontFamily: 'monospace',
              boxSizing: 'border-box',
            }}
          />
          <button
            data-testid="inv-navigate-btn"
            type="submit"
            style={{
              padding: '8px 16px',
              fontSize: '0.8125rem',
              fontWeight: 600,
              backgroundColor: 'var(--color-brand-primary-bg)',
              color: 'var(--color-brand-primary-fg)',
              border: '1px solid transparent',
              borderRadius: '6px',
              cursor: 'pointer',
              flexShrink: 0,
            }}
          >
            이동
          </button>
        </form>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', minWidth: 0, maxWidth: '100%' }}>
          {(['models', 'datasets', 'workspaces', 'artifacts'] as const).map((ns) => {
            const active = activeNamespace === ns;
            return (
              <button
                key={ns}
                type="button"
                data-testid={`nav-namespace-${ns}`}
                onClick={() => navigateToNamespace(ns)}
                style={{
                  padding: '6px 12px',
                  fontSize: '0.75rem',
                  fontWeight: active ? 700 : 500,
                  borderRadius: '6px',
                  border: '1px solid',
                  borderColor: active ? 'var(--color-brand-hover)' : 'var(--color-border-subtle)',
                  backgroundColor: active ? 'var(--color-brand-subtle)' : 'transparent',
                  color: active ? 'var(--color-brand-hover)' : 'var(--color-text-muted)',
                  cursor: 'pointer',
                }}
              >
                inv://{ns}
              </button>
            );
          })}
        </div>

        {activeNamespace === 'workspaces' && (
          <div
            data-testid="workspace-checkout-bar"
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              gap: '8px',
              alignItems: 'center',
              padding: '8px 12px',
              backgroundColor: 'var(--color-bg-subtle)',
              borderRadius: '6px',
              border: '1px solid var(--color-border-subtle)',
              minWidth: 0,
              maxWidth: '100%',
              boxSizing: 'border-box',
            }}
          >
            <span style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', flexShrink: 0 }}>커널 체크아웃:</span>
            <input
              type="text"
              data-testid="checkout-id-input"
              value={inputCheckoutId}
              onChange={(e) => setInputCheckoutId(e.target.value)}
              placeholder="체크아웃 ID (예: 55555555-5555-4555-8555-555555555555)"
              style={{
                flex: '1 1 160px',
                minWidth: 0,
                maxWidth: '100%',
                padding: '4px 8px',
                borderRadius: '4px',
                backgroundColor: 'var(--color-bg-surface)',
                border: '1px solid var(--color-border-subtle)',
                color: 'var(--color-text-primary)',
                fontSize: '0.75rem',
                fontFamily: 'monospace',
                boxSizing: 'border-box',
              }}
            />
            <button
              type="button"
              data-testid="load-checkout-btn"
              onClick={handleLoadCheckout}
              disabled={checkoutLoading || !projectId?.trim() || !runId?.trim() || !inputCheckoutId.trim()}
              aria-disabled={checkoutLoading || !projectId?.trim() || !runId?.trim() || !inputCheckoutId.trim()}
              aria-describedby={(!projectId?.trim() || !runId?.trim()) ? 'checkout-context-warning' : undefined}
              title={
                checkoutLoading
                  ? '체크아웃 파일 로딩 중입니다.'
                  : (!projectId?.trim() || !runId?.trim())
                  ? '프로젝트 및 실행(Run) 컨텍스트가 필요합니다 (사용자 조치 필요).'
                  : !inputCheckoutId.trim()
                  ? '체크아웃 ID를 입력해야 로드할 수 있습니다 (사용자 조치 필요).'
                  : '체크아웃 파일 로드'
              }
              style={{
                padding: '4px 12px',
                fontSize: '0.75rem',
                fontWeight: 600,
                borderRadius: '4px',
                backgroundColor: (!projectId?.trim() || !runId?.trim() || !inputCheckoutId.trim()) ? 'var(--color-bg-subtle)' : 'var(--color-brand-primary-bg)',
                color: (!projectId?.trim() || !runId?.trim() || !inputCheckoutId.trim()) ? 'var(--color-text-muted)' : 'var(--color-brand-primary-fg)',
                border: (!projectId?.trim() || !runId?.trim() || !inputCheckoutId.trim()) ? '1px solid var(--color-border-subtle)' : '1px solid transparent',
                cursor: (!projectId?.trim() || !runId?.trim() || !inputCheckoutId.trim()) ? 'not-allowed' : 'pointer',
                flexShrink: 0,
              }}
            >
              {checkoutLoading ? '로딩 중...' : '체크아웃 파일 로드'}
            </button>
          </div>
        )}
        {activeNamespace === 'workspaces' && (!projectId?.trim() || !runId?.trim()) && (
          <div
            id="checkout-context-warning"
            role="alert"
            data-testid="checkout-context-warning"
            style={{ fontSize: '0.6875rem', color: 'var(--color-status-degraded)', padding: '0 4px', lineHeight: '1.4' }}
          >
            <div>⚠️ 활성 프로젝트/실행(Run) 정보가 없어 커널 체크아웃 조회가 제한됩니다 (근거 없는 호출 방지).</div>
            <div style={{ color: 'var(--color-text-muted)', marginTop: '2px' }}>
              👉 <strong>[사용자 조치 필요]</strong>: 상단 메뉴에서 프로젝트 및 실행(Run)을 선택하면 커널 체크아웃 조회가 활성화됩니다.
            </div>
          </div>
        )}
      </div>

      {checkoutLoading && (
        <div data-testid="checkout-loading" style={{ padding: '6px 12px', fontSize: '0.75rem', color: 'var(--color-status-active)' }}>
          ⏳ 커널 체크아웃 파일(WorkspaceEditView) 불러오는 중...
        </div>
      )}
      {checkoutError && (
        <div role="alert" data-testid="checkout-error" style={{ padding: '6px 12px', fontSize: '0.75rem', color: 'var(--color-status-offline)' }}>
          ⚠️ 체크아웃 파일 로드 오류: {checkoutError}
        </div>
      )}

      {/* 3. Main Split View: File List on Left, Detail & Integrity & Replicas on Right */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 260px), 1fr))', gap: '16px', flex: 1, minWidth: 0, maxWidth: '100%' }}>
        {/* Left: Files Explorer */}
        <div style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', minWidth: 0, maxWidth: '100%', boxSizing: 'border-box' }}>
          <h3 style={{ fontSize: '0.875rem', fontWeight: 600, margin: '0 0 10px 0' }}>
            파일 목록 ({filteredFiles.length}개)
          </h3>

          {filteredFiles.length === 0 ? (
            <p data-testid="inv-empty-state" style={{ color: 'var(--color-text-muted)', fontSize: '0.8125rem' }}>
              네임스페이스에 등록된 파일이 없습니다.
            </p>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', minWidth: 0 }}>
              {filteredFiles.map((file) => {
                const isSelected = selectedFile?.uri === file.uri;
                const healthy = file.replicas.filter((r) => r.status === 'healthy').length;
                const degraded = healthy < file.requiredReplicas;
                return (
                  <div
                    key={file.uri}
                    role="button"
                    tabIndex={0}
                    aria-pressed={isSelected}
                    data-testid={`file-row-${file.uri}`}
                    onClick={() => handleSelectFile(file)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        handleSelectFile(file);
                      }
                    }}
                    onDoubleClick={() => onOpenFile?.(file)}
                    style={{
                      padding: '10px 12px',
                      backgroundColor: isSelected ? 'var(--color-brand-subtle)' : 'var(--color-bg-surface)',
                      borderRadius: '6px',
                      border: isSelected ? '1px solid var(--color-brand-primary)' : '1px solid var(--color-border-subtle)',
                      cursor: 'pointer',
                      display: 'flex',
                      flexWrap: 'wrap',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      gap: '8px',
                      minWidth: 0,
                      maxWidth: '100%',
                    }}
                  >
                    <div style={{ minWidth: 0, flex: '1 1 140px', overflowWrap: 'anywhere' }}>
                      <div style={{ fontWeight: 600, fontSize: '0.8125rem' }}>{file.name}</div>
                      <div style={{ fontSize: '0.6875rem', color: 'var(--color-text-muted)', fontFamily: 'monospace', overflowWrap: 'anywhere', wordBreak: 'break-word' }}>
                        {file.uri}
                      </div>
                    </div>
                    <div style={{ textAlign: 'right', fontSize: '0.75rem' }}>
                      <div style={{ color: 'var(--color-text-muted)' }}>{formatBytes(file.sizeBytes)}</div>
                      <span
                        aria-label={`복제본 상태: ${file.requiredReplicas}개 중 ${healthy}개 가용 (${degraded ? '저하' : '정상'})`}
                        style={{
                          fontSize: '0.6875rem',
                          fontWeight: 600,
                          padding: '2px 6px',
                          borderRadius: '4px',
                          backgroundColor: 'var(--color-bg-subtle)',
                          color: degraded ? 'var(--color-status-offline)' : 'var(--color-status-online)',
                        }}
                      >
                        {healthy}/{file.requiredReplicas} 복제본 ({degraded ? '저하' : '정상'})
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Right: File Detail, Integrity Verification & Replicas */}
        {selectedFile && (
          <div
            data-testid="file-detail-pane"
            style={{ display: 'flex', flexDirection: 'column', gap: '14px', minWidth: 0, maxWidth: '100%' }}
          >
            {/* File Metadata Card */}
            <div style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)', minWidth: 0, maxWidth: '100%', boxSizing: 'border-box', overflowWrap: 'anywhere' }}>
              <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                <h3 style={{ fontSize: '0.9375rem', fontWeight: 600, margin: 0, overflowWrap: 'anywhere' }}>{selectedFile.name}</h3>
                <span
                  data-testid="file-version-badge"
                  style={{
                    fontSize: '0.6875rem',
                    fontWeight: 600,
                    padding: '2px 6px',
                    borderRadius: '4px',
                    backgroundColor: 'var(--color-brand-subtle)',
                    color: 'var(--color-brand-hover)',
                    border: '1px solid var(--color-brand-hover)',
                  }}
                >
                  v{selectedFile.version} · {selectedFile.classification}
                </span>
              </div>
              <p style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', margin: '4px 0 0 0', fontFamily: 'monospace' }}>
                {selectedFile.uri}
              </p>
              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '6px' }}>
                크기: <strong>{formatBytes(selectedFile.sizeBytes)}</strong> · 유형: {selectedFile.contentType} ·{' '}
                {selectedFile.isPinned ? '📌 고정(Pinned - GC 면제)' : '임시 저장'}
              </div>
            </div>

            {/* Decode Error Warning Banner */}
            {selectedFile.decodeError && (
              <div
                role="alert"
                data-testid="file-decode-error-banner"
                style={{
                  padding: '12px 16px',
                  borderRadius: '6px',
                  backgroundColor: 'var(--color-bg-surface)',
                  border: '1px solid var(--color-status-lost)',
                  color: 'var(--color-status-lost)',
                  fontSize: '0.75rem',
                  lineHeight: '1.5',
                }}
              >
                <div>
                  <strong>⚠️ 파일 본문 디코딩 실패 (Base64 손상 또는 미지원 형식)</strong>
                </div>
                <div style={{ marginTop: '4px', color: 'var(--color-status-lost)' }}>
                  {selectedFile.decodeError}
                </div>
                <div style={{ marginTop: '6px', fontSize: '0.6875rem', color: 'var(--color-text-muted)' }}>
                  👉 <strong>[사용자 조치 필요]</strong>: 원본 데이터가 손상되었거나 텍스트 디코딩이 불가능한 바이너리 파일입니다. 체크아웃을 다시 시도하거나 원본 바이너리 다운로드 경로를 사용하십시오.
                </div>
              </div>
            )}

            {/* Integrity Verification Card (Requirement 1 & 2) */}
            <div
              data-testid="integrity-verification-section"
              style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)' }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
                <h4 style={{ fontSize: '0.8125rem', fontWeight: 600, margin: 0 }}>
                  🔒 클라이언트 측 SHA-256 무결성 검증
                </h4>
                {/* Tri-State Badge */}
                <span
                  data-testid="integrity-badge"
                  role={
                    integrityState.status === 'mismatch' || integrityState.status === 'error'
                      ? 'alert'
                      : 'status'
                  }
                  aria-live={
                    integrityState.status === 'mismatch' || integrityState.status === 'error'
                      ? 'assertive'
                      : 'polite'
                  }
                  style={{
                    fontSize: '0.75rem',
                    fontWeight: 700,
                    padding: '3px 8px',
                    borderRadius: '4px',
                    backgroundColor: 'var(--color-bg-subtle)',
                    color:
                      integrityState.status === 'verified'
                        ? 'var(--color-status-online)'
                        : integrityState.status === 'mismatch' || integrityState.status === 'error'
                        ? 'var(--color-status-offline)'
                        : 'var(--color-status-degraded)',
                    border: '1px solid',
                    borderColor:
                      integrityState.status === 'verified'
                        ? 'var(--color-status-online)'
                        : integrityState.status === 'mismatch' || integrityState.status === 'error'
                        ? 'var(--color-status-offline)'
                        : 'var(--color-status-degraded)',
                  }}
                >
                  <span data-testid={`integrity-status-${integrityState.status}`} style={{ display: 'none' }} />
                  {integrityState.status === 'verified' && '검증 통과 (VERIFIED)'}
                  {integrityState.status === 'unverified' && '미검증 (UNVERIFIED)'}
                  {integrityState.status === 'verifying' && '계산 중... (VERIFYING)'}
                  {integrityState.status === 'mismatch' && '검증 실패 (해시 불일치 / TAMPERED)'}
                  {integrityState.status === 'error' && '검증 오류 (ERROR)'}
                </span>
              </div>

              <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', display: 'flex', flexDirection: 'column', gap: '4px' }}>
                <div>
                  파일 출처:{' '}
                  <span
                    data-testid="file-source-badge"
                    style={{
                      color: selectedFile.source === 'kernel-checkout' ? 'var(--color-status-online)' : 'var(--color-status-degraded)',
                      fontWeight: 600,
                    }}
                  >
                    {selectedFile.source === 'kernel-checkout'
                      ? '커널 체크아웃 (WorkspaceEditView 실 바이트)'
                      : '로컬/데모 (실제 저장소 미연결 · 무결성 검증 유보)'}
                  </span>
                </div>
                <div>
                  카탈로그 기대 해시: <code data-testid="expected-hash" style={{ color: 'var(--color-status-active)', overflowWrap: 'anywhere', wordBreak: 'break-word' }}>{selectedFile.contentHash || '미등록'}</code>
                </div>
                <div>
                  클라이언트 계산 해시:{' '}
                  <code data-testid="calculated-hash" style={{ color: integrityState.status === 'verified' ? 'var(--color-status-online)' : 'var(--color-status-offline)', overflowWrap: 'anywhere', wordBreak: 'break-word' }}>
                    {integrityState.calculatedHash || '미계산'}
                  </code>
                </div>
              </div>

              {/* Requirement 1: Mismatch Banner */}
              {integrityState.status === 'mismatch' && (
                <div
                  role="alert"
                  data-testid="integrity-mismatch-banner"
                  style={{
                    marginTop: '10px',
                    padding: '8px 12px',
                    borderRadius: '6px',
                    backgroundColor: 'var(--color-bg-surface)',
                    border: '1px solid var(--color-status-lost)',
                    color: 'var(--color-status-lost)',
                    fontSize: '0.75rem',
                  }}
                >
                  ⚠️ 무결성 검증 실패: 계산된 해시가 카탈로그 체크섬과 불일치합니다 (변조 감지)
                </div>
              )}

              {/* Requirement 3: Error Banner */}
              {integrityState.integrityError && (
                <div
                  role="alert"
                  data-testid="integrity-action-error"
                  style={{
                    marginTop: '10px',
                    padding: '8px 12px',
                    borderRadius: '6px',
                    backgroundColor: 'var(--color-bg-surface)',
                    border: '1px solid var(--color-status-lost)',
                    color: 'var(--color-status-lost)',
                    fontSize: '0.75rem',
                  }}
                >
                  ❌ 무결성 검증 오류: {integrityState.integrityError}
                </div>
              )}

              <button
                type="button"
                data-testid="verify-integrity-btn"
                onClick={handleVerifyIntegrity}
                disabled={integrityState.status === 'verifying'}
                aria-disabled={integrityState.status === 'verifying'}
                title={integrityState.status === 'verifying' ? '무결성 해시 계산 진행 중입니다.' : 'SHA-256 무결성 검증 실행'}
                style={{
                  marginTop: '10px',
                  padding: '6px 14px',
                  fontSize: '0.75rem',
                  fontWeight: 600,
                  borderRadius: '6px',
                  backgroundColor: 'var(--color-brand-primary-bg)',
                  color: 'var(--color-brand-primary-fg)',
                  border: '1px solid transparent',
                  cursor: 'pointer',
                }}
              >
                🔍 SHA-256 무결성 검증 실행
              </button>
            </div>

            {/* Replicas & Repair Card (Requirement 4) */}
            <div
              data-testid="replica-pane"
              style={{ padding: '16px', backgroundColor: 'var(--color-bg-subtle)', borderRadius: '8px', border: '1px solid var(--color-border-subtle)' }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
                <h4 style={{ fontSize: '0.8125rem', fontWeight: 600, margin: 0 }}>
                  🌐 분산 복제본 상태 (Replicas)
                </h4>
                {isDegraded ? (
                  <div
                    role="alert"
                    data-testid="replica-degradation-badge"
                    style={{
                      fontSize: '0.6875rem',
                      fontWeight: 700,
                      padding: '2px 8px',
                      borderRadius: '4px',
                      backgroundColor: 'var(--color-bg-surface)',
                      color: 'var(--color-status-offline)',
                      border: '1px solid var(--color-status-lost)',
                    }}
                  >
                    ⚠️ {healthyReplicasCount}/{selectedFile.requiredReplicas} Replicas Available (Degraded)
                  </div>
                ) : (
                  <div
                    data-testid="replica-healthy-badge"
                    style={{
                      fontSize: '0.6875rem',
                      fontWeight: 700,
                      padding: '2px 8px',
                      borderRadius: '4px',
                      backgroundColor: 'var(--color-bg-subtle)',
                      color: 'var(--color-status-online)',
                      border: '1px solid var(--color-status-online)',
                    }}
                  >
                    ✔ {healthyReplicasCount}/{selectedFile.requiredReplicas} Replicas Healthy
                  </div>
                )}
              </div>

              {/* Replicas List */}
              <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', marginBottom: '12px' }}>
                {selectedFile.replicas.map((rep) => (
                  <div
                    key={rep.nodeId}
                    data-testid={`replica-item-${rep.nodeId}`}
                    style={{
                      padding: '8px 10px',
                      backgroundColor: 'var(--color-bg-surface)',
                      borderRadius: '4px',
                      border: '1px solid var(--color-border-subtle)',
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      fontSize: '0.75rem',
                    }}
                  >
                    <div>
                      <strong>{rep.nodeHostname}</strong> ({rep.nodeId})
                      <div style={{ color: 'var(--color-text-muted)', fontSize: '0.6875rem' }}>{rep.localPath}</div>
                    </div>
                    <span
                      style={{
                        padding: '2px 6px',
                        borderRadius: '4px',
                        fontSize: '0.6875rem',
                        fontWeight: 600,
                        backgroundColor: 'var(--color-bg-subtle)',
                        color: rep.status === 'healthy' ? 'var(--color-status-online)' : 'var(--color-status-offline)',
                      }}
                    >
                      {rep.status.toUpperCase()}
                    </span>
                  </div>
                ))}
              </div>

              {/* Repair Controls & Warnings */}
              {repairState.repairError && (
                <div
                  role="alert"
                  data-testid="repair-action-error"
                  style={{
                    padding: '8px 12px',
                    borderRadius: '6px',
                    backgroundColor: 'var(--color-bg-surface)',
                    border: '1px solid var(--color-status-lost)',
                    color: 'var(--color-status-lost)',
                    fontSize: '0.75rem',
                    marginBottom: '8px',
                  }}
                >
                  ❌ 복구 실패: {repairState.repairError}
                </div>
              )}

              {repairState.repairMessage && (
                <div
                  role={repairState.repairMessage.startsWith('⚠️') ? 'alert' : 'status'}
                  aria-live={repairState.repairMessage.startsWith('⚠️') ? 'assertive' : 'polite'}
                  data-testid={
                    repairState.repairMessage.startsWith('⚠️') ? 'repair-action-warning' : 'repair-action-success'
                  }
                  style={{
                    padding: '8px 12px',
                    borderRadius: '6px',
                    backgroundColor: 'var(--color-bg-subtle)',
                    border: repairState.repairMessage.startsWith('⚠️') ? '1px solid var(--color-status-degraded)' : '1px solid var(--color-status-online)',
                    color: repairState.repairMessage.startsWith('⚠️') ? 'var(--color-status-degraded)' : 'var(--color-status-online)',
                    fontSize: '0.75rem',
                    marginBottom: '8px',
                  }}
                >
                  {repairState.repairMessage}
                </div>
              )}

              {survivingNodes.length === 0 ? (
                <div
                  id="no-surviving-nodes-notice"
                  role="alert"
                  data-testid="no-surviving-nodes-notice"
                  style={{
                    padding: '8px 12px',
                    borderRadius: '6px',
                    backgroundColor: 'var(--color-bg-surface)',
                    border: '1px solid var(--color-status-lost)',
                    color: 'var(--color-status-offline)',
                    fontSize: '0.75rem',
                    lineHeight: '1.4',
                  }}
                >
                  <div>⚠️ 생존 노드 없음 (복구 불가 - 복제본을 수용할 가용 노드가 없습니다)</div>
                  <div style={{ marginTop: '4px', fontSize: '0.6875rem', color: 'var(--color-status-lost)' }}>
                    🛠️ <strong>[운영자 조치 필요]</strong>: 복제본을 배치할 수 있는 정상 스케줄링 가능 노드가 없습니다. 인프라 운영자에게 추가 노드 투입 또는 오프라인 노드 복구를 요청하십시오.
                  </div>
                </div>
              ) : (() => {
                const activeTargetId = targetNodeId || survivingNodes[0]?.id || '';
                const activeTargetNode = survivingNodes.find((n) => n.id === activeTargetId);
                const activeTargetLabel = activeTargetNode ? `${activeTargetNode.hostname} (${activeTargetNode.id})` : '';
                return (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', minWidth: 0, maxWidth: '100%' }}>
                  <select
                    className="sv-select-clipped"
                    data-testid="repair-target-node-select"
                    title={activeTargetLabel || undefined}
                    value={activeTargetId}
                    onChange={(e) => setTargetNodeId(e.target.value)}
                    disabled={repairState.isRepairing}
                    style={{
                      padding: '6px 26px 6px 8px',
                      borderRadius: '4px',
                      backgroundColor: 'var(--color-bg-surface)',
                      border: '1px solid var(--color-border-subtle)',
                      color: 'var(--color-text-primary)',
                      fontSize: '0.75rem',
                      maxWidth: '100%',
                      minWidth: 0,
                      boxSizing: 'border-box',
                    }}
                  >
                    {survivingNodes.map((n) => (
                      <option key={n.id} value={n.id}>
                        {n.hostname} ({n.id})
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    data-testid="repair-replicas-btn"
                    onClick={handleRepairReplicas}
                    disabled={!isDegraded || repairState.isRepairing}
                    style={{
                      padding: '6px 14px',
                      fontSize: '0.75rem',
                      fontWeight: 600,
                      borderRadius: '6px',
                      backgroundColor: isDegraded ? 'var(--color-brand-primary-bg)' : 'var(--color-bg-subtle)',
                      color: isDegraded ? 'var(--color-brand-primary-fg)' : 'var(--color-text-muted)',
                      border: isDegraded ? '1px solid transparent' : '1px solid var(--color-border-subtle)',
                      cursor: isDegraded ? 'pointer' : 'not-allowed',
                    }}
                  >
                    {repairState.isRepairing ? '복구 진행 중...' : '원클릭 복제본 복구'}
                  </button>
                  {activeTargetLabel && (
                    <div
                      data-testid="repair-target-node-selected-label"
                      style={{ flexBasis: '100%', fontSize: '0.75rem', color: 'var(--color-text-secondary)', overflowWrap: 'anywhere', wordBreak: 'break-word', maxWidth: '100%' }}
                    >
                      복구 대상 노드: {activeTargetLabel}
                    </div>
                  )}
                </div>
                );
              })()}
            </div>
          </div>
        )}
      </div>
    </section>
  );
};
