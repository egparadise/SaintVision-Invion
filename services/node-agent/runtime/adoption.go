package runtime

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"time"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
)

type AdoptionItem struct {
	Command   string
	Decision  string
	Reason    string
	Container string
}
type AdoptionReport struct {
	BinarySHA256, LimitsSHA256, ConfigSHA256 string
	Items                                    []AdoptionItem
	Ready                                    bool
}

func (r *Runner) checkExisting(rec *Record, completed bool) (contracts.NodeStartPermitV2, error) {
	start, p, err := r.checkLong(rec.V2.Permit, true)
	if err != nil || rec.Hash != p.Hash || !reflect.DeepEqual(rec.Claim, start.Claim) || !reflect.DeepEqual(rec.Allocations, start.Allocations) || rec.Name != containerName(start.Claim) {
		return start, errors.New("invalid_signed_intent")
	}
	if !completed {
		if start.Launch.ImageDigest != r.config.Image && !slices.Contains(r.long.settings.AdoptOnlyImages, start.Launch.ImageDigest) {
			return start, errors.New("image_not_allowed")
		}
		if start.Launch.Argv[0] != r.config.Executable || start.Claim.ProfileVersion != r.config.Profile {
			return start, errors.New("profile_mismatch")
		}
	}
	return start, nil
}

// Inspect the candidate without opening the journal lock or contacting PID 1.
// No daemon mutations, revocation writes, or execution goroutines are allowed.
func CheckAdoption(config Config, root, socket, limits string, fresh bool) (AdoptionReport, error) {
	out := AdoptionReport{Items: []AdoptionItem{}}
	binary, err := os.ReadFile("/proc/self/exe")
	if err != nil {
		return out, errors.New("binary_unavailable")
	}
	out.BinarySHA256 = fmt.Sprintf("%x", sha256.Sum256(binary))
	var raw []byte
	if limits != "" {
		raw, err = readLimits(limits)
		if err != nil {
			return out, errors.New("limits_unavailable")
		}
	}
	out.LimitsSHA256 = fmt.Sprintf("%x", sha256.Sum256(raw))
	cfg, _ := json.Marshal(config)
	out.ConfigSHA256 = fmt.Sprintf("%x", sha256.Sum256(cfg))
	engine, err := NewDocker(socket)
	if err != nil {
		return out, err
	}
	r := New(config, &Journal{root: root}, engine)
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	if limits != "" {
		if err = r.loadSettings(ctx, raw, true); err != nil {
			return out, err
		}
	}
	info, err := os.Lstat(root)
	if fresh && os.IsNotExist(err) && limits == "" {
		out.Ready = true
		return out, nil
	}
	if err != nil || !info.IsDir() || info.Mode().Perm()&0077 != 0 {
		return out, errors.New("journal_unavailable")
	}
	var identity struct{ Tenant, Node, Epoch string }
	if readPrivate(filepath.Join(root, "identity.json"), &identity) != nil || identity.Tenant != config.TenantID || identity.Node != config.NodeID || identity.Epoch != config.Epoch {
		return out, errors.New("identity_mismatch")
	}
	files, err := os.ReadDir(root)
	if err != nil {
		return out, errors.New("journal_unavailable")
	}
	out.Ready = true
	for _, file := range files {
		if filepath.Ext(file.Name()) != ".intent" {
			continue
		}
		id := strings.TrimSuffix(file.Name(), ".intent")
		item := r.checkOne(ctx, id)
		out.Items = append(out.Items, item)
		if item.Decision == "reject" {
			out.Ready = false
		}
	}
	if !out.Ready {
		return out, errors.New("adoption rejected")
	}
	return out, nil
}

func (r *Runner) checkOne(ctx context.Context, id string) AdoptionItem {
	item := AdoptionItem{Command: id, Decision: "reject", Reason: "invalid_record"}
	rec, receipt, err := r.journal.Get(id)
	if err != nil || rec == nil {
		return item
	}
	if receipt != nil {
		if rec.V2 != nil {
			if r.long == nil {
				rCopy := New(r.config, r.journal, r.engine)
				rCopy.long = &longRuntime{}
				r = rCopy
			}
			start, err := r.checkExisting(rec, true)
			var report contracts.NodeStopReportV2
			if err != nil || readPrivate(filepath.Join(r.journal.root, id+".report"), &report) != nil || report.InstanceId != start.InstanceId || !reflect.DeepEqual(report.Receipt, *receipt) {
				return item
			}
		}
		item.Decision, item.Reason = "complete", "receipt_bound"
		return item
	}
	if rec.V2 == nil || r.long == nil {
		item.Reason = "unsupported_protocol"
		return item
	}
	start, err := r.checkExisting(rec, false)
	if err != nil {
		item.Reason = err.Error()
		return item
	}
	if r.long.keys[rec.V2.Renewal.KeyId].State == "" {
		item.Reason = "renewal_key_unavailable"
		return item
	}
	e := newExecution(*rec, start)
	if readPrivate(e.path(r, "progress"), &e.status) != nil || !e.matches(contracts.ExecutionRef{CommandId: start.Claim.CommandId, ClaimId: start.Claim.ClaimId, InstanceId: start.InstanceId}) || e.status.ContainerId == nil || !hexID.MatchString(*e.status.ContainerId) {
		item.Reason = "unconfirmed_identity"
		return item
	}
	state, err := r.long.docker.Inspect(ctx, *e.status.ContainerId, *rec)
	if err != nil || state.ID != *e.status.ContainerId || state.Restarting || (!state.Running && state.Status != "exited") {
		item.Reason = "engine_mismatch"
		return item
	}
	item.Container = state.ID
	item.Decision, item.Reason = "adopt", "verified"
	return item
}
