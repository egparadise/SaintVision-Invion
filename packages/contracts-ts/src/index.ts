// Generated; runtime validation must use the canonical JSON Schema.
export type NodeId = string;

export type ProjectId = string;

export type WorkspaceId = string;

export type RunId = string;

export type ResourceId = string;

export type LeaseId = string;

export type EvidenceId = string;

export type WorkloadId = string;

export type Timestamp = string;

export type TenantId = string;

export type TraceId = string;

export type RunState = "draft" | "validated" | "planned" | "awaiting_approval" | "scheduled" | "running" | "verifying" | "recovering" | "succeeded" | "failed" | "cancelled";

export type RiskLevel = "L0" | "L1" | "L2" | "L3";

export interface NodeRegistration {
  nodeId: NodeId;
  tenantId: TenantId;
  hostname: string;
  osFamily: "windows" | "linux";
  architecture: "amd64" | "arm64";
  agentVersion: string;
  csrPem: string;
}

export interface ResourceRequest {
  cpuMillis: number;
  memoryBytes: number;
  gpuCount: number;
  minVramBytes: number;
}

export interface ResourceOffer {
  resourceId: ResourceId;
  kind: "cpu" | "memory" | "gpu" | "storage" | "network";
  capacity: number;
  offered: number;
}

export interface Heartbeat {
  nodeId: NodeId;
  observedAt: Timestamp;
  sequence: number;
  status: "online" | "draining" | "quarantined";
  resources: Array<ResourceOffer>;
}

export interface ResourceSnapshot {
  snapshotId: string;
  observedAt: Timestamp;
  nodeId: NodeId;
  resources: Array<ResourceOffer>;
}

export interface ResourceUsageMeasurement {
  resourceId: ResourceId;
  kind: "cpu" | "memory" | "gpu" | "storage" | "network";
  unit: "millicores" | "bytes" | "devices" | "bitsPerSecond";
  capacity: number;
  offered: number;
  reserved: (number | null);
  spare: (number | null);
  measured: boolean;
  observedAt: (Timestamp | null);
}

export interface NodeResourceUsageResponse {
  source: "execution-kernel";
  nodeId: NodeId;
  stateAsOf: (Timestamp | null);
  resources: Array<ResourceUsageMeasurement>;
}

export interface WorkloadSpec {
  apiVersion: "inv.saintvision.ai/v1alpha1";
  kind: "Workload";
  workloadId: WorkloadId;
  tenantId: TenantId;
  projectId: ProjectId;
  workspaceId: WorkspaceId;
  resources: ResourceRequest;
  imageDigest: string;
  command: Array<string>;
  timeoutSeconds: number;
  workspaceResume?: WorkspaceResumeRef;
  workspaceStart?: WorkspaceStartRef;
  targetNodeId?: NodeId;
  terminal?: TerminalSpec;
  modelInput?: ModelExecutionRef;
}

export type BuildSecretRefId = string;

export type BuildCanonicalRelativePath = string;

export interface BuildResourceBudget {
  cpuMillis: number;
  memoryBytes: number;
  storageBytes: number;
}

export interface BuildLeaseFence {
  leaseId: LeaseId;
  resourceId: ResourceId;
  fencingToken: string;
  expiresAt: Timestamp;
}

export interface BuildRequest {
  apiVersion: "inv.saintvision.ai/v1alpha1";
  kind: "BuildRequest";
  tenantId: TenantId;
  projectId: ProjectId;
  workspaceId: WorkspaceId;
  sourceCommitSha: string;
  sourceTreeSha: string;
  contextPath: BuildCanonicalRelativePath;
  dockerfilePath: BuildCanonicalRelativePath;
  targetPlatform: "linux/amd64" | "linux/arm64";
  targetStage: string;
  networkPolicyId: string;
  cachePolicyId: string;
  secretRefIds: Array<BuildSecretRefId>;
  timeoutSeconds: number;
}

export interface BuildPreparationInput {
  checkoutId: string;
  buildPolicyProfileId: string;
  expectedRunVersion: number;
  requestedTarget: "image";
}

export interface BuildEnqueueInput {
  approvalId: ApprovalId;
  expectedRunVersion: number;
}

export interface BuildPreparationView {
  buildId: string;
  runId: RunId;
  sourceRunId: RunId;
  approvalId: ApprovalId;
  requestDigest: ActionDigest;
  decisionIdentityDigest: ActionDigest;
  status: "awaiting_approval";
  expiresAt: Timestamp;
}

export interface BuildApprovalReviewSummary {
  kind: "build";
  target: "image";
  riskLevel: "L2";
  profileId: string;
  profileVersion: number;
  sourceRevision: number;
  contextDigest: ActionDigest;
  dockerfileDigest: ActionDigest;
  networkMode: "none";
  cacheMode: "disabled" | "read-only";
  usesSecrets: boolean;
  secretCount: number;
}

export interface BuildPlan {
  apiVersion: "inv.saintvision.ai/v1alpha1";
  kind: "BuildPlan";
  tenantId: TenantId;
  projectId: ProjectId;
  workspaceId: WorkspaceId;
  traceId: TraceId;
  requestDigest: string;
  actionDigest: string;
  policyDecisionId: string;
  policyVersion: string;
  policyExpiresAt: Timestamp;
  buildSessionId?: string;
  builderInstanceId: string;
  builderProfileId: string;
  builderObservationDigest: string;
  recoveryEpoch: number;
  rootless: true;
  privileged: false;
  hostAccess: false;
  networkMode: "none" | "allowlist";
  networkPolicyId: string;
  egressAllowlistDigest: string;
  devices: Array<string>;
  binds: Array<string>;
  budget: BuildResourceBudget;
  lease: BuildLeaseFence;
  cacheNamespaceDigest: string;
  secretRefsDigest: string;
  resolvedBaseImageDigests: Array<string>;
}

export interface BuildDaemonIdentity {
  pid: number;
  processUid: number;
  processStartTicks: number;
  comm: "buildkitd";
}

export interface BuildIsolationObservation {
  userNamespace: true;
  seccompMode: "filter";
  lsm: "apparmor" | "selinux";
  noNewPrivileges: true;
  cgroupMode: "v2";
}

export interface BuildHealthFieldSources {
  daemonIdentity: "node-proc-buildkitd";
  runtimeIdentity: "node-container-image-digest" | "node-buildkitd-binary-sha256";
  rootless: "node-proc-user-namespace";
  privileged: "node-runtime-security-readback";
  hostAccess: "node-runtime-security-readback";
  entitlements: "node-runtime-security-readback";
  devices: "node-runtime-security-readback";
  binds: "node-runtime-security-readback";
  userNamespace: "node-proc-user-namespace";
  seccompMode: "node-host-security-readback";
  lsm: "node-host-security-readback";
  noNewPrivileges: "node-host-security-readback";
  cgroupMode: "node-host-security-readback";
}

export interface BuildProviderHealthReceipt {
  schemaVersion: "build-provider-health-receipt:1";
  writerKind: "node-agent";
  nodeId: NodeId;
  builderInstanceId: string;
  builderProfileId: string;
  recoveryEpoch: string;
  observedAt: Timestamp;
  runtimeIdentity: string;
  daemonIdentity: BuildDaemonIdentity;
  rootless: true;
  privileged: false;
  hostAccess: false;
  entitlements: Array<string>;
  devices: Array<string>;
  binds: Array<string>;
  buildkitVersion: string;
  rootlesskitVersion: string;
  isolation: BuildIsolationObservation;
  fieldSources: BuildHealthFieldSources;
}

export interface BuildPhysicalCleanupReceipt {
  schemaVersion: "build-physical-cleanup-receipt:1";
  writerKind: "node-agent";
  buildSessionId: string;
  nodeId: NodeId;
  resourceId: ResourceId;
  leaseId: LeaseId;
  recoveryEpoch: string;
  daemonIdentity: BuildDaemonIdentity;
  stopResult: "stopped" | "already-absent";
  partialExportDisposition: ("quarantined" | "purged" | null);
  cacheDisposition: "retained" | "quarantined" | "purged";
  builderClaimReleased: true;
  cgroupRemoved: true;
  verifiedAt: Timestamp;
}

export interface BuildQuarantineRequest {
  schemaVersion: "build-quarantine-request:1";
  requestId: string;
  tenantId: TenantId;
  nodeId: NodeId;
  recoveryEpoch: string;
  scope: "build-session" | "node";
  buildSessionId: string;
  leaseId: LeaseId;
  resourceId: ResourceId;
  decisionId: string;
  bindingDigest: string;
  daemonIdentity: BuildDaemonIdentity;
  reasonCode: string;
  requestedAt: Timestamp;
}

export interface BuildQuarantineReceipt {
  schemaVersion: "build-quarantine-receipt:1";
  writerKind: "node-agent";
  requestId: string;
  tenantId: TenantId;
  nodeId: NodeId;
  recoveryEpoch: string;
  scope: "build-session" | "node";
  buildSessionId: string;
  leaseId: LeaseId;
  resourceId: ResourceId;
  decisionId: string;
  bindingDigest: string;
  daemonIdentity: BuildDaemonIdentity;
  reasonCode: string;
  requestedAt: Timestamp;
  recordedAt: Timestamp;
  durable: true;
  replayed: boolean;
}

export interface BuildCleanupReceipt {
  leaseReleased: boolean;
  builderClaimReleased: boolean;
  cgroupRemoved: boolean;
  cacheDisposition: "retained" | "quarantined" | "purged";
  verifiedAt: Timestamp;
  physicalReceipt?: BuildPhysicalCleanupReceipt;
  physicalReceiptDigest?: string;
}

export interface BuildDispatchCompletedPayload {
  decisionId: string;
  bindingDigest: string;
  resourceId: ResourceId;
  leaseId: LeaseId;
  evidenceId: EvidenceId;
  evidenceDigest: string;
}

export interface BuildAuditEvent {
  event: "request_validated" | "policy_bound" | "builder_claimed" | "build_started" | "network_decision" | "output_verified" | "build_failed" | "build_cancelled" | "cleanup_verified" | "dispatch_completed";
  traceId: TraceId;
  timestamp: Timestamp;
  decisionId: string;
  inputDigest: string;
  outputDigest: (string | null);
}

export type BuildResult = "succeeded" | "failed" | "cancelled";

export interface BuildReceipt {
  apiVersion: "inv.saintvision.ai/v1alpha1";
  kind: "BuildReceipt";
  tenantId: TenantId;
  projectId: ProjectId;
  workspaceId: WorkspaceId;
  traceId: TraceId;
  planDigest: string;
  sourceCommitSha: string;
  sourceTreeSha: string;
  outputImageDigest: (string | null);
  outputConfigDigest: (string | null);
  sbomEvidenceDigest: (string | null);
  scanEvidenceDigest: (string | null);
  cacheInputDigest: string;
  cacheOutputDigest: (string | null);
  networkSummaryDigest: string;
  startedAt: Timestamp;
  finishedAt: Timestamp;
  result: BuildResult;
  cleanup: BuildCleanupReceipt;
  auditEvents: Array<BuildAuditEvent>;
}

export interface ResourceLease {
  leaseId: LeaseId;
  tenantId: TenantId;
  runId: RunId;
  resourceId: ResourceId;
  amount: number;
  fencingToken: string;
  grantedAt: Timestamp;
  expiresAt: Timestamp;
}

export interface PolicyDecision {
  approvalMode?: ApprovalMode;
  approvalModeVersion?: number;
  decisionId: string;
  tenantId: TenantId;
  projectId: ProjectId;
  subjectId: string;
  effect: "allow" | "deny" | "require_approval";
  riskLevel: RiskLevel;
  actionDigest: string;
  expiresAt: Timestamp;
  requiredApprovals: 1 | 2;
  approvedBy: Array<string>;
}

export interface EvidenceEnvelope {
  evidenceId: EvidenceId;
  tenantId: TenantId;
  runId: RunId;
  traceId: TraceId;
  timestamp: Timestamp;
  actorId: string;
  action: string;
  policyDecisionId: string;
  inputSha256: string;
  outputSha256: string;
  result: "succeeded" | "failed" | "denied";
}

export interface RunRecord {
  runId: RunId;
  tenantId: TenantId;
  workloadId: WorkloadId;
  state: RunState;
  version: number;
  attempt: number;
  policyVersion: string;
  contractVersion: "v1alpha1";
  contextHash: string;
}

export interface StepResult {
  runId: RunId;
  stepId: string;
  status: "succeeded" | "failed" | "cancelled";
  exitCode: number;
  evidenceIds: Array<EvidenceId>;
}

export interface IntentSpec {
  objective: string;
  missingFields: Array<string>;
  requestedRisk: RiskLevel;
}

export interface ContextItem {
  sourceId: string;
  version: string;
  contentHash: string;
  redactedContent: string;
  validUntil: Timestamp;
}

export interface ContextBundle {
  contextId: string;
  tenantId: TenantId;
  projectId: ProjectId;
  items: Array<ContextItem>;
  contentHash: string;
  tokenCount: number;
}

export interface ToolManifest {
  toolId: string;
  version: string;
  requiredScope: string;
  riskLevel: RiskLevel;
  timeoutSeconds: number;
  idempotent: boolean;
}

export interface GraphStep {
  stepId: string;
  toolId: string;
  dependsOn: Array<string>;
}

export interface RunGraphSpec {
  graphId: string;
  version: string;
  steps: Array<GraphStep>;
  retryBudget: number;
  maxWallTimeSeconds: number;
}

export interface AgentRunSpec {
  runId: RunId;
  tenantId: TenantId;
  projectId: ProjectId;
  workspaceId: WorkspaceId;
  objective: string;
  allowedTools: Array<string>;
  graphRef: string;
  maxWallTimeSeconds: number;
  retryBudget: number;
}

export type ApprovalId = string;

export type CommandId = string;

export type ApprovalMode = "independent-two" | "single-operator";

export interface ApprovalModeView {
  approvalMode: ApprovalMode;
  approvalModeVersion: number;
  changedAt: (Timestamp | null);
}

export interface OperatorDecision {
  decision: "approve" | "reject" | "protective";
  operatorSubject: string;
  selfRequested: boolean;
  decidedAt: Timestamp;
}

export interface ApprovalLogin {
  client_id: "sv-approval";
  nonce: ApprovalNonce;
  redirect_uri: string;
  scope: "openid inv.api";
  prompt: "login";
  max_age: 300;
  response_type: "code";
  code_challenge_method: "S256";
}

export interface ApprovalLoginStart {
  measurementId: string;
  expiresAt: Timestamp;
  login: ApprovalLogin;
}

export interface ApprovalLoginResult {
  measurementId: string;
  clientId: "sv-approval";
  authTime: (number | null);
  amr: Array<string>;
  passed: boolean;
  resultSha256: ActionDigest;
}

export interface SingleChallenge {
  requestId: string;
  nonce: ApprovalNonce;
  expiresAt: Timestamp;
  login: ApprovalLogin;
}

export interface SingleDecisionInput {
  decision: "approve" | "reject" | "protective";
  contentDigest: ActionDigest;
  nonce?: ApprovalNonce;
}

export interface SingleDocumentView {
  documentId: string;
  document: string;
  contentDigest: ActionDigest;
  expiresAt: Timestamp;
  approvalMode: ApprovalMode;
  approvalModeVersion: number;
  requestId: string;
  risk: "normal" | "high" | "protective";
  notBefore: Timestamp;
  operatorDecision: (OperatorDecision | null);
}

export interface ContainmentSuggestionInput {
  operation: "kill" | "drain" | "quarantine";
  nodeId?: NodeId;
  reasonCode: "maintenance" | "incident" | "operator_request";
}

export interface ContainmentSuggestionView {
  suggestionId: string;
  accepted: true;
  applied: false;
}

export type ApprovalNonce = string;

export type ActionDigest = string;

export interface ApprovalChallenge {
  login?: ApprovalLogin;
  requestId?: string;
  approvalId: ApprovalId;
  nonce: ApprovalNonce;
  expiresAt: Timestamp;
}

export interface ApprovalDecisionInput {
  decision: "approve" | "reject";
  nonce: ApprovalNonce;
  actionDigest: ActionDigest;
}

export interface ApprovalView {
  approvalMode?: ApprovalMode;
  approvalModeVersion?: number;
  requestId?: string;
  risk?: "normal" | "high" | "protective";
  notBefore?: Timestamp;
  operatorDecision?: (OperatorDecision | null);
  approvalId: ApprovalId;
  runId: RunId;
  projectId: ProjectId;
  requesterId: string;
  actionDigest: ActionDigest;
  policyVersion: string;
  requiredApprovals: 1 | 2;
  status: "pending" | "approved" | "rejected" | "expired" | "dispatched";
  expiresAt: Timestamp;
  runVersion: number;
  approvedBy?: Array<string>;
}

export interface AuthorizedCommand {
  commandId: CommandId;
  approvalId: ApprovalId;
  runId: RunId;
  tenantId: TenantId;
  projectId: ProjectId;
  actionDigest: ActionDigest;
  policyVersion: string;
  recoveryEpoch: string;
  expiresAt: Timestamp;
}

export type ClaimId = string;

export interface GPUDeviceObservation {
  resourceId: ResourceId;
  deviceId: string;
  vendor: string;
  model: string;
  totalVramBytes: number;
  computeCapability: string;
  driverVersion: string;
  runtimeVersion: string;
  providerVersion: string;
  observationDigest: string;
  healthy: true;
  exclusive: true;
  runtimeCompatible: true;
  deviceRequestDriver: "nvidia";
}

export interface GPUAllocation {
  nodeId: NodeId;
  resourceId: ResourceId;
  leaseId: LeaseId;
  fencingToken: string;
  deviceId: string;
  vramBytes: number;
  providerVersion: string;
  profileVersion: string;
  recoveryEpoch: string;
  observationDigest: string;
  observedAt: Timestamp;
  exclusive: true;
  runtimeCompatible: true;
  healthy: true;
  deviceRequestDriver: "nvidia";
}

export interface SandboxLaunchSpec {
  profileVersion: string;
  imageDigest: string;
  argv: Array<string>;
  workspaceId: WorkspaceId;
  workingDirectory: "/workspace";
  workspaceMode: "ephemeral" | "restored" | "initialized";
  cpuMillis: number;
  memoryBytes: number;
  timeoutSeconds: number;
  pidsLimit: 64;
  userId: 65532;
  network: "none";
  rootfsReadOnly: true;
  capDropAll: true;
  noNewPrivileges: true;
  privileged: false;
  hostAccess: false;
  gpuAllocation?: GPUAllocation;
  workspaceInput?: WorkspaceInput;
  terminal?: TerminalSpec;
}

export interface ExecutionClaim {
  commandId: CommandId;
  claimId: ClaimId;
  runId: RunId;
  tenantId: TenantId;
  projectId: ProjectId;
  nodeId: NodeId;
  actionDigest: ActionDigest;
  planDigest: ActionDigest;
  policyVersion: string;
  profileVersion: string;
  recoveryEpoch: string;
  notAfter: Timestamp;
}

export interface NodeAllocation {
  lease: ResourceLease;
  nodeId: NodeId;
  kind: "cpu" | "memory" | "gpu";
}

export interface NodeExecutionPermit {
  claim: ExecutionClaim;
  launch: SandboxLaunchSpec;
  allocations: Array<NodeAllocation>;
  issuedAt: Timestamp;
}

export interface SignedNodePermit {
  payload: string;
  signature: string;
}

export interface NodeStopReceipt {
  receiptId: string;
  claimId: ClaimId;
  commandId: CommandId;
  tenantId: TenantId;
  projectId: ProjectId;
  runId: RunId;
  nodeId: NodeId;
  recoveryEpoch: string;
  planDigest: ActionDigest;
  containerId: string;
  stopped: true;
  processStarted: boolean;
  exitCode: number;
  reason: "exited" | "timeout" | "cancelled" | "recovered" | "not_started";
  finishedAt: Timestamp;
  allocations: Array<NodeAllocation>;
  output?: NodeOutput;
}

export interface NodeExecutionResult {
  duplicate: boolean;
  receipt: NodeStopReceipt;
  cleanupPending: false;
}

export interface NodePeerPolicy {
  version: number;
  tenantId: TenantId;
  nodeId: NodeId;
  recoveryEpoch: string;
  expiresAt: Timestamp;
  clientFingerprints: Array<string>;
}

export interface EmptyRequest {
}

export interface RunCancelInput {
  expectedVersion: number;
}

export interface NodeProbeInput {
  nonce: string;
}

export interface NodeProbeResult {
  nonce: string;
  tenantId: TenantId;
  nodeId: NodeId;
  recoveryEpoch: string;
  profileVersion: string;
  observedAt: Timestamp;
}

export interface ProblemDetails {
  type: "about:blank";
  title: string;
  status: number;
  code: string;
  category: string;
  detail: string;
  retryable: boolean;
  traceId: TraceId;
  causeRef: (string | null);
  evidenceId: (EvidenceId | null);
}

export interface ConfigurationReadinessView {
  status: "ready" | "blocked";
  unresolvedSettings: Array<"INV_NODE_MTLS_CA_BUNDLE" | "INV_OBJECT_STORE_BUCKET" | "INV_OBJECT_STORE_CREDENTIAL_FILE" | "INV_OBJECT_STORE_ENDPOINT">;
}

export interface ExecutionQueueView {
  observedAt: Timestamp;
  assessment: "no_basis" | "work_waiting";
  waitingCount: number;
  oldestWaitingSeconds: (number | null);
  lastProcessedAt: (Timestamp | null);
}

export interface NodeResourceSnapshot {
  nonce: string;
  tenantId: TenantId;
  nodeId: NodeId;
  recoveryEpoch: string;
  profileVersion: string;
  observedAt: Timestamp;
  sampleMillis: number;
  cpuCapacityMillis: number;
  cpuBusyMillis: number;
  memoryCapacityBytes: number;
  memoryAvailableBytes: number;
  osType: "linux";
  agentVersion: "0.1.0";
  gpuDevices?: Array<GPUDeviceObservation>;
}

export interface NodeChunkInput {
  sha256: string;
  sizeBytes: number;
  offset: number;
  nonce: string;
}

export interface NodeChunkResult {
  sha256: string;
  sizeBytes: number;
  offset: number;
  nonce: string;
  dataBase64: string;
  chunkSha256: string;
}

export interface NodeOutput {
  data: string;
  sha256: string;
  sizeBytes: number;
}

export interface WorkspaceResumeRef {
  resumeId: string;
  checkoutId: string;
  sourceAttempt: number;
  sourceStepId: string;
  stepId: string;
  inputSha256: string;
  inputSizeBytes: number;
  checkpointAttempt: number;
}

export interface WorkspaceInput {
  resumeId?: string;
  stepId: string;
  sha256: string;
  sizeBytes: number;
  dataBase64: string;
  startId?: string;
}

export interface WorkspaceSnapshotFile {
  path: string;
  executable: boolean;
  sha256: string;
  sizeBytes: number;
  dataBase64: string;
}

export interface WorkspaceSnapshot {
  format: "workspace-snapshot:1";
  workspaceId: WorkspaceId;
  directories: Array<string>;
  files: Array<WorkspaceSnapshotFile>;
}

export interface WorkspaceRestoreInput {
  workspaceId: WorkspaceId;
  sourceAttempt: number;
  stepId: string;
  expectedVersion: number;
}

export interface WorkspaceRestoreView {
  runId: RunId;
  restoreId: string;
  workspaceId: WorkspaceId;
  generation: string;
  sha256: string;
  replayed: boolean;
}

export interface WorkspaceCheckoutInput {
  expectedVersion: number;
}

export interface WorkspaceCheckoutView {
  runId: RunId;
  restoreId: string;
  checkoutId: string;
  workspaceId: WorkspaceId;
  generation: string;
  stepId: string;
  sourceAttempt: number;
  checkpointAttempt: number;
  sha256: string;
  replayed: boolean;
}

export interface WorkspacePrepareInput {
  checkoutId: string;
  resumeId: string;
  stepId: string;
  workload: WorkloadSpec;
  expectedVersion: number;
}

export interface WorkspaceEnqueueInput {
  resumeId: string;
  approvalId: ApprovalId;
  expectedVersion: number;
}

export interface ModelRetryPrepareInput {
  cpuMillis: number;
  memoryBytes: number;
  gpuCount: number;
  minVramBytes: number;
  requiredBytes: number;
  maxHostLoad: number;
  runtime: "container";
  policyVersion: string;
  nodeIds?: Array<NodeId>;
  ttlSeconds?: number;
}

export interface ModelRetryPlacementResult {
  runId: RunId;
  nodeId: NodeId;
  snapshotId: string;
  policyVersion: string;
  leases: Array<ResourceLease>;
}

export interface ModelRetryPrepareResult {
  rootRunId: RunId;
  parentRunId: RunId;
  generation: number;
  run: ControlRunView;
  placement: ModelRetryPlacementResult;
  requiresFrozenInputAndApproval: true;
}

export interface ControlRunView {
  runId: RunId;
  tenantId: TenantId;
  projectId: ProjectId;
  state: RunState;
  version: number;
  attempt: number;
}

export interface ControlRunPage {
  items: Array<ControlRunView>;
  nextCursor: (RunId | null);
}

export interface ControlRunDetail {
  runId: RunId;
  tenantId: TenantId;
  projectId: ProjectId;
  state: RunState;
  version: number;
  attempt: number;
  resourceReleasePending: boolean;
}

export interface WorkspaceFrozenFile {
  path: string;
  sizeBytes: number;
  sha256: ActionDigest;
}

export interface WorkspacePrepareResult {
  resumeId: string;
  workload: WorkloadSpec;
  approval: ApprovalView;
  run: ControlRunView;
}

export interface WorkspaceLiveCheckpoint {
  sequence: number;
  stepId: string;
  sha256: string;
  uncollectedExcluded: true;
}

export interface WorkspaceResumptionView {
  resumeUnavailable?: "no_checkpoint" | "checkpoint_unusable" | "unknown";
  businessRun?: boolean;
  liveCheckpoint?: WorkspaceLiveCheckpoint;
  bindingId?: string;
  resumeId: string;
  workload: WorkloadSpec;
  run: ControlRunView;
  approval: (ApprovalView | null);
  frozenFiles: Array<WorkspaceFrozenFile>;
}

export interface WorkspaceEnqueueResult {
  resumeId: string;
  runId: RunId;
  commandId: string;
  accepted: true;
}

export type ShardPlanId = string;

export interface ShardReplacementIntent {
  nodeId: NodeId;
  workload: WorkloadSpec;
}

export interface ShardRecoveryPrepareInput {
  sourcePlanId: ShardPlanId;
  planId: ShardPlanId;
  intents: Array<ShardReplacementIntent>;
}

export interface ShardRecoveryPreparedMember {
  index: number;
  runId: RunId;
  nodeId: NodeId;
  approval: ApprovalView;
}

export interface ShardRecoveryPrepared {
  planId: ShardPlanId;
  sourcePlanId: ShardPlanId;
  generation: number;
  shards: Array<ShardRecoveryPreparedMember>;
}

export interface ShardRecoveryEnqueued {
  planId: ShardPlanId;
  sourcePlanId: ShardPlanId;
  rootPlanId: ShardPlanId;
  generation: number;
  queued: number;
  replayed: boolean;
  parentRunId: RunId;
}

export interface BusinessEditLockInput {
  projectId: ProjectId;
  runId: RunId;
  checkoutId: string;
  expectedVersion: number;
}

export interface BusinessEditLockView {
  lockId: string;
  workspaceId: WorkspaceId;
  runId: RunId;
  contentSha256: string;
  inputSizeBytes: number;
}

export interface BusinessEditLockReleaseView {
  lockId: string;
  releasedAt: string;
}

export interface BusinessBindingInput {
  projectId: ProjectId;
  lockId: string;
  prepare: WorkspacePrepareInput;
}

export interface BusinessApprovalInput {
  approvalId: ApprovalId;
}

export interface BusinessBindingView {
  bindingId: string;
  projectId: ProjectId;
  runId: RunId;
  workspaceId: WorkspaceId;
  lockId: string;
  resumeId: string;
  checkoutId: string;
  recoveryEpoch: string;
  boundRunVersion: number;
  inputSha256: string;
  inputSizeBytes: number;
  approval: ApprovalView;
  state: "frozen" | "approved" | "queued" | "executing" | "settled" | "abandoned";
  run: ControlRunView;
  commandId: (string | null);
  attempt: (number | null);
  stopReceiptId: (string | null);
  deliveryPhase: ("queued" | "uncertain" | "stopped" | null);
  executionConfirmed: boolean;
  evidenceId: (EvidenceId | null);
  releaseAllowed: boolean;
  resourceReleasePending: boolean;
  releasedAt: (string | null);
  workload: WorkloadSpec;
}

export interface OperatorQuarantineReceipt {
  receiptId: string;
  recordedAt: string;
  approvalDigest: string;
  previousStatus: string;
  nodeId: NodeId;
  reasonCode: "maintenance" | "incident" | "operator_request";
  evidence: OperatorQuarantineEvidence;
}

export interface OperatorQuarantineEvidence {
  mode: "quarantine-before-revoke" | "already-revoked";
  certificate: string;
  channelVersion: number;
  stoppedInterval: "after-policy-replacement-without-floor" | "after-container-stop-without-floor" | "no-renewal-in-progress" | "stop-not-confirmed";
  revokedAt?: string;
}

export interface ContainmentInput {
  expectedVersion: number;
  reasonCode: "maintenance" | "incident" | "operator_request";
  approvalId: string;
  quarantine?: OperatorQuarantineEvidence;
}

export interface ContainmentView {
  channelDisabled?: boolean;
  operatorQuarantineReceipt?: OperatorQuarantineReceipt;
  nodeId: (NodeId | null);
  version: number;
  killSwitchActive: boolean;
  nodeStatus: ("online" | "offline" | "draining" | "quarantined" | null);
  activeLeases: number;
  pendingDeliveries: number;
  unsettledRuns: number;
  settled: boolean;
}

export interface ContainmentResult {
  accepted?: boolean;
  applied?: boolean;
  requestId: string;
  operation: "kill" | "clear" | "drain" | "resume" | "quarantine";
  control: ContainmentView;
  approvalId: string;
  quarantineReceipt?: OperatorQuarantineReceipt;
}

export interface ContainmentProposalInput {
  operation: "kill" | "clear" | "drain" | "resume" | "quarantine";
  nodeId: (NodeId | null);
  expectedVersion: number;
  reasonCode: "maintenance" | "incident" | "operator_request";
  quarantine?: OperatorQuarantineEvidence;
}

export interface ContainmentDecisionInput {
  decision: "approve" | "reject";
  contentDigest: string;
  nonce: string;
}

export interface ContainmentApprovalList {
  items: Array<ContainmentApprovalView>;
  truncated: boolean;
}

export interface OperatorQuarantineSource {
  nodeId: NodeId;
  mode: "quarantine-before-revoke" | "already-revoked";
  certificate: string;
  channelVersion: number;
  revokedAt?: string;
}

export interface ContainmentApprovalView {
  approvalMode?: ApprovalMode;
  approvalModeVersion?: number;
  requestId?: string;
  risk?: "normal" | "high" | "protective";
  notBefore?: Timestamp;
  operatorDecision?: (OperatorDecision | null);
  approvalId: string;
  operation: "kill" | "clear" | "drain" | "resume" | "quarantine";
  nodeId: (NodeId | null);
  expectedVersion: number;
  gateVersion: number;
  reasonCode: "maintenance" | "incident" | "operator_request";
  contentDigest: string;
  status: "pending" | "approved" | "rejected" | "consumed";
  expiresAt: string;
  requiredApprovals: 1 | 2;
  quarantine?: OperatorQuarantineEvidence;
  requestedBy?: string;
  currentApprovals?: number;
}

export interface WorkspaceStartRef {
  startId: string;
  stepId: string;
  inputSha256: string;
  inputSizeBytes: number;
  nodeId: NodeId;
  cpuResourceId: ResourceId;
  memoryResourceId: ResourceId;
  profileVersion: string;
  policyVersion: string;
}

export interface WorkspaceStartPrepareInput {
  stepId: string;
  workload: WorkloadSpec;
  expectedVersion: number;
  startId: string;
  snapshotBase64: string;
  targetNodeId: NodeId;
  objective?: string;
}

export interface WorkspaceStartPrepareResult {
  workload: WorkloadSpec;
  approval: ApprovalView;
  run: ControlRunView;
  startId: string;
}

export interface WorkspaceStartView {
  resumeUnavailable?: "no_checkpoint" | "checkpoint_unusable" | "unknown";
  businessRun?: boolean;
  liveCheckpoint?: WorkspaceLiveCheckpoint;
  workload: WorkloadSpec;
  run: ControlRunView;
  approval: (ApprovalView | null);
  frozenFiles: Array<WorkspaceFrozenFile>;
  startId: string;
}

export interface WorkspaceStartEnqueueInput {
  approvalId: ApprovalId;
  expectedVersion: number;
  startId: string;
}

export interface WorkspaceStartEnqueueResult {
  runId: RunId;
  commandId: string;
  accepted: true;
  startId: string;
}

export interface ResultOutputMetadata {
  sha256: string;
  sizeBytes: number;
  verified: true;
}

export interface ResultStopReceipt {
  receiptId: string;
  processStarted: boolean;
  exitCode: number;
  reason: string;
  finishedAt: Timestamp;
}

export interface LongRunGateNode {
  nodeId: NodeId;
  active: number;
}

export interface LongRunGateView {
  closed: boolean;
  version: number;
  confirmed: (number | null);
  active: number;
  lostContact: number;
  latestTotalNotAfter: (Timestamp | null);
  nodes: Array<LongRunGateNode>;
  observedAt: Timestamp;
}

export interface ExecutionNodeLimits {
  nodeId: NodeId;
  maxTimeoutSeconds: number;
  renewable: boolean;
}

export interface ExecutionLimitsView {
  projectId: ProjectId;
  longRunsClosed: boolean;
  nodes: Array<ExecutionNodeLimits>;
  observedAt: Timestamp;
}

export interface WorkspaceStartProfile {
  name: string;
  nodeId: NodeId;
  imageDigests: Array<string>;
  commands: Array<string>;
  maxCpuMillis: number;
  maxMemoryBytes: number;
  maxTimeoutSeconds: number;
  terminalAvailable: boolean;
  terminalBlockedBy: Array<"terminal_disabled" | "renewable_required">;
  renewable: boolean;
  maxSnapshotBytes: number;
  maxContentBytes: number;
}

export interface WorkspaceStartReadiness {
  approvalMode?: ApprovalMode;
  approvalModeVersion?: number;
  projectId: ProjectId;
  workspaceId: WorkspaceId;
  canPrepare: boolean;
  scope: "prepare-request-only-not-execution-approval";
  blockedBy: Array<"execution_stopped" | "workspace_not_ready" | "node_not_in_project" | "node_unavailable" | "node_draining" | "result_storage_unavailable" | "resource_ceiling_reached" | "long_runs_unsupported" | "long_runs_closed" | "short_profile_timeout_exceeded">;
  operatorCommand?: "provision_project_execution";
  requiredApprovals: 1 | 2;
  objectiveRequired: boolean;
  profile: WorkspaceStartProfile;
  observedAt: Timestamp;
}

export interface NodeSlots {
  nodeId: NodeId;
  limit: number;
  usedByProject: number;
}

export interface NodeSlotsView {
  projectId: ProjectId;
  nodes: Array<NodeSlots>;
  observedAt: Timestamp;
}

export interface RunWaiting {
  reason: "not_submitted" | "node_not_assigned" | "node_renewal" | "start_deadline_passed" | "node_long_run_unsupported" | "long_runs_closed" | "node_slots_full" | "node_busy" | "node_short_run_active" | "no_recorded_blocker";
  nodeId: (NodeId | null);
  slots: (NodeSlots | null);
  startNotAfter: (Timestamp | null);
  observedAt: Timestamp;
}

export interface RunLongExecution {
  instanceId: string;
  connectionState: "starting" | "connected" | "lost" | "ended";
  lastConfirmedAt: (Timestamp | null);
  totalNotAfter: (Timestamp | null);
  observedAt: Timestamp;
  stopCause: ("exited" | "total_limit" | "renewal_expired" | "cancelled" | "peer_revoked" | "recovered" | "not_started" | "unknown" | null);
}

export interface RunResultView {
  longRun?: RunLongExecution;
  outcomeUnknownEvidence?: EvidenceEnvelope;
  waiting?: RunWaiting;
  source: "execution-kernel";
  runId: RunId;
  projectId: ProjectId;
  state: RunState;
  version: number;
  attemptCount: number;
  stateUpdatedAt: Timestamp;
  sealed: boolean;
  executionConfirmed: boolean;
  commandId: (string | null);
  nodeId: (NodeId | null);
  stopReceipt: (ResultStopReceipt | null);
  evidence: (EvidenceEnvelope | null);
  completedAt: (Timestamp | null);
  output: (ResultOutputMetadata | null);
  outputAbsentReason: (string | null);
  resourceReleasePending: boolean;
}

export interface ArtifactContentResponse {
  statusCode: 200;
  contentType: "application/octet-stream";
  contentDisposition: "attachment; filename=\"artifact.bin\"";
  artifact: RunArtifactFile;
  contentTypeOptions: "nosniff";
}

export interface ArtifactDownloadMetadata {
  source: "storage-object";
  objectId: string;
  evidenceId: EvidenceId;
  digestHeader: "X-Content-SHA256";
  contentSha256: string;
  contentLength: number;
  contentType: "application/octet-stream";
  contentDisposition: "attachment; filename=\"artifact.bin\"";
  cacheControl: "no-store";
  contentTypeOptions: "nosniff";
}

export interface RunArtifactFile {
  path: string;
  checksumSha256: string;
  byteSize: number;
  verified: true;
  evidenceId: EvidenceId;
}

export interface RunArtifactList {
  source: "execution-kernel";
  runId: RunId;
  completedAt: (Timestamp | null);
  artifacts: Array<RunArtifactFile>;
  count: number;
  verifiedCount: number;
  absentReason: (string | null);
}

export interface RunLogView {
  source: "execution-kernel";
  runId: RunId;
  completedAt: (Timestamp | null);
  stdout: (string | null);
  stderr: (string | null);
  redacted: boolean;
  truncated: (boolean | null);
  absentReason: (string | null);
}

export interface RunAttemptObservation {
  attemptNumber: number;
  startedAt: (Timestamp | null);
  nodeId: (NodeId | null);
  commandId: (string | null);
  stopReceiptId: (string | null);
  exitCode: (number | null);
  reason: (string | null);
  evidenceId: (EvidenceId | null);
}

export interface RunAttemptList {
  source: "execution-kernel";
  runId: RunId;
  attempts: Array<RunAttemptObservation>;
  count: number;
  nextCursor: (number | null);
}

export interface WorkspaceFileEdit {
  path: string;
  expectedSha256: (string | null);
  dataBase64: (string | null);
  executable: boolean;
}

export interface WorkspaceEditInput {
  expectedRevision: number;
  expectedSha256: string;
  changes: Array<WorkspaceFileEdit>;
}

export interface WorkspaceEditView {
  checkoutId: string;
  revision: number;
  sha256: string;
  snapshot: WorkspaceSnapshot;
}

export interface TerminalSpec {
  sessionId: string;
  rows: number;
  columns: number;
  maxInputBytes: number;
  maxOutputBytes: number;
}

export interface TerminalFrameInput {
  sequence: number;
  cursor: number;
  operation: "poll" | "input" | "resize";
  dataBase64: string;
  rows: number;
  columns: number;
  nonce: string;
}

export interface NodeTerminalInput {
  permit: SignedNodePermit;
  frame: TerminalFrameInput;
}

export interface NodeTerminalResult {
  commandId: CommandId;
  sessionId: string;
  sequence: number;
  cursor: number;
  dataBase64: string;
  nonce: string;
}

export interface TerminalTicketInput {
  commandId: CommandId;
}

export interface TerminalTicketAuthFrame {
  ticket: string;
}

export interface TerminalTicketResult {
  ticket: string;
  expiresAt: string;
  sessionId: string;
  websocketPath: string;
}

export interface RemoteGitProposalInput {
  alias: string;
  mode: "pull" | "push";
  commit: string;
  expectedRevision: number;
  expectedSha256: string;
}

export interface RemoteGitVoteInput {
  contentDigest: string;
  decision: "approve" | "reject";
}

export interface RemoteGitFileAddition {
  path: string;
  contents: string;
}

export interface RemoteGitFileDeletion {
  path: string;
}

export interface RemoteGitChanges {
  additions: Array<RemoteGitFileAddition>;
  deletions: Array<RemoteGitFileDeletion>;
}

export interface RemoteGitProposal {
  alias: string;
  mode: "pull" | "push";
  commit: string;
  expectedRevision: number;
  expectedSha256: string;
  repository: string;
  branch: string;
  repositoryFingerprint: string;
  workspaceId: WorkspaceId;
  snapshotSha256: string;
  changes: (RemoteGitChanges | null);
  operationId: string;
  requesterId: string;
  requesterPersonId: string;
  projectId: ProjectId;
  runId: RunId;
  checkoutId: string;
  recoveryEpoch: string;
  gateVersion: number;
  expiresAt: string;
}

export interface RemoteGitVoteView {
  actorId: string;
  decision: "approve" | "reject";
}

export interface RemoteGitObservation {
  commit: string;
  revision?: number;
  sha256: string;
}

export interface RemoteGitView {
  approvalMode?: ApprovalMode;
  approvalModeVersion?: number;
  requestId?: string;
  risk?: "normal" | "high" | "protective";
  notBefore?: Timestamp;
  operatorDecision?: (OperatorDecision | null);
  operationId: string;
  projectId: ProjectId;
  runId: RunId;
  phase: "pending" | "rejected" | "dispatched" | "completed";
  contentDigest: string;
  expiresAt: string;
  requiredApprovals: 1 | 2;
  votes: Array<RemoteGitVoteView>;
  proposal: RemoteGitProposal;
  snapshot: WorkspaceSnapshot;
  result: (RemoteGitObservation | null);
}

export interface TerminalBrowserOutput {
  sessionId: string;
  sequence: number;
  cursor: number;
  text: string;
  outputMode: "redacted-complete-lines";
}

export interface NodeStorageChannel {
  tenant_id: TenantId;
  node_id: NodeId;
  recovery_epoch: string;
  version: number;
  endpoint: string;
  certificate_sha256: string;
}

export interface NodeStorageItem {
  location_id: string;
  version: number;
  relative_path: string;
  byte_size: number;
  checksum_sha256: (string | null);
}

export interface NodeStorageChallenge {
  channel: NodeStorageChannel;
  project_id: ProjectId;
  run_id: RunId;
  contribution_id: string;
  root_version: number;
  catalogued: number;
  items: Array<NodeStorageItem>;
  nonce: string;
  issued_at: number;
  expires_at: number;
}

export interface NodeStorageSampleInput {
  challenge: string;
}

export interface NodeStorageSignedSample {
  payload: string;
  signature: string;
}

export interface NodeStorageRootConfig {
  channel: NodeStorageChannel;
  contribution_id: string;
  root_version: number;
  root: string;
}

export interface RecordedStorageObservation {
  evidenceId: EvidenceId;
  checkId: string;
  observedAt: number;
  integrityVerified: true;
  sampleHealthy: boolean;
  sampled: number;
  mismatches: number;
  unverifiable: number;
  examined: number;
  unsampled: number;
}

export interface StorageObservationView {
  requestId: string;
  tenantId: TenantId;
  projectId: ProjectId;
  runId: RunId;
  contributionId: string;
  status: "pending" | "expired" | "recorded";
  createdAt: string;
  expiresAt: number;
  currentHealth: "unknown";
  operationalAcceptanceAssessed: false;
  observation: (RecordedStorageObservation | null);
}

export interface ApprovalPage {
  items: Array<ApprovalView>;
  nextCursor: (ApprovalId | null);
}

export interface ShardObservedMember {
  index: number;
  runId: RunId;
  nodeId: NodeId;
  phase: "queued" | "uncertain" | "stopped";
  state: RunState;
  evidenceId: (EvidenceId | null);
}

export interface ShardResultMember {
  index: number;
  runId: RunId;
  evidenceId: EvidenceId;
  objectId: string;
  sha256: string;
  sizeBytes: number;
}

export interface ShardObservation {
  planId: ShardPlanId;
  sourcePlanId: (ShardPlanId | null);
  rootPlanId: ShardPlanId;
  generation: number;
  parentRunId: (RunId | null);
  parentState: (RunState | null);
  stateAsOf: (Timestamp | null);
  aggregateManifestSha256: (string | null);
  shardCount: number;
  allPhysicallyStopped: boolean;
  allSucceeded: boolean;
  resultManifest: (Array<ShardResultMember> | null);
  resultManifestSha256: (string | null);
  shards: Array<ShardObservedMember>;
}

export interface ApprovalReviewView {
  approval: ApprovalView;
  workload: (WorkloadSpec | BuildApprovalReviewSummary);
  riskLevel: "L0" | "L1" | "L2";
  policyDigest: ActionDigest;
}

export interface SessionView {
  subjectId: string;
  tenantId: string;
  expiresAt: number;
}

export type ModelId = string;

export interface ModelShard {
  index: number;
  offset: number;
  byteLength: number;
  sha256: string;
}

export interface ModelReplica {
  shardIndex: number;
  locationId: string;
  locationVersion: number;
  nodeId: NodeId;
  state: "unverified" | "verified" | "unavailable";
}

export interface ModelRuntimeCompatibility {
  adapter: string;
  version: string;
  modes: Array<"single-node" | "request-routing" | "data-parallel" | "tensor-parallel" | "pipeline-parallel" | "offload">;
}

export interface ModelManifest {
  modelId: ModelId;
  version: string;
  format: string;
  totalBytes: number;
  contentHash: string;
  shards: Array<ModelShard>;
  replicas: Array<ModelReplica>;
  runtimeCompatibility: Array<ModelRuntimeCompatibility>;
  licensePolicy: string;
  classification: "public" | "internal" | "restricted";
  encryption: "none" | "aes256-gcm";
  keyRef: (string | null);
}

export interface ModelExecutionRef {
  inputId: string;
  runId: RunId;
  modelId: ModelId;
  version: string;
  manifestHash: ActionDigest;
  inputSha256: ActionDigest;
  inputSizeBytes: number;
  nodeId: NodeId;
  adapter: "python-files";
  adapterVersion: "1";
  mode: "single-node";
}

export interface ModelShardLocationObservation {
  shardIndex: number;
  locationId: string;
  locationVersion: number;
  readyNodes: Array<NodeId>;
  materialisable: boolean;
}

export interface ModelExecutionManifestObservation {
  projectId: ProjectId;
  modelId: ModelId;
  version: string;
  manifestHash: string;
  observedAt: Timestamp;
  shards: Array<ModelShard>;
  shardLocations: Array<ModelShardLocationObservation>;
  licensePolicy: string;
  classification: "public" | "internal" | "restricted";
  materialisable: boolean;
  executionAuthorized: false;
  requiresExecutionRevalidation: true;
}

export interface ModelCommitObservation {
  projectId: ProjectId;
  modelId: ModelId;
  version: string;
  manifestHash: string;
  sourceRunId: RunId;
  committedAt: string;
  commitRecoveryEpoch: string;
  format: string;
  totalBytes: number;
  shardCount: number;
  licensePolicy: string;
  classification: "public" | "internal" | "restricted";
  committed: true;
  currentAvailability: "unknown";
  requiresExecutionRevalidation: true;
}

export interface NodeCertificateObservation {
  nodeId: NodeId;
  certificateNotAfter: (Timestamp | null);
  channelEnabled: (boolean | null);
}

export interface NodeCertificateTrustSummary {
  state: "ok" | "renewal-window" | "expired" | "unknown";
  earliestCertificateNotAfter: (Timestamp | null);
  renewalWindowStartsAt: (Timestamp | null);
  secondsUntilEarliestExpiry: (number | null);
}

export interface ProjectNodeObservation {
  nodeId: NodeId;
  status: "online" | "offline" | "draining" | "quarantined";
  lastHeartbeatAt: Timestamp;
  heartbeatAuthenticated: boolean;
}

export interface ProjectNodeListResponse {
  items: Array<ProjectNodeObservation>;
  observedAt: Timestamp;
}

export interface ProjectNodeCertificateObservationResponse {
  source: "execution-kernel";
  scope: "project-node-certificates";
  projectId: ProjectId;
  observedAt: Timestamp;
  complete: boolean;
  items: Array<NodeCertificateObservation>;
  trust: NodeCertificateTrustSummary;
}

export interface NodeStartPermitV2 {
  protocol: 2;
  claim: ExecutionClaim;
  launch: SandboxLaunchSpec;
  allocations: Array<NodeAllocation>;
  instanceId: string;
  leaseWindowSeconds: number;
  issuedAt: Timestamp;
}

export interface SignedNodeStartPermitV2 {
  payload: string;
  signature: string;
}

export interface ExecutionRenewal {
  tenantId: TenantId;
  nodeId: NodeId;
  recoveryEpoch: string;
  runId: RunId;
  commandId: CommandId;
  claimId: ClaimId;
  instanceId: string;
  permitDigest: string;
  sequence: number;
  issuedAt: Timestamp;
  notAfter: Timestamp;
  totalNotAfter: Timestamp;
}

export interface SignedExecutionRenewal {
  keyId: string;
  payload: string;
  signature: string;
}

export interface ExecutionRef {
  commandId: CommandId;
  claimId: ClaimId;
  instanceId: string;
}

export interface NodeCheckpointSupportRequestV2 {
  imageDigest: string;
}

export interface NodeCheckpointSupportResultV2 {
  imageDigest: string;
  supported: boolean;
}

export interface NodeCheckpointRequestV2 {
  commandId: CommandId;
  claimId: ClaimId;
  instanceId: string;
  sequence: number;
}

export interface NodeCheckpointResultV2 {
  commandId: CommandId;
  claimId: ClaimId;
  instanceId: string;
  sequence: number;
  inputSha256: string;
  sha256: string;
  sizeBytes: number;
  dataBase64: string;
}

export interface NodeStartRequestV2 {
  permit: SignedNodeStartPermitV2;
  renewal: SignedExecutionRenewal;
}

export interface NodeRenewRequestV2 {
  items: Array<SignedExecutionRenewal>;
}

export interface NodeStatusRequestV2 {
  items: Array<ExecutionRef>;
}

export interface NodeCancelRequestV2 {
  permit: SignedNodeStartPermitV2;
}

export interface NodeExecutionStatusV2 {
  commandId: CommandId;
  claimId: ClaimId;
  instanceId: string;
  state: "unknown" | "accepted" | "running" | "stopping" | "unconfirmed" | "stopped";
  containerId: (string | null);
  acceptedSequence: number;
  notAfter: (Timestamp | null);
  observedAt: Timestamp;
}

export interface NodeStatusResultV2 {
  items: Array<NodeExecutionStatusV2>;
}

export interface RenewalAck {
  commandId: CommandId;
  instanceId: string;
  sequence: number;
  result: "accepted" | "duplicate" | "stale" | "rejected" | "terminal" | "unavailable";
  state: "unknown" | "accepted" | "running" | "stopping" | "unconfirmed" | "stopped";
  notAfter: (Timestamp | null);
}

export interface NodeRenewResultV2 {
  items: Array<RenewalAck>;
}

export interface NodeStopReportV2 {
  receipt: NodeStopReceipt;
  instanceId: string;
  stopCause: "exited" | "total_limit" | "renewal_expired" | "cancelled" | "peer_revoked" | "recovered" | "not_started" | "unknown";
}

export interface NodeExecutionLimitsV2 {
  maxConcurrent: number;
  maxCpuMillisPerExecution: number;
  totalCpuMillis: number;
  maxMemoryBytesPerExecution: number;
  totalMemoryBytes: number;
  maxWallSeconds: number;
  maxLeaseWindowSeconds: number;
}

export interface NodeExecutionLoadV2 {
  executions: number;
  cpuMillis: number;
  memoryBytes: number;
}

export interface NodeRenewalKeyV2 {
  keyId: string;
  state: "active" | "retiring";
}

export interface NodeCapabilitiesV2 {
  nonce: string;
  tenantId: TenantId;
  nodeId: NodeId;
  recoveryEpoch: string;
  profileVersion: string;
  observedAt: Timestamp;
  protocols: Array<number>;
  renewalKeys: Array<NodeRenewalKeyV2>;
  limits: NodeExecutionLimitsV2;
  active: NodeExecutionLoadV2;
}

export interface NodeTerminalInputV2 {
  permit: SignedNodeStartPermitV2;
  frame: TerminalFrameInput;
}

export interface SupervisorControlRequestV2 {
  nonce: string;
  operation: "renew" | "status";
  renewal: (SignedExecutionRenewal | null);
}

export interface SupervisorControlResultV2 {
  nonce: string;
  instanceId: string;
  sequence: number;
  notAfter: (Timestamp | null);
  state: "running" | "terminal";
  result: "ok" | "accepted" | "duplicate" | "stale" | "rejected" | "terminal";
}

export interface SupervisorExitV2 {
  version: 2;
  commandId: CommandId;
  instanceId: string;
  sequence: number;
  notAfter: (Timestamp | null);
  cause: "exited" | "total_limit" | "renewal_expired" | "cancelled" | "supervisor_error";
  childExitCode: (number | null);
}

export interface ResumeChangeFile {
  sha256: string;
  sizeBytes: number;
  executable: boolean;
  binary: boolean;
  truncated: boolean;
  dataBase64?: string;
}

export interface ResumeFileChange {
  path: string;
  change: "added" | "modified" | "removed";
  before: (ResumeChangeFile | null);
  after: (ResumeChangeFile | null);
  truncated: boolean;
  textDiff?: string;
}

export interface ResumeChangeSource {
  attempt: number;
  stepId: string;
  sha256: string;
}

export interface ResumeDirectoryChange {
  path: string;
  change: "added" | "removed";
}

export interface ResumeApprovalChanges {
  approvalId: ApprovalId;
  actionDigest: string;
  resumeId: string;
  inputSha256: string;
  inputSizeBytes: number;
  comparable: boolean;
  source?: ResumeChangeSource;
  files?: Array<ResumeFileChange>;
  reason?: "source_unavailable" | "source_mismatch";
  directories?: Array<ResumeDirectoryChange>;
}
