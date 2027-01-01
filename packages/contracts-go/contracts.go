// Code generated from core.schema.json; DO NOT EDIT.
package contracts

type NodeId string

type ProjectId string

type WorkspaceId string

type RunId string

type ResourceId string

type LeaseId string

type EvidenceId string

type WorkloadId string

type Timestamp string

type TenantId string

type TraceId string

type RunState string

type RiskLevel string

type NodeRegistration struct {
    NodeId NodeId `json:"nodeId"`
    TenantId TenantId `json:"tenantId"`
    Hostname string `json:"hostname"`
    OsFamily string `json:"osFamily"`
    Architecture string `json:"architecture"`
    AgentVersion string `json:"agentVersion"`
    CsrPem string `json:"csrPem"`
}

type ResourceRequest struct {
    CpuMillis int64 `json:"cpuMillis"`
    MemoryBytes int64 `json:"memoryBytes"`
    GpuCount int64 `json:"gpuCount"`
    MinVramBytes int64 `json:"minVramBytes"`
}

type ResourceOffer struct {
    ResourceId ResourceId `json:"resourceId"`
    Kind string `json:"kind"`
    Capacity int64 `json:"capacity"`
    Offered int64 `json:"offered"`
}

type Heartbeat struct {
    NodeId NodeId `json:"nodeId"`
    ObservedAt Timestamp `json:"observedAt"`
    Sequence int64 `json:"sequence"`
    Status string `json:"status"`
    Resources []ResourceOffer `json:"resources"`
}

type ResourceSnapshot struct {
    SnapshotId string `json:"snapshotId"`
    ObservedAt Timestamp `json:"observedAt"`
    NodeId NodeId `json:"nodeId"`
    Resources []ResourceOffer `json:"resources"`
}

type ResourceUsageMeasurement struct {
    ResourceId ResourceId `json:"resourceId"`
    Kind string `json:"kind"`
    Unit string `json:"unit"`
    Capacity int64 `json:"capacity"`
    Offered int64 `json:"offered"`
    Reserved *int64 `json:"reserved"`
    Spare *int64 `json:"spare"`
    Measured bool `json:"measured"`
    ObservedAt *Timestamp `json:"observedAt"`
}

type NodeResourceUsageResponse struct {
    Source string `json:"source"`
    NodeId NodeId `json:"nodeId"`
    StateAsOf *Timestamp `json:"stateAsOf"`
    Resources []ResourceUsageMeasurement `json:"resources"`
}

type WorkloadSpec struct {
    ApiVersion string `json:"apiVersion"`
    Kind string `json:"kind"`
    WorkloadId WorkloadId `json:"workloadId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    Resources ResourceRequest `json:"resources"`
    ImageDigest string `json:"imageDigest"`
    Command []string `json:"command"`
    TimeoutSeconds int64 `json:"timeoutSeconds"`
    WorkspaceResume *WorkspaceResumeRef `json:"workspaceResume,omitempty"`
    WorkspaceStart *WorkspaceStartRef `json:"workspaceStart,omitempty"`
    TargetNodeId *NodeId `json:"targetNodeId,omitempty"`
    Terminal *TerminalSpec `json:"terminal,omitempty"`
    ModelInput *ModelExecutionRef `json:"modelInput,omitempty"`
}

type BuildSecretRefId string

type BuildCanonicalRelativePath string

type BuildResourceBudget struct {
    CpuMillis int64 `json:"cpuMillis"`
    MemoryBytes int64 `json:"memoryBytes"`
    StorageBytes int64 `json:"storageBytes"`
}

type BuildLeaseFence struct {
    LeaseId LeaseId `json:"leaseId"`
    ResourceId ResourceId `json:"resourceId"`
    FencingToken string `json:"fencingToken"`
    ExpiresAt Timestamp `json:"expiresAt"`
}

type BuildRequest struct {
    ApiVersion string `json:"apiVersion"`
    Kind string `json:"kind"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    SourceCommitSha string `json:"sourceCommitSha"`
    SourceTreeSha string `json:"sourceTreeSha"`
    ContextPath BuildCanonicalRelativePath `json:"contextPath"`
    DockerfilePath BuildCanonicalRelativePath `json:"dockerfilePath"`
    TargetPlatform string `json:"targetPlatform"`
    TargetStage string `json:"targetStage"`
    NetworkPolicyId string `json:"networkPolicyId"`
    CachePolicyId string `json:"cachePolicyId"`
    SecretRefIds []BuildSecretRefId `json:"secretRefIds"`
    TimeoutSeconds int64 `json:"timeoutSeconds"`
}

type BuildPreparationInput struct {
    CheckoutId string `json:"checkoutId"`
    BuildPolicyProfileId string `json:"buildPolicyProfileId"`
    ExpectedRunVersion int64 `json:"expectedRunVersion"`
    RequestedTarget string `json:"requestedTarget"`
}

type BuildEnqueueInput struct {
    ApprovalId ApprovalId `json:"approvalId"`
    ExpectedRunVersion int64 `json:"expectedRunVersion"`
}

type BuildPreparationView struct {
    BuildId string `json:"buildId"`
    RunId RunId `json:"runId"`
    SourceRunId RunId `json:"sourceRunId"`
    ApprovalId ApprovalId `json:"approvalId"`
    RequestDigest ActionDigest `json:"requestDigest"`
    DecisionIdentityDigest ActionDigest `json:"decisionIdentityDigest"`
    Status string `json:"status"`
    ExpiresAt Timestamp `json:"expiresAt"`
}

type BuildApprovalReviewSummary struct {
    Kind string `json:"kind"`
    Target string `json:"target"`
    RiskLevel string `json:"riskLevel"`
    ProfileId string `json:"profileId"`
    ProfileVersion int64 `json:"profileVersion"`
    SourceRevision int64 `json:"sourceRevision"`
    ContextDigest ActionDigest `json:"contextDigest"`
    DockerfileDigest ActionDigest `json:"dockerfileDigest"`
    NetworkMode string `json:"networkMode"`
    CacheMode string `json:"cacheMode"`
    UsesSecrets bool `json:"usesSecrets"`
    SecretCount int64 `json:"secretCount"`
}

type BuildPlan struct {
    ApiVersion string `json:"apiVersion"`
    Kind string `json:"kind"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    TraceId TraceId `json:"traceId"`
    RequestDigest string `json:"requestDigest"`
    ActionDigest string `json:"actionDigest"`
    PolicyDecisionId string `json:"policyDecisionId"`
    PolicyVersion string `json:"policyVersion"`
    PolicyExpiresAt Timestamp `json:"policyExpiresAt"`
    BuildSessionId *string `json:"buildSessionId,omitempty"`
    BuilderInstanceId string `json:"builderInstanceId"`
    BuilderProfileId string `json:"builderProfileId"`
    BuilderObservationDigest string `json:"builderObservationDigest"`
    RecoveryEpoch int64 `json:"recoveryEpoch"`
    Rootless bool `json:"rootless"`
    Privileged bool `json:"privileged"`
    HostAccess bool `json:"hostAccess"`
    NetworkMode string `json:"networkMode"`
    NetworkPolicyId string `json:"networkPolicyId"`
    EgressAllowlistDigest string `json:"egressAllowlistDigest"`
    Devices []string `json:"devices"`
    Binds []string `json:"binds"`
    Budget BuildResourceBudget `json:"budget"`
    Lease BuildLeaseFence `json:"lease"`
    CacheNamespaceDigest string `json:"cacheNamespaceDigest"`
    SecretRefsDigest string `json:"secretRefsDigest"`
    ResolvedBaseImageDigests []string `json:"resolvedBaseImageDigests"`
}

type BuildDaemonIdentity struct {
    Pid int64 `json:"pid"`
    ProcessUid int64 `json:"processUid"`
    ProcessStartTicks int64 `json:"processStartTicks"`
    Comm string `json:"comm"`
}

type BuildIsolationObservation struct {
    UserNamespace bool `json:"userNamespace"`
    SeccompMode string `json:"seccompMode"`
    Lsm string `json:"lsm"`
    NoNewPrivileges bool `json:"noNewPrivileges"`
    CgroupMode string `json:"cgroupMode"`
}

type BuildHealthFieldSources struct {
    DaemonIdentity string `json:"daemonIdentity"`
    RuntimeIdentity string `json:"runtimeIdentity"`
    Rootless string `json:"rootless"`
    Privileged string `json:"privileged"`
    HostAccess string `json:"hostAccess"`
    Entitlements string `json:"entitlements"`
    Devices string `json:"devices"`
    Binds string `json:"binds"`
    UserNamespace string `json:"userNamespace"`
    SeccompMode string `json:"seccompMode"`
    Lsm string `json:"lsm"`
    NoNewPrivileges string `json:"noNewPrivileges"`
    CgroupMode string `json:"cgroupMode"`
}

type BuildProviderHealthReceipt struct {
    SchemaVersion string `json:"schemaVersion"`
    WriterKind string `json:"writerKind"`
    NodeId NodeId `json:"nodeId"`
    BuilderInstanceId string `json:"builderInstanceId"`
    BuilderProfileId string `json:"builderProfileId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    ObservedAt Timestamp `json:"observedAt"`
    RuntimeIdentity string `json:"runtimeIdentity"`
    DaemonIdentity BuildDaemonIdentity `json:"daemonIdentity"`
    Rootless bool `json:"rootless"`
    Privileged bool `json:"privileged"`
    HostAccess bool `json:"hostAccess"`
    Entitlements []string `json:"entitlements"`
    Devices []string `json:"devices"`
    Binds []string `json:"binds"`
    BuildkitVersion string `json:"buildkitVersion"`
    RootlesskitVersion string `json:"rootlesskitVersion"`
    Isolation BuildIsolationObservation `json:"isolation"`
    FieldSources BuildHealthFieldSources `json:"fieldSources"`
}

type BuildPhysicalCleanupReceipt struct {
    SchemaVersion string `json:"schemaVersion"`
    WriterKind string `json:"writerKind"`
    BuildSessionId string `json:"buildSessionId"`
    NodeId NodeId `json:"nodeId"`
    ResourceId ResourceId `json:"resourceId"`
    LeaseId LeaseId `json:"leaseId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    DaemonIdentity BuildDaemonIdentity `json:"daemonIdentity"`
    StopResult string `json:"stopResult"`
    PartialExportDisposition *string `json:"partialExportDisposition"`
    CacheDisposition string `json:"cacheDisposition"`
    BuilderClaimReleased bool `json:"builderClaimReleased"`
    CgroupRemoved bool `json:"cgroupRemoved"`
    VerifiedAt Timestamp `json:"verifiedAt"`
}

type BuildQuarantineRequest struct {
    SchemaVersion string `json:"schemaVersion"`
    RequestId string `json:"requestId"`
    TenantId TenantId `json:"tenantId"`
    NodeId NodeId `json:"nodeId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    Scope string `json:"scope"`
    BuildSessionId string `json:"buildSessionId"`
    LeaseId LeaseId `json:"leaseId"`
    ResourceId ResourceId `json:"resourceId"`
    DecisionId string `json:"decisionId"`
    BindingDigest string `json:"bindingDigest"`
    DaemonIdentity BuildDaemonIdentity `json:"daemonIdentity"`
    ReasonCode string `json:"reasonCode"`
    RequestedAt Timestamp `json:"requestedAt"`
}

type BuildQuarantineReceipt struct {
    SchemaVersion string `json:"schemaVersion"`
    WriterKind string `json:"writerKind"`
    RequestId string `json:"requestId"`
    TenantId TenantId `json:"tenantId"`
    NodeId NodeId `json:"nodeId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    Scope string `json:"scope"`
    BuildSessionId string `json:"buildSessionId"`
    LeaseId LeaseId `json:"leaseId"`
    ResourceId ResourceId `json:"resourceId"`
    DecisionId string `json:"decisionId"`
    BindingDigest string `json:"bindingDigest"`
    DaemonIdentity BuildDaemonIdentity `json:"daemonIdentity"`
    ReasonCode string `json:"reasonCode"`
    RequestedAt Timestamp `json:"requestedAt"`
    RecordedAt Timestamp `json:"recordedAt"`
    Durable bool `json:"durable"`
    Replayed bool `json:"replayed"`
}

type BuildCleanupReceipt struct {
    LeaseReleased bool `json:"leaseReleased"`
    BuilderClaimReleased bool `json:"builderClaimReleased"`
    CgroupRemoved bool `json:"cgroupRemoved"`
    CacheDisposition string `json:"cacheDisposition"`
    VerifiedAt Timestamp `json:"verifiedAt"`
    PhysicalReceipt *BuildPhysicalCleanupReceipt `json:"physicalReceipt,omitempty"`
    PhysicalReceiptDigest *string `json:"physicalReceiptDigest,omitempty"`
}

type BuildDispatchCompletedPayload struct {
    DecisionId string `json:"decisionId"`
    BindingDigest string `json:"bindingDigest"`
    ResourceId ResourceId `json:"resourceId"`
    LeaseId LeaseId `json:"leaseId"`
    EvidenceId EvidenceId `json:"evidenceId"`
    EvidenceDigest string `json:"evidenceDigest"`
}

type BuildAuditEvent struct {
    Event string `json:"event"`
    TraceId TraceId `json:"traceId"`
    Timestamp Timestamp `json:"timestamp"`
    DecisionId string `json:"decisionId"`
    InputDigest string `json:"inputDigest"`
    OutputDigest *string `json:"outputDigest"`
}

type BuildResult string

type BuildReceipt struct {
    ApiVersion string `json:"apiVersion"`
    Kind string `json:"kind"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    TraceId TraceId `json:"traceId"`
    PlanDigest string `json:"planDigest"`
    SourceCommitSha string `json:"sourceCommitSha"`
    SourceTreeSha string `json:"sourceTreeSha"`
    OutputImageDigest *string `json:"outputImageDigest"`
    OutputConfigDigest *string `json:"outputConfigDigest"`
    SbomEvidenceDigest *string `json:"sbomEvidenceDigest"`
    ScanEvidenceDigest *string `json:"scanEvidenceDigest"`
    CacheInputDigest string `json:"cacheInputDigest"`
    CacheOutputDigest *string `json:"cacheOutputDigest"`
    NetworkSummaryDigest string `json:"networkSummaryDigest"`
    StartedAt Timestamp `json:"startedAt"`
    FinishedAt Timestamp `json:"finishedAt"`
    Result BuildResult `json:"result"`
    Cleanup BuildCleanupReceipt `json:"cleanup"`
    AuditEvents []BuildAuditEvent `json:"auditEvents"`
}

type ResourceLease struct {
    LeaseId LeaseId `json:"leaseId"`
    TenantId TenantId `json:"tenantId"`
    RunId RunId `json:"runId"`
    ResourceId ResourceId `json:"resourceId"`
    Amount int64 `json:"amount"`
    FencingToken string `json:"fencingToken"`
    GrantedAt Timestamp `json:"grantedAt"`
    ExpiresAt Timestamp `json:"expiresAt"`
}

type PolicyDecision struct {
    ApprovalMode *ApprovalMode `json:"approvalMode,omitempty"`
    ApprovalModeVersion *int64 `json:"approvalModeVersion,omitempty"`
    DecisionId string `json:"decisionId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    SubjectId string `json:"subjectId"`
    Effect string `json:"effect"`
    RiskLevel RiskLevel `json:"riskLevel"`
    ActionDigest string `json:"actionDigest"`
    ExpiresAt Timestamp `json:"expiresAt"`
    RequiredApprovals int64 `json:"requiredApprovals"`
    ApprovedBy []string `json:"approvedBy"`
}

type EvidenceEnvelope struct {
    EvidenceId EvidenceId `json:"evidenceId"`
    TenantId TenantId `json:"tenantId"`
    RunId RunId `json:"runId"`
    TraceId TraceId `json:"traceId"`
    Timestamp Timestamp `json:"timestamp"`
    ActorId string `json:"actorId"`
    Action string `json:"action"`
    PolicyDecisionId string `json:"policyDecisionId"`
    InputSha256 string `json:"inputSha256"`
    OutputSha256 string `json:"outputSha256"`
    Result string `json:"result"`
}

type RunRecord struct {
    RunId RunId `json:"runId"`
    TenantId TenantId `json:"tenantId"`
    WorkloadId WorkloadId `json:"workloadId"`
    State RunState `json:"state"`
    Version int64 `json:"version"`
    Attempt int64 `json:"attempt"`
    PolicyVersion string `json:"policyVersion"`
    ContractVersion string `json:"contractVersion"`
    ContextHash string `json:"contextHash"`
}

type StepResult struct {
    RunId RunId `json:"runId"`
    StepId string `json:"stepId"`
    Status string `json:"status"`
    ExitCode int64 `json:"exitCode"`
    EvidenceIds []EvidenceId `json:"evidenceIds"`
}

type IntentSpec struct {
    Objective string `json:"objective"`
    MissingFields []string `json:"missingFields"`
    RequestedRisk RiskLevel `json:"requestedRisk"`
}

type ContextItem struct {
    SourceId string `json:"sourceId"`
    Version string `json:"version"`
    ContentHash string `json:"contentHash"`
    RedactedContent string `json:"redactedContent"`
    ValidUntil Timestamp `json:"validUntil"`
}

type ContextBundle struct {
    ContextId string `json:"contextId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    Items []ContextItem `json:"items"`
    ContentHash string `json:"contentHash"`
    TokenCount int64 `json:"tokenCount"`
}

type ToolManifest struct {
    ToolId string `json:"toolId"`
    Version string `json:"version"`
    RequiredScope string `json:"requiredScope"`
    RiskLevel RiskLevel `json:"riskLevel"`
    TimeoutSeconds int64 `json:"timeoutSeconds"`
    Idempotent bool `json:"idempotent"`
}

type GraphStep struct {
    StepId string `json:"stepId"`
    ToolId string `json:"toolId"`
    DependsOn []string `json:"dependsOn"`
}

type RunGraphSpec struct {
    GraphId string `json:"graphId"`
    Version string `json:"version"`
    Steps []GraphStep `json:"steps"`
    RetryBudget int64 `json:"retryBudget"`
    MaxWallTimeSeconds int64 `json:"maxWallTimeSeconds"`
}

type AgentRunSpec struct {
    RunId RunId `json:"runId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    Objective string `json:"objective"`
    AllowedTools []string `json:"allowedTools"`
    GraphRef string `json:"graphRef"`
    MaxWallTimeSeconds int64 `json:"maxWallTimeSeconds"`
    RetryBudget int64 `json:"retryBudget"`
}

type ApprovalId string

type CommandId string

type ApprovalMode string

type ApprovalModeView struct {
    ApprovalMode ApprovalMode `json:"approvalMode"`
    ApprovalModeVersion int64 `json:"approvalModeVersion"`
    ChangedAt *Timestamp `json:"changedAt"`
}

type OperatorDecision struct {
    Decision string `json:"decision"`
    OperatorSubject string `json:"operatorSubject"`
    SelfRequested bool `json:"selfRequested"`
    DecidedAt Timestamp `json:"decidedAt"`
}

type ApprovalLogin struct {
    Client_id string `json:"client_id"`
    Nonce ApprovalNonce `json:"nonce"`
    Redirect_uri string `json:"redirect_uri"`
    Scope string `json:"scope"`
    Prompt string `json:"prompt"`
    Max_age int64 `json:"max_age"`
    Response_type string `json:"response_type"`
    Code_challenge_method string `json:"code_challenge_method"`
}

type ApprovalLoginStart struct {
    MeasurementId string `json:"measurementId"`
    ExpiresAt Timestamp `json:"expiresAt"`
    Login ApprovalLogin `json:"login"`
}

type ApprovalLoginResult struct {
    MeasurementId string `json:"measurementId"`
    ClientId string `json:"clientId"`
    AuthTime *int64 `json:"authTime"`
    Amr []string `json:"amr"`
    Passed bool `json:"passed"`
    ResultSha256 ActionDigest `json:"resultSha256"`
}

type SingleChallenge struct {
    RequestId string `json:"requestId"`
    Nonce ApprovalNonce `json:"nonce"`
    ExpiresAt Timestamp `json:"expiresAt"`
    Login ApprovalLogin `json:"login"`
}

type SingleDecisionInput struct {
    Decision string `json:"decision"`
    ContentDigest ActionDigest `json:"contentDigest"`
    Nonce *ApprovalNonce `json:"nonce,omitempty"`
}

type SingleDocumentView struct {
    DocumentId string `json:"documentId"`
    Document string `json:"document"`
    ContentDigest ActionDigest `json:"contentDigest"`
    ExpiresAt Timestamp `json:"expiresAt"`
    ApprovalMode ApprovalMode `json:"approvalMode"`
    ApprovalModeVersion int64 `json:"approvalModeVersion"`
    RequestId string `json:"requestId"`
    Risk string `json:"risk"`
    NotBefore Timestamp `json:"notBefore"`
    OperatorDecision *OperatorDecision `json:"operatorDecision"`
}

type ContainmentSuggestionInput struct {
    Operation string `json:"operation"`
    NodeId *NodeId `json:"nodeId,omitempty"`
    ReasonCode string `json:"reasonCode"`
}

type ContainmentSuggestionView struct {
    SuggestionId string `json:"suggestionId"`
    Accepted bool `json:"accepted"`
    Applied bool `json:"applied"`
}

type ApprovalNonce string

type ActionDigest string

type ApprovalChallenge struct {
    Login *ApprovalLogin `json:"login,omitempty"`
    RequestId *string `json:"requestId,omitempty"`
    ApprovalId ApprovalId `json:"approvalId"`
    Nonce ApprovalNonce `json:"nonce"`
    ExpiresAt Timestamp `json:"expiresAt"`
}

type ApprovalDecisionInput struct {
    Decision string `json:"decision"`
    Nonce ApprovalNonce `json:"nonce"`
    ActionDigest ActionDigest `json:"actionDigest"`
}

type ApprovalView struct {
    ApprovalMode *ApprovalMode `json:"approvalMode,omitempty"`
    ApprovalModeVersion *int64 `json:"approvalModeVersion,omitempty"`
    RequestId *string `json:"requestId,omitempty"`
    Risk *string `json:"risk,omitempty"`
    NotBefore *Timestamp `json:"notBefore,omitempty"`
    OperatorDecision **OperatorDecision `json:"operatorDecision,omitempty"`
    ApprovalId ApprovalId `json:"approvalId"`
    RunId RunId `json:"runId"`
    ProjectId ProjectId `json:"projectId"`
    RequesterId string `json:"requesterId"`
    ActionDigest ActionDigest `json:"actionDigest"`
    PolicyVersion string `json:"policyVersion"`
    RequiredApprovals int64 `json:"requiredApprovals"`
    Status string `json:"status"`
    ExpiresAt Timestamp `json:"expiresAt"`
    RunVersion int64 `json:"runVersion"`
    ApprovedBy *[]string `json:"approvedBy,omitempty"`
}

type AuthorizedCommand struct {
    CommandId CommandId `json:"commandId"`
    ApprovalId ApprovalId `json:"approvalId"`
    RunId RunId `json:"runId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    ActionDigest ActionDigest `json:"actionDigest"`
    PolicyVersion string `json:"policyVersion"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    ExpiresAt Timestamp `json:"expiresAt"`
}

type ClaimId string

type GPUDeviceObservation struct {
    ResourceId ResourceId `json:"resourceId"`
    DeviceId string `json:"deviceId"`
    Vendor string `json:"vendor"`
    Model string `json:"model"`
    TotalVramBytes int64 `json:"totalVramBytes"`
    ComputeCapability string `json:"computeCapability"`
    DriverVersion string `json:"driverVersion"`
    RuntimeVersion string `json:"runtimeVersion"`
    ProviderVersion string `json:"providerVersion"`
    ObservationDigest string `json:"observationDigest"`
    Healthy bool `json:"healthy"`
    Exclusive bool `json:"exclusive"`
    RuntimeCompatible bool `json:"runtimeCompatible"`
    DeviceRequestDriver string `json:"deviceRequestDriver"`
}

type GPUAllocation struct {
    NodeId NodeId `json:"nodeId"`
    ResourceId ResourceId `json:"resourceId"`
    LeaseId LeaseId `json:"leaseId"`
    FencingToken string `json:"fencingToken"`
    DeviceId string `json:"deviceId"`
    VramBytes int64 `json:"vramBytes"`
    ProviderVersion string `json:"providerVersion"`
    ProfileVersion string `json:"profileVersion"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    ObservationDigest string `json:"observationDigest"`
    ObservedAt Timestamp `json:"observedAt"`
    Exclusive bool `json:"exclusive"`
    RuntimeCompatible bool `json:"runtimeCompatible"`
    Healthy bool `json:"healthy"`
    DeviceRequestDriver string `json:"deviceRequestDriver"`
}

type SandboxLaunchSpec struct {
    ProfileVersion string `json:"profileVersion"`
    ImageDigest string `json:"imageDigest"`
    Argv []string `json:"argv"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    WorkingDirectory string `json:"workingDirectory"`
    WorkspaceMode string `json:"workspaceMode"`
    CpuMillis int64 `json:"cpuMillis"`
    MemoryBytes int64 `json:"memoryBytes"`
    TimeoutSeconds int64 `json:"timeoutSeconds"`
    PidsLimit int64 `json:"pidsLimit"`
    UserId int64 `json:"userId"`
    Network string `json:"network"`
    RootfsReadOnly bool `json:"rootfsReadOnly"`
    CapDropAll bool `json:"capDropAll"`
    NoNewPrivileges bool `json:"noNewPrivileges"`
    Privileged bool `json:"privileged"`
    HostAccess bool `json:"hostAccess"`
    GpuAllocation *GPUAllocation `json:"gpuAllocation,omitempty"`
    WorkspaceInput *WorkspaceInput `json:"workspaceInput,omitempty"`
    Terminal *TerminalSpec `json:"terminal,omitempty"`
}

type ExecutionClaim struct {
    CommandId CommandId `json:"commandId"`
    ClaimId ClaimId `json:"claimId"`
    RunId RunId `json:"runId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    NodeId NodeId `json:"nodeId"`
    ActionDigest ActionDigest `json:"actionDigest"`
    PlanDigest ActionDigest `json:"planDigest"`
    PolicyVersion string `json:"policyVersion"`
    ProfileVersion string `json:"profileVersion"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    NotAfter Timestamp `json:"notAfter"`
}

type NodeAllocation struct {
    Lease ResourceLease `json:"lease"`
    NodeId NodeId `json:"nodeId"`
    Kind string `json:"kind"`
}

type NodeExecutionPermit struct {
    Claim ExecutionClaim `json:"claim"`
    Launch SandboxLaunchSpec `json:"launch"`
    Allocations []NodeAllocation `json:"allocations"`
    IssuedAt Timestamp `json:"issuedAt"`
}

type SignedNodePermit struct {
    Payload string `json:"payload"`
    Signature string `json:"signature"`
}

type NodeStopReceipt struct {
    ReceiptId string `json:"receiptId"`
    ClaimId ClaimId `json:"claimId"`
    CommandId CommandId `json:"commandId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    RunId RunId `json:"runId"`
    NodeId NodeId `json:"nodeId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    PlanDigest ActionDigest `json:"planDigest"`
    ContainerId string `json:"containerId"`
    Stopped bool `json:"stopped"`
    ProcessStarted bool `json:"processStarted"`
    ExitCode int64 `json:"exitCode"`
    Reason string `json:"reason"`
    FinishedAt Timestamp `json:"finishedAt"`
    Allocations []NodeAllocation `json:"allocations"`
    Output *NodeOutput `json:"output,omitempty"`
}

type NodeExecutionResult struct {
    Duplicate bool `json:"duplicate"`
    Receipt NodeStopReceipt `json:"receipt"`
    CleanupPending bool `json:"cleanupPending"`
}

type NodePeerPolicy struct {
    Version int64 `json:"version"`
    TenantId TenantId `json:"tenantId"`
    NodeId NodeId `json:"nodeId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    ExpiresAt Timestamp `json:"expiresAt"`
    ClientFingerprints []string `json:"clientFingerprints"`
}

type EmptyRequest struct {
}

type RunCancelInput struct {
    ExpectedVersion int64 `json:"expectedVersion"`
}

type NodeProbeInput struct {
    Nonce string `json:"nonce"`
}

type NodeProbeResult struct {
    Nonce string `json:"nonce"`
    TenantId TenantId `json:"tenantId"`
    NodeId NodeId `json:"nodeId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    ProfileVersion string `json:"profileVersion"`
    ObservedAt Timestamp `json:"observedAt"`
}

type ProblemDetails struct {
    Type string `json:"type"`
    Title string `json:"title"`
    Status int64 `json:"status"`
    Code string `json:"code"`
    Category string `json:"category"`
    Detail string `json:"detail"`
    Retryable bool `json:"retryable"`
    TraceId TraceId `json:"traceId"`
    CauseRef *string `json:"causeRef"`
    EvidenceId *EvidenceId `json:"evidenceId"`
}

type ConfigurationReadinessView struct {
    Status string `json:"status"`
    UnresolvedSettings []string `json:"unresolvedSettings"`
}

type ExecutionQueueView struct {
    ObservedAt Timestamp `json:"observedAt"`
    Assessment string `json:"assessment"`
    WaitingCount int64 `json:"waitingCount"`
    OldestWaitingSeconds *int64 `json:"oldestWaitingSeconds"`
    LastProcessedAt *Timestamp `json:"lastProcessedAt"`
}

type NodeResourceSnapshot struct {
    Nonce string `json:"nonce"`
    TenantId TenantId `json:"tenantId"`
    NodeId NodeId `json:"nodeId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    ProfileVersion string `json:"profileVersion"`
    ObservedAt Timestamp `json:"observedAt"`
    SampleMillis int64 `json:"sampleMillis"`
    CpuCapacityMillis int64 `json:"cpuCapacityMillis"`
    CpuBusyMillis int64 `json:"cpuBusyMillis"`
    MemoryCapacityBytes int64 `json:"memoryCapacityBytes"`
    MemoryAvailableBytes int64 `json:"memoryAvailableBytes"`
    OsType string `json:"osType"`
    AgentVersion string `json:"agentVersion"`
    GpuDevices *[]GPUDeviceObservation `json:"gpuDevices,omitempty"`
}

type NodeChunkInput struct {
    Sha256 string `json:"sha256"`
    SizeBytes int64 `json:"sizeBytes"`
    Offset int64 `json:"offset"`
    Nonce string `json:"nonce"`
}

type NodeChunkResult struct {
    Sha256 string `json:"sha256"`
    SizeBytes int64 `json:"sizeBytes"`
    Offset int64 `json:"offset"`
    Nonce string `json:"nonce"`
    DataBase64 string `json:"dataBase64"`
    ChunkSha256 string `json:"chunkSha256"`
}

type NodeOutput struct {
    Data string `json:"data"`
    Sha256 string `json:"sha256"`
    SizeBytes int64 `json:"sizeBytes"`
}

type WorkspaceResumeRef struct {
    ResumeId string `json:"resumeId"`
    CheckoutId string `json:"checkoutId"`
    SourceAttempt int64 `json:"sourceAttempt"`
    SourceStepId string `json:"sourceStepId"`
    StepId string `json:"stepId"`
    InputSha256 string `json:"inputSha256"`
    InputSizeBytes int64 `json:"inputSizeBytes"`
    CheckpointAttempt int64 `json:"checkpointAttempt"`
}

type WorkspaceInput struct {
    ResumeId *string `json:"resumeId,omitempty"`
    StepId string `json:"stepId"`
    Sha256 string `json:"sha256"`
    SizeBytes int64 `json:"sizeBytes"`
    DataBase64 string `json:"dataBase64"`
    StartId *string `json:"startId,omitempty"`
}

type WorkspaceSnapshotFile struct {
    Path string `json:"path"`
    Executable bool `json:"executable"`
    Sha256 string `json:"sha256"`
    SizeBytes int64 `json:"sizeBytes"`
    DataBase64 string `json:"dataBase64"`
}

type WorkspaceSnapshot struct {
    Format string `json:"format"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    Directories []string `json:"directories"`
    Files []WorkspaceSnapshotFile `json:"files"`
}

type WorkspaceRestoreInput struct {
    WorkspaceId WorkspaceId `json:"workspaceId"`
    SourceAttempt int64 `json:"sourceAttempt"`
    StepId string `json:"stepId"`
    ExpectedVersion int64 `json:"expectedVersion"`
}

type WorkspaceRestoreView struct {
    RunId RunId `json:"runId"`
    RestoreId string `json:"restoreId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    Generation string `json:"generation"`
    Sha256 string `json:"sha256"`
    Replayed bool `json:"replayed"`
}

type WorkspaceCheckoutInput struct {
    ExpectedVersion int64 `json:"expectedVersion"`
}

type WorkspaceCheckoutView struct {
    RunId RunId `json:"runId"`
    RestoreId string `json:"restoreId"`
    CheckoutId string `json:"checkoutId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    Generation string `json:"generation"`
    StepId string `json:"stepId"`
    SourceAttempt int64 `json:"sourceAttempt"`
    CheckpointAttempt int64 `json:"checkpointAttempt"`
    Sha256 string `json:"sha256"`
    Replayed bool `json:"replayed"`
}

type WorkspacePrepareInput struct {
    CheckoutId string `json:"checkoutId"`
    ResumeId string `json:"resumeId"`
    StepId string `json:"stepId"`
    Workload WorkloadSpec `json:"workload"`
    ExpectedVersion int64 `json:"expectedVersion"`
}

type WorkspaceEnqueueInput struct {
    ResumeId string `json:"resumeId"`
    ApprovalId ApprovalId `json:"approvalId"`
    ExpectedVersion int64 `json:"expectedVersion"`
}

type ModelRetryPrepareInput struct {
    CpuMillis int64 `json:"cpuMillis"`
    MemoryBytes int64 `json:"memoryBytes"`
    GpuCount int64 `json:"gpuCount"`
    MinVramBytes int64 `json:"minVramBytes"`
    RequiredBytes int64 `json:"requiredBytes"`
    MaxHostLoad float64 `json:"maxHostLoad"`
    Runtime string `json:"runtime"`
    PolicyVersion string `json:"policyVersion"`
    NodeIds *[]NodeId `json:"nodeIds,omitempty"`
    TtlSeconds *int64 `json:"ttlSeconds,omitempty"`
}

type ModelRetryPlacementResult struct {
    RunId RunId `json:"runId"`
    NodeId NodeId `json:"nodeId"`
    SnapshotId string `json:"snapshotId"`
    PolicyVersion string `json:"policyVersion"`
    Leases []ResourceLease `json:"leases"`
}

type ModelRetryPrepareResult struct {
    RootRunId RunId `json:"rootRunId"`
    ParentRunId RunId `json:"parentRunId"`
    Generation int64 `json:"generation"`
    Run ControlRunView `json:"run"`
    Placement ModelRetryPlacementResult `json:"placement"`
    RequiresFrozenInputAndApproval bool `json:"requiresFrozenInputAndApproval"`
}

type ControlRunView struct {
    RunId RunId `json:"runId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    State RunState `json:"state"`
    Version int64 `json:"version"`
    Attempt int64 `json:"attempt"`
}

type ControlRunPage struct {
    Items []ControlRunView `json:"items"`
    NextCursor *RunId `json:"nextCursor"`
}

type ControlRunDetail struct {
    RunId RunId `json:"runId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    State RunState `json:"state"`
    Version int64 `json:"version"`
    Attempt int64 `json:"attempt"`
    ResourceReleasePending bool `json:"resourceReleasePending"`
}

type WorkspaceFrozenFile struct {
    Path string `json:"path"`
    SizeBytes int64 `json:"sizeBytes"`
    Sha256 ActionDigest `json:"sha256"`
}

type WorkspacePrepareResult struct {
    ResumeId string `json:"resumeId"`
    Workload WorkloadSpec `json:"workload"`
    Approval ApprovalView `json:"approval"`
    Run ControlRunView `json:"run"`
}

type WorkspaceLiveCheckpoint struct {
    Sequence int64 `json:"sequence"`
    StepId string `json:"stepId"`
    Sha256 string `json:"sha256"`
    UncollectedExcluded bool `json:"uncollectedExcluded"`
}

type WorkspaceResumptionView struct {
    ResumeUnavailable *string `json:"resumeUnavailable,omitempty"`
    BusinessRun *bool `json:"businessRun,omitempty"`
    LiveCheckpoint *WorkspaceLiveCheckpoint `json:"liveCheckpoint,omitempty"`
    BindingId *string `json:"bindingId,omitempty"`
    ResumeId string `json:"resumeId"`
    Workload WorkloadSpec `json:"workload"`
    Run ControlRunView `json:"run"`
    Approval *ApprovalView `json:"approval"`
    FrozenFiles []WorkspaceFrozenFile `json:"frozenFiles"`
}

type WorkspaceEnqueueResult struct {
    ResumeId string `json:"resumeId"`
    RunId RunId `json:"runId"`
    CommandId string `json:"commandId"`
    Accepted bool `json:"accepted"`
}

type ShardPlanId string

type ShardReplacementIntent struct {
    NodeId NodeId `json:"nodeId"`
    Workload WorkloadSpec `json:"workload"`
}

type ShardRecoveryPrepareInput struct {
    SourcePlanId ShardPlanId `json:"sourcePlanId"`
    PlanId ShardPlanId `json:"planId"`
    Intents []ShardReplacementIntent `json:"intents"`
}

type ShardRecoveryPreparedMember struct {
    Index int64 `json:"index"`
    RunId RunId `json:"runId"`
    NodeId NodeId `json:"nodeId"`
    Approval ApprovalView `json:"approval"`
}

type ShardRecoveryPrepared struct {
    PlanId ShardPlanId `json:"planId"`
    SourcePlanId ShardPlanId `json:"sourcePlanId"`
    Generation int64 `json:"generation"`
    Shards []ShardRecoveryPreparedMember `json:"shards"`
}

type ShardRecoveryEnqueued struct {
    PlanId ShardPlanId `json:"planId"`
    SourcePlanId ShardPlanId `json:"sourcePlanId"`
    RootPlanId ShardPlanId `json:"rootPlanId"`
    Generation int64 `json:"generation"`
    Queued int64 `json:"queued"`
    Replayed bool `json:"replayed"`
    ParentRunId RunId `json:"parentRunId"`
}

type BusinessEditLockInput struct {
    ProjectId ProjectId `json:"projectId"`
    RunId RunId `json:"runId"`
    CheckoutId string `json:"checkoutId"`
    ExpectedVersion int64 `json:"expectedVersion"`
}

type BusinessEditLockView struct {
    LockId string `json:"lockId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    RunId RunId `json:"runId"`
    ContentSha256 string `json:"contentSha256"`
    InputSizeBytes int64 `json:"inputSizeBytes"`
}

type BusinessEditLockReleaseView struct {
    LockId string `json:"lockId"`
    ReleasedAt string `json:"releasedAt"`
}

type BusinessBindingInput struct {
    ProjectId ProjectId `json:"projectId"`
    LockId string `json:"lockId"`
    Prepare WorkspacePrepareInput `json:"prepare"`
}

type BusinessApprovalInput struct {
    ApprovalId ApprovalId `json:"approvalId"`
}

type BusinessBindingView struct {
    BindingId string `json:"bindingId"`
    ProjectId ProjectId `json:"projectId"`
    RunId RunId `json:"runId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    LockId string `json:"lockId"`
    ResumeId string `json:"resumeId"`
    CheckoutId string `json:"checkoutId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    BoundRunVersion int64 `json:"boundRunVersion"`
    InputSha256 string `json:"inputSha256"`
    InputSizeBytes int64 `json:"inputSizeBytes"`
    Approval ApprovalView `json:"approval"`
    State string `json:"state"`
    Run ControlRunView `json:"run"`
    CommandId *string `json:"commandId"`
    Attempt *int64 `json:"attempt"`
    StopReceiptId *string `json:"stopReceiptId"`
    DeliveryPhase *string `json:"deliveryPhase"`
    ExecutionConfirmed bool `json:"executionConfirmed"`
    EvidenceId *EvidenceId `json:"evidenceId"`
    ReleaseAllowed bool `json:"releaseAllowed"`
    ResourceReleasePending bool `json:"resourceReleasePending"`
    ReleasedAt *string `json:"releasedAt"`
    Workload WorkloadSpec `json:"workload"`
}

type OperatorQuarantineReceipt struct {
    ReceiptId string `json:"receiptId"`
    RecordedAt string `json:"recordedAt"`
    ApprovalDigest string `json:"approvalDigest"`
    PreviousStatus string `json:"previousStatus"`
    NodeId NodeId `json:"nodeId"`
    ReasonCode string `json:"reasonCode"`
    Evidence OperatorQuarantineEvidence `json:"evidence"`
}

type OperatorQuarantineEvidence struct {
    Mode string `json:"mode"`
    Certificate string `json:"certificate"`
    ChannelVersion int64 `json:"channelVersion"`
    StoppedInterval string `json:"stoppedInterval"`
    RevokedAt *string `json:"revokedAt,omitempty"`
}

type ContainmentInput struct {
    ExpectedVersion int64 `json:"expectedVersion"`
    ReasonCode string `json:"reasonCode"`
    ApprovalId string `json:"approvalId"`
    Quarantine *OperatorQuarantineEvidence `json:"quarantine,omitempty"`
}

type ContainmentView struct {
    ChannelDisabled *bool `json:"channelDisabled,omitempty"`
    OperatorQuarantineReceipt *OperatorQuarantineReceipt `json:"operatorQuarantineReceipt,omitempty"`
    NodeId *NodeId `json:"nodeId"`
    Version int64 `json:"version"`
    KillSwitchActive bool `json:"killSwitchActive"`
    NodeStatus *string `json:"nodeStatus"`
    ActiveLeases int64 `json:"activeLeases"`
    PendingDeliveries int64 `json:"pendingDeliveries"`
    UnsettledRuns int64 `json:"unsettledRuns"`
    Settled bool `json:"settled"`
}

type ContainmentResult struct {
    Accepted *bool `json:"accepted,omitempty"`
    Applied *bool `json:"applied,omitempty"`
    RequestId string `json:"requestId"`
    Operation string `json:"operation"`
    Control ContainmentView `json:"control"`
    ApprovalId string `json:"approvalId"`
    QuarantineReceipt *OperatorQuarantineReceipt `json:"quarantineReceipt,omitempty"`
}

type ContainmentProposalInput struct {
    Operation string `json:"operation"`
    NodeId *NodeId `json:"nodeId"`
    ExpectedVersion int64 `json:"expectedVersion"`
    ReasonCode string `json:"reasonCode"`
    Quarantine *OperatorQuarantineEvidence `json:"quarantine,omitempty"`
}

type ContainmentDecisionInput struct {
    Decision string `json:"decision"`
    ContentDigest string `json:"contentDigest"`
    Nonce string `json:"nonce"`
}

type ContainmentApprovalList struct {
    Items []ContainmentApprovalView `json:"items"`
    Truncated bool `json:"truncated"`
}

type OperatorQuarantineSource struct {
    NodeId NodeId `json:"nodeId"`
    Mode string `json:"mode"`
    Certificate string `json:"certificate"`
    ChannelVersion int64 `json:"channelVersion"`
    RevokedAt *string `json:"revokedAt,omitempty"`
}

type ContainmentApprovalView struct {
    ApprovalMode *ApprovalMode `json:"approvalMode,omitempty"`
    ApprovalModeVersion *int64 `json:"approvalModeVersion,omitempty"`
    RequestId *string `json:"requestId,omitempty"`
    Risk *string `json:"risk,omitempty"`
    NotBefore *Timestamp `json:"notBefore,omitempty"`
    OperatorDecision **OperatorDecision `json:"operatorDecision,omitempty"`
    ApprovalId string `json:"approvalId"`
    Operation string `json:"operation"`
    NodeId *NodeId `json:"nodeId"`
    ExpectedVersion int64 `json:"expectedVersion"`
    GateVersion int64 `json:"gateVersion"`
    ReasonCode string `json:"reasonCode"`
    ContentDigest string `json:"contentDigest"`
    Status string `json:"status"`
    ExpiresAt string `json:"expiresAt"`
    RequiredApprovals int64 `json:"requiredApprovals"`
    Quarantine *OperatorQuarantineEvidence `json:"quarantine,omitempty"`
    RequestedBy *string `json:"requestedBy,omitempty"`
    CurrentApprovals *int64 `json:"currentApprovals,omitempty"`
}

type WorkspaceStartRef struct {
    StartId string `json:"startId"`
    StepId string `json:"stepId"`
    InputSha256 string `json:"inputSha256"`
    InputSizeBytes int64 `json:"inputSizeBytes"`
    NodeId NodeId `json:"nodeId"`
    CpuResourceId ResourceId `json:"cpuResourceId"`
    MemoryResourceId ResourceId `json:"memoryResourceId"`
    ProfileVersion string `json:"profileVersion"`
    PolicyVersion string `json:"policyVersion"`
}

type WorkspaceStartPrepareInput struct {
    StepId string `json:"stepId"`
    Workload WorkloadSpec `json:"workload"`
    ExpectedVersion int64 `json:"expectedVersion"`
    StartId string `json:"startId"`
    SnapshotBase64 string `json:"snapshotBase64"`
    TargetNodeId NodeId `json:"targetNodeId"`
    Objective *string `json:"objective,omitempty"`
}

type WorkspaceStartPrepareResult struct {
    Workload WorkloadSpec `json:"workload"`
    Approval ApprovalView `json:"approval"`
    Run ControlRunView `json:"run"`
    StartId string `json:"startId"`
}

type WorkspaceStartView struct {
    ResumeUnavailable *string `json:"resumeUnavailable,omitempty"`
    BusinessRun *bool `json:"businessRun,omitempty"`
    LiveCheckpoint *WorkspaceLiveCheckpoint `json:"liveCheckpoint,omitempty"`
    Workload WorkloadSpec `json:"workload"`
    Run ControlRunView `json:"run"`
    Approval *ApprovalView `json:"approval"`
    FrozenFiles []WorkspaceFrozenFile `json:"frozenFiles"`
    StartId string `json:"startId"`
}

type WorkspaceStartEnqueueInput struct {
    ApprovalId ApprovalId `json:"approvalId"`
    ExpectedVersion int64 `json:"expectedVersion"`
    StartId string `json:"startId"`
}

type WorkspaceStartEnqueueResult struct {
    RunId RunId `json:"runId"`
    CommandId string `json:"commandId"`
    Accepted bool `json:"accepted"`
    StartId string `json:"startId"`
}

type ResultOutputMetadata struct {
    Sha256 string `json:"sha256"`
    SizeBytes int64 `json:"sizeBytes"`
    Verified bool `json:"verified"`
}

type ResultStopReceipt struct {
    ReceiptId string `json:"receiptId"`
    ProcessStarted bool `json:"processStarted"`
    ExitCode int64 `json:"exitCode"`
    Reason string `json:"reason"`
    FinishedAt Timestamp `json:"finishedAt"`
}

type LongRunGateNode struct {
    NodeId NodeId `json:"nodeId"`
    Active int64 `json:"active"`
}

type LongRunGateView struct {
    Closed bool `json:"closed"`
    Version int64 `json:"version"`
    Confirmed *int64 `json:"confirmed"`
    Active int64 `json:"active"`
    LostContact int64 `json:"lostContact"`
    LatestTotalNotAfter *Timestamp `json:"latestTotalNotAfter"`
    Nodes []LongRunGateNode `json:"nodes"`
    ObservedAt Timestamp `json:"observedAt"`
}

type ExecutionNodeLimits struct {
    NodeId NodeId `json:"nodeId"`
    MaxTimeoutSeconds int64 `json:"maxTimeoutSeconds"`
    Renewable bool `json:"renewable"`
}

type ExecutionLimitsView struct {
    ProjectId ProjectId `json:"projectId"`
    LongRunsClosed bool `json:"longRunsClosed"`
    Nodes []ExecutionNodeLimits `json:"nodes"`
    ObservedAt Timestamp `json:"observedAt"`
}

type WorkspaceStartProfile struct {
    Name string `json:"name"`
    NodeId NodeId `json:"nodeId"`
    ImageDigests []string `json:"imageDigests"`
    Commands []string `json:"commands"`
    MaxCpuMillis int64 `json:"maxCpuMillis"`
    MaxMemoryBytes int64 `json:"maxMemoryBytes"`
    MaxTimeoutSeconds int64 `json:"maxTimeoutSeconds"`
    TerminalAvailable bool `json:"terminalAvailable"`
    TerminalBlockedBy []string `json:"terminalBlockedBy"`
    Renewable bool `json:"renewable"`
    MaxSnapshotBytes int64 `json:"maxSnapshotBytes"`
    MaxContentBytes int64 `json:"maxContentBytes"`
}

type WorkspaceStartReadiness struct {
    ApprovalMode *ApprovalMode `json:"approvalMode,omitempty"`
    ApprovalModeVersion *int64 `json:"approvalModeVersion,omitempty"`
    ProjectId ProjectId `json:"projectId"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    CanPrepare bool `json:"canPrepare"`
    Scope string `json:"scope"`
    BlockedBy []string `json:"blockedBy"`
    OperatorCommand *string `json:"operatorCommand,omitempty"`
    RequiredApprovals int64 `json:"requiredApprovals"`
    ObjectiveRequired bool `json:"objectiveRequired"`
    Profile WorkspaceStartProfile `json:"profile"`
    ObservedAt Timestamp `json:"observedAt"`
}

type NodeSlots struct {
    NodeId NodeId `json:"nodeId"`
    Limit int64 `json:"limit"`
    UsedByProject int64 `json:"usedByProject"`
}

type NodeSlotsView struct {
    ProjectId ProjectId `json:"projectId"`
    Nodes []NodeSlots `json:"nodes"`
    ObservedAt Timestamp `json:"observedAt"`
}

type RunWaiting struct {
    Reason string `json:"reason"`
    NodeId *NodeId `json:"nodeId"`
    Slots *NodeSlots `json:"slots"`
    StartNotAfter *Timestamp `json:"startNotAfter"`
    ObservedAt Timestamp `json:"observedAt"`
}

type RunLongExecution struct {
    InstanceId string `json:"instanceId"`
    ConnectionState string `json:"connectionState"`
    LastConfirmedAt *Timestamp `json:"lastConfirmedAt"`
    TotalNotAfter *Timestamp `json:"totalNotAfter"`
    ObservedAt Timestamp `json:"observedAt"`
    StopCause *string `json:"stopCause"`
}

type RunResultView struct {
    LongRun *RunLongExecution `json:"longRun,omitempty"`
    OutcomeUnknownEvidence *EvidenceEnvelope `json:"outcomeUnknownEvidence,omitempty"`
    Waiting *RunWaiting `json:"waiting,omitempty"`
    Source string `json:"source"`
    RunId RunId `json:"runId"`
    ProjectId ProjectId `json:"projectId"`
    State RunState `json:"state"`
    Version int64 `json:"version"`
    AttemptCount int64 `json:"attemptCount"`
    StateUpdatedAt Timestamp `json:"stateUpdatedAt"`
    Sealed bool `json:"sealed"`
    ExecutionConfirmed bool `json:"executionConfirmed"`
    CommandId *string `json:"commandId"`
    NodeId *NodeId `json:"nodeId"`
    StopReceipt *ResultStopReceipt `json:"stopReceipt"`
    Evidence *EvidenceEnvelope `json:"evidence"`
    CompletedAt *Timestamp `json:"completedAt"`
    Output *ResultOutputMetadata `json:"output"`
    OutputAbsentReason *string `json:"outputAbsentReason"`
    ResourceReleasePending bool `json:"resourceReleasePending"`
}

type ArtifactContentResponse struct {
    StatusCode int64 `json:"statusCode"`
    ContentType string `json:"contentType"`
    ContentDisposition string `json:"contentDisposition"`
    Artifact RunArtifactFile `json:"artifact"`
    ContentTypeOptions string `json:"contentTypeOptions"`
}

type ArtifactDownloadMetadata struct {
    Source string `json:"source"`
    ObjectId string `json:"objectId"`
    EvidenceId EvidenceId `json:"evidenceId"`
    DigestHeader string `json:"digestHeader"`
    ContentSha256 string `json:"contentSha256"`
    ContentLength int64 `json:"contentLength"`
    ContentType string `json:"contentType"`
    ContentDisposition string `json:"contentDisposition"`
    CacheControl string `json:"cacheControl"`
    ContentTypeOptions string `json:"contentTypeOptions"`
}

type RunArtifactFile struct {
    Path string `json:"path"`
    ChecksumSha256 string `json:"checksumSha256"`
    ByteSize int64 `json:"byteSize"`
    Verified bool `json:"verified"`
    EvidenceId EvidenceId `json:"evidenceId"`
}

type RunArtifactList struct {
    Source string `json:"source"`
    RunId RunId `json:"runId"`
    CompletedAt *Timestamp `json:"completedAt"`
    Artifacts []RunArtifactFile `json:"artifacts"`
    Count int64 `json:"count"`
    VerifiedCount int64 `json:"verifiedCount"`
    AbsentReason *string `json:"absentReason"`
}

type RunLogView struct {
    Source string `json:"source"`
    RunId RunId `json:"runId"`
    CompletedAt *Timestamp `json:"completedAt"`
    Stdout *string `json:"stdout"`
    Stderr *string `json:"stderr"`
    Redacted bool `json:"redacted"`
    Truncated *bool `json:"truncated"`
    AbsentReason *string `json:"absentReason"`
}

type RunAttemptObservation struct {
    AttemptNumber int64 `json:"attemptNumber"`
    StartedAt *Timestamp `json:"startedAt"`
    NodeId *NodeId `json:"nodeId"`
    CommandId *string `json:"commandId"`
    StopReceiptId *string `json:"stopReceiptId"`
    ExitCode *int64 `json:"exitCode"`
    Reason *string `json:"reason"`
    EvidenceId *EvidenceId `json:"evidenceId"`
}

type RunAttemptList struct {
    Source string `json:"source"`
    RunId RunId `json:"runId"`
    Attempts []RunAttemptObservation `json:"attempts"`
    Count int64 `json:"count"`
    NextCursor *int64 `json:"nextCursor"`
}

type WorkspaceFileEdit struct {
    Path string `json:"path"`
    ExpectedSha256 *string `json:"expectedSha256"`
    DataBase64 *string `json:"dataBase64"`
    Executable bool `json:"executable"`
}

type WorkspaceEditInput struct {
    ExpectedRevision int64 `json:"expectedRevision"`
    ExpectedSha256 string `json:"expectedSha256"`
    Changes []WorkspaceFileEdit `json:"changes"`
}

type WorkspaceEditView struct {
    CheckoutId string `json:"checkoutId"`
    Revision int64 `json:"revision"`
    Sha256 string `json:"sha256"`
    Snapshot WorkspaceSnapshot `json:"snapshot"`
}

type TerminalSpec struct {
    SessionId string `json:"sessionId"`
    Rows int64 `json:"rows"`
    Columns int64 `json:"columns"`
    MaxInputBytes int64 `json:"maxInputBytes"`
    MaxOutputBytes int64 `json:"maxOutputBytes"`
}

type TerminalFrameInput struct {
    Sequence int64 `json:"sequence"`
    Cursor int64 `json:"cursor"`
    Operation string `json:"operation"`
    DataBase64 string `json:"dataBase64"`
    Rows int64 `json:"rows"`
    Columns int64 `json:"columns"`
    Nonce string `json:"nonce"`
}

type NodeTerminalInput struct {
    Permit SignedNodePermit `json:"permit"`
    Frame TerminalFrameInput `json:"frame"`
}

type NodeTerminalResult struct {
    CommandId CommandId `json:"commandId"`
    SessionId string `json:"sessionId"`
    Sequence int64 `json:"sequence"`
    Cursor int64 `json:"cursor"`
    DataBase64 string `json:"dataBase64"`
    Nonce string `json:"nonce"`
}

type TerminalTicketInput struct {
    CommandId CommandId `json:"commandId"`
}

type TerminalTicketAuthFrame struct {
    Ticket string `json:"ticket"`
}

type TerminalTicketResult struct {
    Ticket string `json:"ticket"`
    ExpiresAt string `json:"expiresAt"`
    SessionId string `json:"sessionId"`
    WebsocketPath string `json:"websocketPath"`
}

type RemoteGitProposalInput struct {
    Alias string `json:"alias"`
    Mode string `json:"mode"`
    Commit string `json:"commit"`
    ExpectedRevision int64 `json:"expectedRevision"`
    ExpectedSha256 string `json:"expectedSha256"`
}

type RemoteGitVoteInput struct {
    ContentDigest string `json:"contentDigest"`
    Decision string `json:"decision"`
}

type RemoteGitFileAddition struct {
    Path string `json:"path"`
    Contents string `json:"contents"`
}

type RemoteGitFileDeletion struct {
    Path string `json:"path"`
}

type RemoteGitChanges struct {
    Additions []RemoteGitFileAddition `json:"additions"`
    Deletions []RemoteGitFileDeletion `json:"deletions"`
}

type RemoteGitProposal struct {
    Alias string `json:"alias"`
    Mode string `json:"mode"`
    Commit string `json:"commit"`
    ExpectedRevision int64 `json:"expectedRevision"`
    ExpectedSha256 string `json:"expectedSha256"`
    Repository string `json:"repository"`
    Branch string `json:"branch"`
    RepositoryFingerprint string `json:"repositoryFingerprint"`
    WorkspaceId WorkspaceId `json:"workspaceId"`
    SnapshotSha256 string `json:"snapshotSha256"`
    Changes *RemoteGitChanges `json:"changes"`
    OperationId string `json:"operationId"`
    RequesterId string `json:"requesterId"`
    RequesterPersonId string `json:"requesterPersonId"`
    ProjectId ProjectId `json:"projectId"`
    RunId RunId `json:"runId"`
    CheckoutId string `json:"checkoutId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    GateVersion int64 `json:"gateVersion"`
    ExpiresAt string `json:"expiresAt"`
}

type RemoteGitVoteView struct {
    ActorId string `json:"actorId"`
    Decision string `json:"decision"`
}

type RemoteGitObservation struct {
    Commit string `json:"commit"`
    Revision *int64 `json:"revision,omitempty"`
    Sha256 string `json:"sha256"`
}

type RemoteGitView struct {
    ApprovalMode *ApprovalMode `json:"approvalMode,omitempty"`
    ApprovalModeVersion *int64 `json:"approvalModeVersion,omitempty"`
    RequestId *string `json:"requestId,omitempty"`
    Risk *string `json:"risk,omitempty"`
    NotBefore *Timestamp `json:"notBefore,omitempty"`
    OperatorDecision **OperatorDecision `json:"operatorDecision,omitempty"`
    OperationId string `json:"operationId"`
    ProjectId ProjectId `json:"projectId"`
    RunId RunId `json:"runId"`
    Phase string `json:"phase"`
    ContentDigest string `json:"contentDigest"`
    ExpiresAt string `json:"expiresAt"`
    RequiredApprovals int64 `json:"requiredApprovals"`
    Votes []RemoteGitVoteView `json:"votes"`
    Proposal RemoteGitProposal `json:"proposal"`
    Snapshot WorkspaceSnapshot `json:"snapshot"`
    Result *RemoteGitObservation `json:"result"`
}

type TerminalBrowserOutput struct {
    SessionId string `json:"sessionId"`
    Sequence int64 `json:"sequence"`
    Cursor int64 `json:"cursor"`
    Text string `json:"text"`
    OutputMode string `json:"outputMode"`
}

type NodeStorageChannel struct {
    Tenant_id TenantId `json:"tenant_id"`
    Node_id NodeId `json:"node_id"`
    Recovery_epoch string `json:"recovery_epoch"`
    Version int64 `json:"version"`
    Endpoint string `json:"endpoint"`
    Certificate_sha256 string `json:"certificate_sha256"`
}

type NodeStorageItem struct {
    Location_id string `json:"location_id"`
    Version int64 `json:"version"`
    Relative_path string `json:"relative_path"`
    Byte_size int64 `json:"byte_size"`
    Checksum_sha256 *string `json:"checksum_sha256"`
}

type NodeStorageChallenge struct {
    Channel NodeStorageChannel `json:"channel"`
    Project_id ProjectId `json:"project_id"`
    Run_id RunId `json:"run_id"`
    Contribution_id string `json:"contribution_id"`
    Root_version int64 `json:"root_version"`
    Catalogued int64 `json:"catalogued"`
    Items []NodeStorageItem `json:"items"`
    Nonce string `json:"nonce"`
    Issued_at int64 `json:"issued_at"`
    Expires_at int64 `json:"expires_at"`
}

type NodeStorageSampleInput struct {
    Challenge string `json:"challenge"`
}

type NodeStorageSignedSample struct {
    Payload string `json:"payload"`
    Signature string `json:"signature"`
}

type NodeStorageRootConfig struct {
    Channel NodeStorageChannel `json:"channel"`
    Contribution_id string `json:"contribution_id"`
    Root_version int64 `json:"root_version"`
    Root string `json:"root"`
}

type RecordedStorageObservation struct {
    EvidenceId EvidenceId `json:"evidenceId"`
    CheckId string `json:"checkId"`
    ObservedAt int64 `json:"observedAt"`
    IntegrityVerified bool `json:"integrityVerified"`
    SampleHealthy bool `json:"sampleHealthy"`
    Sampled int64 `json:"sampled"`
    Mismatches int64 `json:"mismatches"`
    Unverifiable int64 `json:"unverifiable"`
    Examined int64 `json:"examined"`
    Unsampled int64 `json:"unsampled"`
}

type StorageObservationView struct {
    RequestId string `json:"requestId"`
    TenantId TenantId `json:"tenantId"`
    ProjectId ProjectId `json:"projectId"`
    RunId RunId `json:"runId"`
    ContributionId string `json:"contributionId"`
    Status string `json:"status"`
    CreatedAt string `json:"createdAt"`
    ExpiresAt int64 `json:"expiresAt"`
    CurrentHealth string `json:"currentHealth"`
    OperationalAcceptanceAssessed bool `json:"operationalAcceptanceAssessed"`
    Observation *RecordedStorageObservation `json:"observation"`
}

type ApprovalPage struct {
    Items []ApprovalView `json:"items"`
    NextCursor *ApprovalId `json:"nextCursor"`
}

type ShardObservedMember struct {
    Index int64 `json:"index"`
    RunId RunId `json:"runId"`
    NodeId NodeId `json:"nodeId"`
    Phase string `json:"phase"`
    State RunState `json:"state"`
    EvidenceId *EvidenceId `json:"evidenceId"`
}

type ShardResultMember struct {
    Index int64 `json:"index"`
    RunId RunId `json:"runId"`
    EvidenceId EvidenceId `json:"evidenceId"`
    ObjectId string `json:"objectId"`
    Sha256 string `json:"sha256"`
    SizeBytes int64 `json:"sizeBytes"`
}

type ShardObservation struct {
    PlanId ShardPlanId `json:"planId"`
    SourcePlanId *ShardPlanId `json:"sourcePlanId"`
    RootPlanId ShardPlanId `json:"rootPlanId"`
    Generation int64 `json:"generation"`
    ParentRunId *RunId `json:"parentRunId"`
    ParentState *RunState `json:"parentState"`
    StateAsOf *Timestamp `json:"stateAsOf"`
    AggregateManifestSha256 *string `json:"aggregateManifestSha256"`
    ShardCount int64 `json:"shardCount"`
    AllPhysicallyStopped bool `json:"allPhysicallyStopped"`
    AllSucceeded bool `json:"allSucceeded"`
    ResultManifest *[]ShardResultMember `json:"resultManifest"`
    ResultManifestSha256 *string `json:"resultManifestSha256"`
    Shards []ShardObservedMember `json:"shards"`
}

type ApprovalReviewView struct {
    Approval ApprovalView `json:"approval"`
    Workload any `json:"workload"`
    RiskLevel string `json:"riskLevel"`
    PolicyDigest ActionDigest `json:"policyDigest"`
}

type SessionView struct {
    SubjectId string `json:"subjectId"`
    TenantId string `json:"tenantId"`
    ExpiresAt int64 `json:"expiresAt"`
}

type ModelId string

type ModelShard struct {
    Index int64 `json:"index"`
    Offset int64 `json:"offset"`
    ByteLength int64 `json:"byteLength"`
    Sha256 string `json:"sha256"`
}

type ModelReplica struct {
    ShardIndex int64 `json:"shardIndex"`
    LocationId string `json:"locationId"`
    LocationVersion int64 `json:"locationVersion"`
    NodeId NodeId `json:"nodeId"`
    State string `json:"state"`
}

type ModelRuntimeCompatibility struct {
    Adapter string `json:"adapter"`
    Version string `json:"version"`
    Modes []string `json:"modes"`
}

type ModelManifest struct {
    ModelId ModelId `json:"modelId"`
    Version string `json:"version"`
    Format string `json:"format"`
    TotalBytes int64 `json:"totalBytes"`
    ContentHash string `json:"contentHash"`
    Shards []ModelShard `json:"shards"`
    Replicas []ModelReplica `json:"replicas"`
    RuntimeCompatibility []ModelRuntimeCompatibility `json:"runtimeCompatibility"`
    LicensePolicy string `json:"licensePolicy"`
    Classification string `json:"classification"`
    Encryption string `json:"encryption"`
    KeyRef *string `json:"keyRef"`
}

type ModelExecutionRef struct {
    InputId string `json:"inputId"`
    RunId RunId `json:"runId"`
    ModelId ModelId `json:"modelId"`
    Version string `json:"version"`
    ManifestHash ActionDigest `json:"manifestHash"`
    InputSha256 ActionDigest `json:"inputSha256"`
    InputSizeBytes int64 `json:"inputSizeBytes"`
    NodeId NodeId `json:"nodeId"`
    Adapter string `json:"adapter"`
    AdapterVersion string `json:"adapterVersion"`
    Mode string `json:"mode"`
}

type ModelShardLocationObservation struct {
    ShardIndex int64 `json:"shardIndex"`
    LocationId string `json:"locationId"`
    LocationVersion int64 `json:"locationVersion"`
    ReadyNodes []NodeId `json:"readyNodes"`
    Materialisable bool `json:"materialisable"`
}

type ModelExecutionManifestObservation struct {
    ProjectId ProjectId `json:"projectId"`
    ModelId ModelId `json:"modelId"`
    Version string `json:"version"`
    ManifestHash string `json:"manifestHash"`
    ObservedAt Timestamp `json:"observedAt"`
    Shards []ModelShard `json:"shards"`
    ShardLocations []ModelShardLocationObservation `json:"shardLocations"`
    LicensePolicy string `json:"licensePolicy"`
    Classification string `json:"classification"`
    Materialisable bool `json:"materialisable"`
    ExecutionAuthorized bool `json:"executionAuthorized"`
    RequiresExecutionRevalidation bool `json:"requiresExecutionRevalidation"`
}

type ModelCommitObservation struct {
    ProjectId ProjectId `json:"projectId"`
    ModelId ModelId `json:"modelId"`
    Version string `json:"version"`
    ManifestHash string `json:"manifestHash"`
    SourceRunId RunId `json:"sourceRunId"`
    CommittedAt string `json:"committedAt"`
    CommitRecoveryEpoch string `json:"commitRecoveryEpoch"`
    Format string `json:"format"`
    TotalBytes int64 `json:"totalBytes"`
    ShardCount int64 `json:"shardCount"`
    LicensePolicy string `json:"licensePolicy"`
    Classification string `json:"classification"`
    Committed bool `json:"committed"`
    CurrentAvailability string `json:"currentAvailability"`
    RequiresExecutionRevalidation bool `json:"requiresExecutionRevalidation"`
}

type NodeCertificateObservation struct {
    NodeId NodeId `json:"nodeId"`
    CertificateNotAfter *Timestamp `json:"certificateNotAfter"`
    ChannelEnabled *bool `json:"channelEnabled"`
}

type NodeCertificateTrustSummary struct {
    State string `json:"state"`
    EarliestCertificateNotAfter *Timestamp `json:"earliestCertificateNotAfter"`
    RenewalWindowStartsAt *Timestamp `json:"renewalWindowStartsAt"`
    SecondsUntilEarliestExpiry *int64 `json:"secondsUntilEarliestExpiry"`
}

type ProjectNodeObservation struct {
    NodeId NodeId `json:"nodeId"`
    Status string `json:"status"`
    LastHeartbeatAt Timestamp `json:"lastHeartbeatAt"`
    HeartbeatAuthenticated bool `json:"heartbeatAuthenticated"`
}

type ProjectNodeListResponse struct {
    Items []ProjectNodeObservation `json:"items"`
    ObservedAt Timestamp `json:"observedAt"`
}

type ProjectNodeCertificateObservationResponse struct {
    Source string `json:"source"`
    Scope string `json:"scope"`
    ProjectId ProjectId `json:"projectId"`
    ObservedAt Timestamp `json:"observedAt"`
    Complete bool `json:"complete"`
    Items []NodeCertificateObservation `json:"items"`
    Trust NodeCertificateTrustSummary `json:"trust"`
}

type NodeStartPermitV2 struct {
    Protocol int64 `json:"protocol"`
    Claim ExecutionClaim `json:"claim"`
    Launch SandboxLaunchSpec `json:"launch"`
    Allocations []NodeAllocation `json:"allocations"`
    InstanceId string `json:"instanceId"`
    LeaseWindowSeconds int64 `json:"leaseWindowSeconds"`
    IssuedAt Timestamp `json:"issuedAt"`
}

type SignedNodeStartPermitV2 struct {
    Payload string `json:"payload"`
    Signature string `json:"signature"`
}

type ExecutionRenewal struct {
    TenantId TenantId `json:"tenantId"`
    NodeId NodeId `json:"nodeId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    RunId RunId `json:"runId"`
    CommandId CommandId `json:"commandId"`
    ClaimId ClaimId `json:"claimId"`
    InstanceId string `json:"instanceId"`
    PermitDigest string `json:"permitDigest"`
    Sequence int64 `json:"sequence"`
    IssuedAt Timestamp `json:"issuedAt"`
    NotAfter Timestamp `json:"notAfter"`
    TotalNotAfter Timestamp `json:"totalNotAfter"`
}

type SignedExecutionRenewal struct {
    KeyId string `json:"keyId"`
    Payload string `json:"payload"`
    Signature string `json:"signature"`
}

type ExecutionRef struct {
    CommandId CommandId `json:"commandId"`
    ClaimId ClaimId `json:"claimId"`
    InstanceId string `json:"instanceId"`
}

type NodeCheckpointSupportRequestV2 struct {
    ImageDigest string `json:"imageDigest"`
}

type NodeCheckpointSupportResultV2 struct {
    ImageDigest string `json:"imageDigest"`
    Supported bool `json:"supported"`
}

type NodeCheckpointRequestV2 struct {
    CommandId CommandId `json:"commandId"`
    ClaimId ClaimId `json:"claimId"`
    InstanceId string `json:"instanceId"`
    Sequence int64 `json:"sequence"`
}

type NodeCheckpointResultV2 struct {
    CommandId CommandId `json:"commandId"`
    ClaimId ClaimId `json:"claimId"`
    InstanceId string `json:"instanceId"`
    Sequence int64 `json:"sequence"`
    InputSha256 string `json:"inputSha256"`
    Sha256 string `json:"sha256"`
    SizeBytes int64 `json:"sizeBytes"`
    DataBase64 string `json:"dataBase64"`
}

type NodeStartRequestV2 struct {
    Permit SignedNodeStartPermitV2 `json:"permit"`
    Renewal SignedExecutionRenewal `json:"renewal"`
}

type NodeRenewRequestV2 struct {
    Items []SignedExecutionRenewal `json:"items"`
}

type NodeStatusRequestV2 struct {
    Items []ExecutionRef `json:"items"`
}

type NodeCancelRequestV2 struct {
    Permit SignedNodeStartPermitV2 `json:"permit"`
}

type NodeExecutionStatusV2 struct {
    CommandId CommandId `json:"commandId"`
    ClaimId ClaimId `json:"claimId"`
    InstanceId string `json:"instanceId"`
    State string `json:"state"`
    ContainerId *string `json:"containerId"`
    AcceptedSequence int64 `json:"acceptedSequence"`
    NotAfter *Timestamp `json:"notAfter"`
    ObservedAt Timestamp `json:"observedAt"`
}

type NodeStatusResultV2 struct {
    Items []NodeExecutionStatusV2 `json:"items"`
}

type RenewalAck struct {
    CommandId CommandId `json:"commandId"`
    InstanceId string `json:"instanceId"`
    Sequence int64 `json:"sequence"`
    Result string `json:"result"`
    State string `json:"state"`
    NotAfter *Timestamp `json:"notAfter"`
}

type NodeRenewResultV2 struct {
    Items []RenewalAck `json:"items"`
}

type NodeStopReportV2 struct {
    Receipt NodeStopReceipt `json:"receipt"`
    InstanceId string `json:"instanceId"`
    StopCause string `json:"stopCause"`
}

type NodeExecutionLimitsV2 struct {
    MaxConcurrent int64 `json:"maxConcurrent"`
    MaxCpuMillisPerExecution int64 `json:"maxCpuMillisPerExecution"`
    TotalCpuMillis int64 `json:"totalCpuMillis"`
    MaxMemoryBytesPerExecution int64 `json:"maxMemoryBytesPerExecution"`
    TotalMemoryBytes int64 `json:"totalMemoryBytes"`
    MaxWallSeconds int64 `json:"maxWallSeconds"`
    MaxLeaseWindowSeconds int64 `json:"maxLeaseWindowSeconds"`
}

type NodeExecutionLoadV2 struct {
    Executions int64 `json:"executions"`
    CpuMillis int64 `json:"cpuMillis"`
    MemoryBytes int64 `json:"memoryBytes"`
}

type NodeRenewalKeyV2 struct {
    KeyId string `json:"keyId"`
    State string `json:"state"`
}

type NodeCapabilitiesV2 struct {
    Nonce string `json:"nonce"`
    TenantId TenantId `json:"tenantId"`
    NodeId NodeId `json:"nodeId"`
    RecoveryEpoch string `json:"recoveryEpoch"`
    ProfileVersion string `json:"profileVersion"`
    ObservedAt Timestamp `json:"observedAt"`
    Protocols []int64 `json:"protocols"`
    RenewalKeys []NodeRenewalKeyV2 `json:"renewalKeys"`
    Limits NodeExecutionLimitsV2 `json:"limits"`
    Active NodeExecutionLoadV2 `json:"active"`
}

type NodeTerminalInputV2 struct {
    Permit SignedNodeStartPermitV2 `json:"permit"`
    Frame TerminalFrameInput `json:"frame"`
}

type SupervisorControlRequestV2 struct {
    Nonce string `json:"nonce"`
    Operation string `json:"operation"`
    Renewal *SignedExecutionRenewal `json:"renewal"`
}

type SupervisorControlResultV2 struct {
    Nonce string `json:"nonce"`
    InstanceId string `json:"instanceId"`
    Sequence int64 `json:"sequence"`
    NotAfter *Timestamp `json:"notAfter"`
    State string `json:"state"`
    Result string `json:"result"`
}

type SupervisorExitV2 struct {
    Version int64 `json:"version"`
    CommandId CommandId `json:"commandId"`
    InstanceId string `json:"instanceId"`
    Sequence int64 `json:"sequence"`
    NotAfter *Timestamp `json:"notAfter"`
    Cause string `json:"cause"`
    ChildExitCode *int64 `json:"childExitCode"`
}

type ResumeChangeFile struct {
    Sha256 string `json:"sha256"`
    SizeBytes int64 `json:"sizeBytes"`
    Executable bool `json:"executable"`
    Binary bool `json:"binary"`
    Truncated bool `json:"truncated"`
    DataBase64 *string `json:"dataBase64,omitempty"`
}

type ResumeFileChange struct {
    Path string `json:"path"`
    Change string `json:"change"`
    Before *ResumeChangeFile `json:"before"`
    After *ResumeChangeFile `json:"after"`
    Truncated bool `json:"truncated"`
    TextDiff *string `json:"textDiff,omitempty"`
}

type ResumeChangeSource struct {
    Attempt int64 `json:"attempt"`
    StepId string `json:"stepId"`
    Sha256 string `json:"sha256"`
}

type ResumeDirectoryChange struct {
    Path string `json:"path"`
    Change string `json:"change"`
}

type ResumeApprovalChanges struct {
    ApprovalId ApprovalId `json:"approvalId"`
    ActionDigest string `json:"actionDigest"`
    ResumeId string `json:"resumeId"`
    InputSha256 string `json:"inputSha256"`
    InputSizeBytes int64 `json:"inputSizeBytes"`
    Comparable bool `json:"comparable"`
    Source *ResumeChangeSource `json:"source,omitempty"`
    Files *[]ResumeFileChange `json:"files,omitempty"`
    Reason *string `json:"reason,omitempty"`
    Directories *[]ResumeDirectoryChange `json:"directories,omitempty"`
}
