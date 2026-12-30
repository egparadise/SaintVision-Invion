package runtime

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"sync"
	"time"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/renewal"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
)

type keyEntry struct {
	PublicKey []byte
	State     string
}
type longSettings struct {
	contracts.NodeExecutionLimitsV2
	Protocols         []int64
	RenewalPublicKeys []keyEntry
	AdoptOnlyImages   []string
}
type longRuntime struct {
	mu       sync.Mutex
	ctx      context.Context
	docker   *Docker
	settings longSettings
	keys     map[string]keyEntry
	entries  map[contracts.CommandId]*execution
	active   contracts.NodeExecutionLoadV2
	stops    chan struct{}
}
type execution struct {
	mu         sync.Mutex
	record     Record
	permit     contracts.NodeStartPermitV2
	status     contracts.NodeExecutionStatusV2
	cause      string
	report     *contracts.NodeStopReportV2
	authorized func() bool
}

func timestamp() contracts.Timestamp {
	return contracts.Timestamp(time.Now().UTC().Format(time.RFC3339Nano))
}
func (r *Runner) verifyLong(signed contracts.SignedNodeStartPermitV2) (contracts.NodeStartPermitV2, Permit, error) {
	return r.checkLong(signed, false)
}

func (r *Runner) checkLong(signed contracts.SignedNodeStartPermitV2, completed bool) (contracts.NodeStartPermitV2, Permit, error) {
	raw, _ := json.Marshal(signed)
	start, digest, err := renewal.VerifyStart(raw, r.config.PublicKey)
	if err != nil {
		return start, Permit{}, err
	}
	p := Permit{Hash: digest, Data: contracts.NodeExecutionPermit{Claim: start.Claim, Launch: start.Launch, IssuedAt: start.IssuedAt, Allocations: start.Allocations}}
	payload, _ := base64.StdEncoding.DecodeString(signed.Payload)
	config := r.config
	settings := r.long.settings
	config.MaxCPU = settings.MaxCpuMillisPerExecution
	config.MaxMemory = settings.MaxMemoryBytesPerExecution
	config.MaxTimeout = time.Duration(settings.MaxWallSeconds) * time.Second
	if completed {
		// Only for an existing, bound receipt. Validate the historical signed
		// workload, not today's admission ceilings or replacement image.
		if len(start.Launch.Argv) == 0 {
			return start, Permit{}, ErrEngineUnavailable
		}
		config.Image, config.Executable, config.Profile = start.Launch.ImageDigest, start.Launch.Argv[0], start.Claim.ProfileVersion
		config.MaxCPU, config.MaxMemory, config.MaxTimeout = start.Launch.CpuMillis, start.Launch.MemoryBytes, time.Duration(start.Launch.TimeoutSeconds)*time.Second
	}
	p, err = validatePlan(p, config, payload)
	return start, p, err
}
func (r *Runner) EnableLong(ctx context.Context, path string) error {
	files, err := os.ReadDir(r.journal.root)
	if err != nil {
		return err
	}
	if path == "" {
		for _, f := range files {
			if filepath.Ext(f.Name()) == ".intent" {
				record, receipt, err := r.journal.Get(f.Name()[:len(f.Name())-7])
				if err != nil || record == nil || (record.V2 != nil && receipt == nil) {
					return errors.New("unresolved intent requires compatible node")
				}
			}
		}
		return nil
	}
	raw, err := readLimits(path)
	if err != nil {
		return err
	}
	if err = r.loadSettings(ctx, raw, false); err != nil {
		return err
	}
	l := r.long
	for _, f := range files {
		if filepath.Ext(f.Name()) != ".intent" {
			continue
		}
		record, receipt, err := r.journal.Get(f.Name()[:len(f.Name())-7])
		if err != nil || record == nil {
			return errors.New("invalid execution journal")
		}
		if record.V2 == nil {
			if receipt == nil {
				return errors.New("resolve pending v1 work first")
			}
			continue
		}
		start, err := r.checkExisting(record, receipt != nil)
		if err != nil {
			return errors.New("invalid v2 intent")
		}
		e := newExecution(*record, start)
		err = readPrivate(e.path(r, "progress"), &e.status)
		if err != nil && !os.IsNotExist(err) {
			return err
		}
		if !e.matches(contracts.ExecutionRef{CommandId: start.Claim.CommandId, ClaimId: start.Claim.ClaimId, InstanceId: start.InstanceId}) {
			return errors.New("journal scope mismatch")
		}
		l.entries[start.Claim.CommandId] = e
		if receipt != nil {
			if err = readPrivate(e.path(r, "report"), &e.report); err != nil || e.report == nil || !reflect.DeepEqual(*receipt, e.report.Receipt) || e.report.InstanceId != start.InstanceId {
				return errors.New("invalid stop report")
			}
			if record.NeverStarted || receipt.Reason == "not_started" {
				e.cause = "not_started"
			} else if e.report.StopCause == "cancelled" || e.report.StopCause == "peer_revoked" {
				e.cause = e.report.StopCause
			}
			e.status.State = "stopped"
			continue
		}
		e.status.State = "unconfirmed" // Require a live PID 1 acknowledgement on adoption.
		err = readPrivate(e.path(r, "cancel"), &e.cause)
		if err != nil && !os.IsNotExist(err) {
			return err
		}
		if l.keys[record.V2.Renewal.KeyId].State == "" {
			e.cause = "peer_revoked"
		}
		l.account(start, 1)
	}
	for _, e := range l.entries {
		if e.report == nil {
			go r.track(e, false)
		}
	}
	return nil
}
func newExecution(record Record, p contracts.NodeStartPermitV2) *execution {
	return &execution{record: record, permit: p, status: contracts.NodeExecutionStatusV2{CommandId: p.Claim.CommandId, ClaimId: p.Claim.ClaimId, InstanceId: p.InstanceId, State: "accepted", ObservedAt: timestamp()}}
}
func (e *execution) path(r *Runner, suffix string) string {
	return filepath.Join(r.journal.root, string(e.record.Claim.CommandId)+"."+suffix)
}
func (e *execution) matches(ref contracts.ExecutionRef) bool {
	return ref.CommandId == e.status.CommandId && ref.ClaimId == e.status.ClaimId && ref.InstanceId == e.status.InstanceId
}
func (l *longRuntime) account(start contracts.NodeStartPermitV2, sign int64) {
	l.active.Executions += sign
	l.active.CpuMillis += sign * start.Launch.CpuMillis
	l.active.MemoryBytes += sign * start.Launch.MemoryBytes
}
func (l *longRuntime) find(id contracts.CommandId) *execution {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.entries[id]
}
func (e *execution) view() contracts.NodeExecutionStatusV2 {
	s := e.status
	s.ObservedAt = timestamp()
	return s
}

func (r *Runner) admit(ctx context.Context, request contracts.NodeStartRequestV2, cancel bool, authorized func() bool) (any, int) {
	// Existing signed attempts can still be cancelled after image retirement
	// or a reduced limit. Only an exact historical digest is accepted below.
	start, p, err := r.checkLong(request.Permit, true)
	if err != nil {
		return nil, 403
	}
	id := start.Claim.CommandId
	l := r.long
	l.mu.Lock()
	if e := l.entries[id]; e != nil {
		l.mu.Unlock()
		e.mu.Lock()
		defer e.mu.Unlock()
		if e.record.Hash != p.Hash || (!cancel && (e.record.NeverStarted || e.cause != "" || request.Renewal != e.record.V2.Renewal)) {
			return nil, 409
		}
		if cancel && e.report == nil {
			if err := e.cancel(r, "cancelled"); err != nil {
				return nil, 503
			}
		}
		return e.view(), 0
	}
	defer l.mu.Unlock()
	if _, _, err = r.verifyLong(request.Permit); err != nil {
		return nil, 403
	}
	if old, _, err := r.journal.Get(string(id)); err != nil || old != nil {
		return nil, 409
	}
	s := l.settings
	if !cancel {
		k := l.keys[request.Renewal.KeyId]
		if k.State != "active" || start.LeaseWindowSeconds > s.MaxLeaseWindowSeconds {
			return nil, 403
		}
		if _, err = p.Budget(time.Now()); err != nil {
			return nil, 410
		}
		session, err := renewal.New(start, p.Hash, k.PublicKey)
		raw, _ := json.Marshal(request.Renewal)
		if err != nil || session.Decide(raw, time.Now(), 0) != "accepted" {
			return nil, 403
		}
		if l.active.Executions >= s.MaxConcurrent || l.active.CpuMillis+start.Launch.CpuMillis > s.TotalCpuMillis || l.active.MemoryBytes+start.Launch.MemoryBytes > s.TotalMemoryBytes {
			return nil, 429
		}
	}
	if !l.docker.commandAbsent(ctx, id) || ctx.Err() != nil || !authorized() {
		return nil, 503
	}
	if !cancel {
		if _, err = p.Budget(time.Now()); err != nil {
			return nil, 410
		}
	}
	record, err := r.journal.beginExecution(p, containerName(start.Claim), cancel, &request)
	if err != nil {
		return nil, 503
	}
	e := newExecution(*record, start)
	e.authorized = authorized
	if cancel {
		e.status.State = "stopping"
		e.cause = "not_started"
	}
	l.entries[id] = e
	l.account(start, 1)
	view := e.view()
	go r.track(e, !cancel)
	return view, 0
}
func (e *execution) cancel(r *Runner, cause string) error {
	if e.cause == "" {
		if err := r.journal.createAtomic(e.path(r, "cancel"), cause); err != nil {
			return err
		}
		e.cause = cause
	}
	e.status.State = "stopping"
	return nil
}

func (r *Runner) loadSettings(ctx context.Context, raw []byte, preview bool) error {
	var err error
	l := &longRuntime{ctx: ctx, keys: make(map[string]keyEntry), entries: make(map[contracts.CommandId]*execution), stops: make(chan struct{}, 8)}
	l.docker, _ = r.engine.(*Docker)
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if l.docker == nil || wire.StrictJSON(raw) != nil || decoder.Decode(&l.settings) != nil || !reflect.DeepEqual(l.settings.Protocols, []int64{1, 2}) {
		return errors.New("invalid operator settings")
	}
	s := l.settings
	limits, _ := json.Marshal(s.NodeExecutionLimitsV2)
	if wire.Validate("NodeExecutionLimitsV2", limits) != nil || s.MaxCpuMillisPerExecution > s.TotalCpuMillis || s.MaxMemoryBytesPerExecution > s.TotalMemoryBytes {
		return errors.New("invalid execution limits")
	}
	var host struct{ NCPU, MemTotal int64 }
	if l.docker.request(ctx, "GET", "/info", nil, &host) != nil || s.TotalCpuMillis > host.NCPU*1000 || s.TotalMemoryBytes > host.MemTotal {
		return errors.New("limits exceed engine capacity")
	}
	seen := map[string]bool{}
	for _, k := range s.RenewalPublicKeys {
		if len(k.PublicKey) != 32 || bytes.Equal(k.PublicKey, r.config.PublicKey) {
			return errors.New("invalid renewal key")
		}
		der, _ := x509.MarshalPKIXPublicKey(ed25519.PublicKey(k.PublicKey))
		sum := sha256.Sum256(der)
		id := hex.EncodeToString(sum[:8])
		revocation := filepath.Join(r.journal.root, id+".revoked")
		if seen[id] {
			return errors.New("duplicate key")
		}
		seen[id] = true
		if k.State == "revoked" {
			if preview {
				continue
			}
			if err = r.journal.createAtomic(revocation, id); err != nil {
				return err
			}
			continue
		}
		if _, err = os.Lstat(revocation); !os.IsNotExist(err) || l.keys[id].State != "" || (k.State != "active" && k.State != "retiring") {
			return errors.New("invalid renewal trust")
		}
		l.keys[id] = k
	}
	if len(l.keys) > 2 {
		return errors.New("too many renewal keys")
	}
	for id := range l.keys {
		if _, err = os.Lstat(filepath.Join(r.journal.root, id+".revoked")); !os.IsNotExist(err) {
			return errors.New("revoked renewal key")
		}
	}

	for _, image := range l.settings.AdoptOnlyImages {
		if len(image) != 71 || image[:7] != "sha256:" || !hexID.MatchString(image[7:]) || image == r.config.Image {
			return errors.New("invalid adoption image")
		}
	}
	r.long = l
	return nil
}
