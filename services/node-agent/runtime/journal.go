package runtime

import (
	"encoding/json"
	"errors"
	"fmt"
	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	"os"
	"path/filepath"
	"reflect"
	goruntime "runtime"
	"strconv"
	"strings"
	"sync"
)

type Record struct {
	EngineID     string                        `json:"engineId,omitempty"`
	Creation     string                        `json:"creation,omitempty"`
	CleanupID    string                        `json:"cleanupId,omitempty"`
	V2           *contracts.NodeStartRequestV2 `json:"v2,omitempty"`
	Bootstrap    []byte                        `json:"-"`
	Hash         string                        `json:"hash"`
	Claim        contracts.ExecutionClaim      `json:"claim"`
	Allocations  []contracts.NodeAllocation    `json:"allocations"`
	Name         string                        `json:"name"`
	NeverStarted bool                          `json:"neverStarted,omitempty"`
}

type Journal struct {
	root        string
	lock        *os.File
	publication sync.Mutex
	unsynced    bool
}

func OpenJournal(root string, config Config) (*Journal, error) {
	if goruntime.GOOS != "linux" {
		return nil, errors.New("NODE-0011: Linux runtime required")
	}
	if err := os.MkdirAll(root, 0700); err != nil {
		return nil, errors.New("NODE-0011: journal unavailable")
	}
	info, err := os.Lstat(root)
	if err != nil || !info.IsDir() || info.Mode()&os.ModeSymlink != 0 || info.Mode().Perm()&0077 != 0 {
		return nil, errors.New("NODE-0011: private journal directory required")
	}
	lock, err := lockJournal(filepath.Join(root, ".lock"))
	if err != nil {
		return nil, err
	}
	journal := &Journal{root: root, lock: lock}
	identity := struct{ Tenant, Node, Epoch string }{config.TenantID, config.NodeID, config.Epoch}
	path := filepath.Join(root, "identity.json")
	if _, err = os.Lstat(path); os.IsNotExist(err) {
		err = journal.create(path, identity)
	} else if err == nil {
		var prior struct{ Tenant, Node, Epoch string }
		err = readPrivate(path, &prior)
		if err == nil && prior != identity {
			err = errors.New("NODE-0012: journal identity or epoch requires reconciliation")
		}
	}
	if err == nil {
		// A previous process may have exited between linkat and directory sync.
		err = journal.syncDir()
	}
	if err != nil {
		_ = journal.Close()
		return nil, err
	}
	return journal, nil
}

func (j *Journal) Close() error { return j.lock.Close() }
func (j *Journal) syncDir() error {
	directory, err := os.Open(j.root)
	if err != nil {
		return err
	}
	defer directory.Close()
	return directory.Sync()
}

// First publication must be exclusive. No staging name may enter a signed
// journal snapshot. An interrupted anonymous write disappears on last close.
func (j *Journal) create(path string, value any) error {
	bytes, err := json.Marshal(value)
	if err != nil {
		return err
	}
	file, err := openInitial(j.root)
	if err != nil {
		return fmt.Errorf("NODE-0013: anonymous journal file unavailable: %w", err)
	}
	_, writeErr := file.Write(bytes)
	if writeErr != nil || file.Sync() != nil {
		_ = file.Close()
		return errors.New("NODE-0013: durable journal write failed")
	}
	j.publication.Lock()
	defer j.publication.Unlock()
	err = publishInitial(file, path)
	closeErr := file.Close()
	if err != nil {
		return err
	}
	j.unsynced = true
	if err = j.syncPublication(); err != nil {
		return err
	}
	return closeErr
}

// A linked name may already be visible after a failed directory sync.
// Serialize with publication and retry the barrier before using such a name
// for admission, removal, or duplicate replies. Call with publication held.
func (j *Journal) syncPublication() error {
	if j.unsynced {
		if err := j.syncDir(); err != nil {
			return fmt.Errorf("NODE-0013: journal directory sync failed: %w", err)
		}
		j.unsynced = false
	}
	return nil
}

func (j *Journal) readInitial(path string, value any) error {
	j.publication.Lock()
	defer j.publication.Unlock()
	if err := j.syncPublication(); err != nil {
		return err
	}
	return readPrivate(path, value)
}

func (j *Journal) createAtomic(path string, value any) error {
	bytes, err := json.Marshal(value)
	if err != nil {
		return err
	}
	file, err := os.CreateTemp(j.root, ".quarantine-")
	if err != nil {
		return err
	}
	name := file.Name()
	defer os.Remove(name)
	if err = file.Chmod(0600); err == nil {
		_, err = file.Write(bytes)
	}
	if err == nil {
		err = file.Sync()
	}
	closeErr := file.Close()
	if err == nil {
		err = closeErr
	}
	if err == nil {
		err = os.Rename(name, path)
	}
	if err == nil {
		err = j.syncDir()
	}
	if err != nil {
		return errors.New("NODE-0013: atomic journal write failed")
	}
	return nil
}
func readPrivate(path string, value any) error {
	info, err := os.Lstat(path)
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || info.Size() > 1048576 {
		return errors.New("NODE-0013: unsafe journal entry")
	}
	bytes, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	if err = json.Unmarshal(bytes, value); err != nil {
		return errors.New("NODE-0013: incomplete journal; do not retry execution")
	}
	return nil
}
func (j *Journal) Get(command string) (*Record, *contracts.NodeStopReceipt, error) {
	path := filepath.Join(j.root, command+".intent")
	var record Record
	if err := j.readInitial(path, &record); os.IsNotExist(err) {
		return nil, nil, nil
	} else if err != nil {
		return nil, nil, err
	}
	if string(record.Claim.CommandId) != command {
		return nil, nil, errors.New("NODE-0013: journal identity differs")
	}
	var receipt contracts.NodeStopReceipt
	if err := j.readInitial(filepath.Join(j.root, command+".receipt"), &receipt); os.IsNotExist(err) {
		return &record, nil, nil
	} else if err != nil {
		return nil, nil, err
	}
	raw, _ := json.Marshal(receipt)
	if wire.Validate("NodeStopReceipt", raw) != nil || receipt.CommandId != record.Claim.CommandId || receipt.ClaimId != record.Claim.ClaimId || receipt.RunId != record.Claim.RunId || receipt.TenantId != record.Claim.TenantId || receipt.ProjectId != record.Claim.ProjectId || receipt.NodeId != record.Claim.NodeId || receipt.RecoveryEpoch != record.Claim.RecoveryEpoch || receipt.PlanDigest != record.Claim.PlanDigest || !reflect.DeepEqual(receipt.Allocations, record.Allocations) {
		return nil, nil, errors.New("NODE-0013: receipt differs from durable intent")
	}
	return &record, &receipt, nil
}
func (j *Journal) Begin(p Permit, name string) (*Record, error) {
	return j.begin(p, name, false)
}

// Reject persists a tombstone under the same command key as Execute. A crash
// before its receipt is saved can only recover this prohibition, never execute.
func (j *Journal) Reject(p Permit) (*Record, error) {
	return j.begin(p, "", true)
}

func (j *Journal) begin(p Permit, name string, neverStarted bool) (*Record, error) {
	return j.beginExecution(p, name, neverStarted, nil)
}
func (j *Journal) beginExecution(p Permit, name string, neverStarted bool, v2 *contracts.NodeStartRequestV2) (*Record, error) {
	record := &Record{V2: v2, Hash: p.Hash, Claim: p.Data.Claim, Allocations: p.Data.Allocations, Name: name, NeverStarted: neverStarted}
	if v2 != nil && !neverStarted {
		record.Creation = "preflight"
	}
	for _, allocation := range record.Allocations {
		lease := allocation.Lease
		parts := strings.Split(lease.FencingToken, ":")
		token, _ := strconv.ParseUint(parts[1], 10, 63)
		path := filepath.Join(j.root, string(lease.LeaseId)+".fence")
		entry := struct {
			Epoch, Command string
			Token          uint64
		}{parts[0], string(record.Claim.CommandId), token}
		var prior struct {
			Epoch, Command string
			Token          uint64
		}
		err := j.readInitial(path, &prior)
		if err == nil {
			if prior.Epoch != entry.Epoch || token < prior.Token || (token == prior.Token && prior.Command != entry.Command) {
				return nil, errors.New("NODE-0014: stale allocation fence")
			}
			if prior == entry {
				continue
			}
			// Write/fsync replacement before rename; a crash can only keep the old or new
			// high water mark. No container is created until all entries and intent sync.
			tmp, err := os.CreateTemp(j.root, ".fence-")
			if err != nil {
				return nil, err
			}
			bytes, _ := json.Marshal(entry)
			_, err = tmp.Write(bytes)
			if err == nil {
				err = tmp.Sync()
			}
			name := tmp.Name()
			_ = tmp.Close()
			if err == nil {
				err = os.Rename(name, path)
			}
			if err == nil {
				err = j.syncDir()
			}
			if err != nil {
				return nil, errors.New("NODE-0013: fence persistence failed")
			}
		} else if os.IsNotExist(err) {
			if err = j.create(path, entry); err != nil {
				return nil, err
			}
		} else {
			return nil, err
		}
	}
	if err := j.create(filepath.Join(j.root, string(record.Claim.CommandId)+".intent"), record); err != nil {
		return nil, errors.New("NODE-0013: execution intent persistence failed")
	}
	return record, nil
}
func (j *Journal) Save(receipt contracts.NodeStopReceipt) error {
	return j.create(filepath.Join(j.root, string(receipt.CommandId)+".receipt"), receipt)
}

// RecordQuarantine creates the node-agent-authored durable reconciliation record.
// A request ID is an idempotency key: an exact replay receives the original
// receipt, while reuse with different content is rejected without replacing it.
func (j *Journal) RecordQuarantine(request contracts.BuildQuarantineRequest, recordedAt contracts.Timestamp) (contracts.BuildQuarantineReceipt, bool, error) {
	path := filepath.Join(j.root, request.RequestId+".build-quarantine")
	var prior contracts.BuildQuarantineReceipt
	err := readPrivate(path, &prior)
	if err == nil {
		raw, _ := json.Marshal(prior)
		if wire.Validate("BuildQuarantineReceipt", raw) != nil ||
			prior.RequestId != request.RequestId ||
			prior.TenantId != request.TenantId ||
			prior.NodeId != request.NodeId ||
			prior.RecoveryEpoch != request.RecoveryEpoch ||
			prior.Scope != request.Scope ||
			prior.BuildSessionId != request.BuildSessionId ||
			prior.LeaseId != request.LeaseId ||
			prior.ResourceId != request.ResourceId ||
			prior.DecisionId != request.DecisionId ||
			prior.BindingDigest != request.BindingDigest ||
			!reflect.DeepEqual(prior.DaemonIdentity, request.DaemonIdentity) ||
			prior.ReasonCode != request.ReasonCode ||
			prior.RequestedAt != request.RequestedAt {
			return contracts.BuildQuarantineReceipt{}, false, errors.New("NODE-0015: quarantine request content differs")
		}
		prior.Replayed = true
		return prior, true, nil
	}
	if !os.IsNotExist(err) {
		return contracts.BuildQuarantineReceipt{}, false, err
	}
	receipt := contracts.BuildQuarantineReceipt{
		SchemaVersion:  "build-quarantine-receipt:1",
		WriterKind:     "node-agent",
		RequestId:      request.RequestId,
		TenantId:       request.TenantId,
		NodeId:         request.NodeId,
		RecoveryEpoch:  request.RecoveryEpoch,
		Scope:          request.Scope,
		BuildSessionId: request.BuildSessionId,
		LeaseId:        request.LeaseId,
		ResourceId:     request.ResourceId,
		DecisionId:     request.DecisionId,
		BindingDigest:  request.BindingDigest,
		DaemonIdentity: request.DaemonIdentity,
		ReasonCode:     request.ReasonCode,
		RequestedAt:    request.RequestedAt,
		RecordedAt:     recordedAt,
		Durable:        true,
		Replayed:       false,
	}
	raw, _ := json.Marshal(receipt)
	if wire.Validate("BuildQuarantineReceipt", raw) != nil {
		return contracts.BuildQuarantineReceipt{}, false, errors.New("NODE-0013: invalid quarantine receipt")
	}
	if err := j.createAtomic(path, receipt); err != nil {
		return contracts.BuildQuarantineReceipt{}, false, errors.New("NODE-0013: quarantine receipt persistence failed")
	}
	return receipt, false, nil
}

// A stopped-container candidate is durable before removal. It is not exposed as
// a receipt until deletion of this specific container ID is confirmed.
func (j *Journal) Prepared(record Record) (*contracts.NodeStopReceipt, error) {
	var receipt contracts.NodeStopReceipt
	err := j.readInitial(filepath.Join(j.root, string(record.Claim.CommandId)+".stopped"), &receipt)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	raw, _ := json.Marshal(receipt)
	c := record.Claim
	if wire.Validate("NodeStopReceipt", raw) != nil || receipt.CommandId != c.CommandId || receipt.ClaimId != c.ClaimId || receipt.TenantId != c.TenantId || receipt.ProjectId != c.ProjectId || receipt.RunId != c.RunId || receipt.NodeId != c.NodeId || receipt.RecoveryEpoch != c.RecoveryEpoch || receipt.PlanDigest != c.PlanDigest || !reflect.DeepEqual(receipt.Allocations, record.Allocations) || receipt.Reason == "not_started" {
		return nil, errors.New("NODE-0013: stopped candidate differs from intent")
	}
	return &receipt, nil
}
func (j *Journal) PrepareStop(receipt contracts.NodeStopReceipt) error {
	return j.create(filepath.Join(j.root, string(receipt.CommandId)+".stopped"), receipt)
}
func (j *Journal) Pending() ([]Record, error) {
	files, err := os.ReadDir(j.root)
	if err != nil {
		return nil, err
	}
	result := []Record{}
	for _, file := range files {
		if !strings.HasSuffix(file.Name(), ".intent") {
			continue
		}
		command := strings.TrimSuffix(file.Name(), ".intent")
		record, receipt, err := j.Get(command)
		if err != nil {
			return nil, fmt.Errorf("NODE-0013: unresolved journal")
		}
		if receipt == nil && record.V2 == nil {
			result = append(result, *record)
		}
	}
	return result, nil
}

// PinPeerPolicy persists an anti-rollback floor separately from allocation fences.
// Caller serializes policy updates; the journal process lock prevents other writers.
func (j *Journal) PinPeerPolicy(version int64, hash string) error {
	if version < 1 || version > 9007199254740991 || !hexID.MatchString(hash) {
		return errors.New("NODE-0041: invalid peer policy floor")
	}
	path := filepath.Join(j.root, ".peer-policy")
	var prior struct {
		Version int64
		Hash    string
	}
	next := struct {
		Version int64
		Hash    string
	}{version, hash}
	err := j.readInitial(path, &prior)
	if os.IsNotExist(err) {
		return j.create(path, next)
	}
	if err != nil {
		return errors.New("NODE-0041: peer policy journal unavailable")
	}
	if prior.Version < 1 || !hexID.MatchString(prior.Hash) {
		return errors.New("NODE-0041: corrupt peer policy floor")
	}
	if version < prior.Version || (version == prior.Version && hash != prior.Hash) {
		return errors.New("NODE-0041: peer policy rollback rejected")
	}
	if next == prior {
		return nil
	}
	file, err := os.CreateTemp(j.root, ".peer-policy-")
	if err != nil {
		return err
	}
	raw, _ := json.Marshal(next)
	_, err = file.Write(raw)
	if err == nil {
		err = file.Sync()
	}
	name := file.Name()
	closeErr := file.Close()
	if err == nil {
		err = closeErr
	}
	if err == nil {
		err = os.Rename(name, path)
	}
	if err == nil {
		err = j.syncDir()
	}
	return err
}
