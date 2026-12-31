package runtime

import (
	"context"
	"encoding/json"
	"errors"
	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	"os"
	"time"
)

// The single launch goroutine holds e.mu across both durable barriers and
// engine calls. Recovery never reissues Create or Start. An empty stage is
// legacy state, not proof that no request was sent.
func (e *execution) stage(r *Runner, phase, cleanup string) error {
	next := e.record
	next.Creation, next.CleanupID = phase, cleanup
	if err := r.journal.createAtomic(e.path(r, "intent"), next); err != nil {
		return err
	}
	e.record = next
	return nil
}

func (r *Runner) track(e *execution, launch bool) {
	l := r.long
	if launch {
		e.mu.Lock()
		if e.cause == "" && e.authorized() {
			record := e.record
			record.Bootstrap, _ = json.Marshal(map[string]any{"Permit": record.V2.Permit, "Renewal": record.V2.Renewal, "StartKey": []byte(r.config.PublicKey), "RenewalKey": l.keys[record.V2.Renewal.KeyId].PublicKey})
			ctx, stop := context.WithTimeout(l.ctx, 4*time.Second)
			id, err := l.docker.create(ctx, record, e.permit.Launch, func(stage string) error {
				if stage == "create_unconfirmed" {
					var info struct{ ID string }
					if l.docker.request(ctx, "GET", "/info", nil, &info) != nil || info.ID == "" {
						return ErrEngineUnavailable
					}
					e.record.EngineID = info.ID
				}
				return e.stage(r, stage, "")
			})
			if err == nil {
				e.status.ContainerId = &id
				if r.journal.createAtomic(e.path(r, "progress"), e.status) == nil && e.authorized() && e.stage(r, "start_possible", "") == nil {
					err = l.docker.Start(ctx, id)
				} else {
					err = ErrEngineUnavailable
				}
			}
			if err != nil {
				e.status.State = "unconfirmed"
			}
			stop()
		}
		e.mu.Unlock()
	}
	for l.ctx.Err() == nil {
		e.mu.Lock()
		ctx, stop := context.WithTimeout(l.ctx, 4*time.Second)
		err := r.refresh(ctx, e)
		stop()
		if err != nil {
			e.status.State = "unconfirmed"
		}
		done := e.report != nil
		e.mu.Unlock()
		if done {
			l.mu.Lock()
			l.account(e.permit, -1)
			l.mu.Unlock()
			return
		}
		select {
		case <-l.ctx.Done():
			return
		case <-time.After(250 * time.Millisecond):
		}
	}
}
func (r *Runner) refresh(ctx context.Context, e *execution) error {
	d := r.long.docker
	var report contracts.NodeStopReportV2
	err := readPrivate(e.path(r, "report"), &report)
	if err == nil {
		return r.complete(ctx, e, report)
	}
	if !os.IsNotExist(err) {
		return err
	}
	switch e.record.Creation {
	case "preflight", "create_refused", "cleanup", "create_unconfirmed":
		return r.reconcileCreation(ctx, e)
	case "", "start_possible":
	default:
		return ErrEngineUnavailable
	}
	if e.record.NeverStarted {
		return r.prepare(ctx, e, State{ExitCode: -1}, "not_started")
	}
	id := e.record.Name
	if e.status.ContainerId != nil {
		id = *e.status.ContainerId
	}
	state, err := d.Inspect(ctx, id, e.record)
	if err != nil {
		return err
	}
	if e.status.ContainerId != nil && state.ID != id {
		return ErrEngineUnavailable
	}
	e.status.ContainerId = &state.ID
	if e.authorized != nil && !e.authorized() && e.cause == "" {
		if err = e.cancel(r, "peer_revoked"); err != nil {
			return err
		}
	}
	if state.Running && e.cause != "" {
		select {
		case r.long.stops <- struct{}{}:
			defer func() { <-r.long.stops }()
		case <-ctx.Done():
			return ctx.Err()
		}
		if err = d.Stop(ctx, state.ID); err != nil {
			return err
		}
		state, err = d.Inspect(ctx, state.ID, e.record)
		if err != nil {
			return err
		}
	}
	if stopped(state) {
		cause := e.cause
		if cause == "" {
			cause, state.ExitCode = d.exitFrame(ctx, state, contracts.ExecutionRef{CommandId: e.status.CommandId, ClaimId: e.status.ClaimId, InstanceId: e.status.InstanceId}, e.status.AcceptedSequence)
		}
		return r.prepare(ctx, e, state, cause)
	}
	if !state.Running || state.Restarting {
		return ErrEngineUnavailable
	}
	if e.status.AcceptedSequence == 0 || e.status.State != "running" {
		_, err = e.confirm(ctx, r, nil)
		return err
	}
	return nil
}
func (e *execution) confirm(ctx context.Context, r *Runner, item *contracts.SignedExecutionRenewal) (string, error) {
	if e.cause != "" || e.report != nil || e.status.ContainerId == nil {
		return "terminal", ErrEngineUnavailable
	}
	answer, err := r.long.docker.control(ctx, *e.status.ContainerId, item)
	if err != nil || answer.InstanceId != e.status.InstanceId || answer.State != "running" || answer.Sequence < max(e.status.AcceptedSequence, 1) || answer.NotAfter == nil {
		return "unavailable", ErrEngineUnavailable
	}
	if item == nil && answer.Result != "ok" {
		return "unavailable", ErrEngineUnavailable
	}
	if item != nil && answer.Result != "accepted" && answer.Result != "duplicate" {
		return answer.Result, nil
	}
	next := e.status
	next.AcceptedSequence = answer.Sequence
	next.NotAfter = answer.NotAfter
	next.State = "running"
	if err = r.journal.createAtomic(e.path(r, "progress"), next); err != nil {
		return "unavailable", err
	}
	e.status = next
	return answer.Result, nil
}
func (r *Runner) prepare(ctx context.Context, e *execution, s State, cause string) error {
	c := e.record.Claim
	why := map[string]string{"exited": "exited", "cancelled": "cancelled", "peer_revoked": "cancelled", "total_limit": "timeout", "renewal_expired": "timeout", "unknown": "recovered", "not_started": "not_started"}[cause]
	started, err := time.Parse(time.RFC3339Nano, s.StartedAt)
	ran := err == nil && started.Year() > 2000
	if !ran {
		s.ExitCode = -1
	}
	receipt := contracts.NodeStopReceipt{ReceiptId: uuid(), ClaimId: c.ClaimId, CommandId: c.CommandId, TenantId: c.TenantId, ProjectId: c.ProjectId, RunId: c.RunId, NodeId: c.NodeId, RecoveryEpoch: c.RecoveryEpoch, PlanDigest: c.PlanDigest, ContainerId: s.ID, Stopped: true, ProcessStarted: ran, ExitCode: int64(s.ExitCode), Reason: why, FinishedAt: timestamp(), Allocations: e.record.Allocations}
	if cause == "exited" && ran && (s.ExitCode == 0 || e.permit.Launch.Terminal != nil) {
		receipt.Output, err = r.engine.Output(ctx, s.ID, e.record)
		if err != nil {
			if s.ExitCode == 0 {
				return err
			}
			// Retain the failure receipt even when no transcript is available.
			receipt.Output = nil
		}
	}
	report := contracts.NodeStopReportV2{InstanceId: e.status.InstanceId, Receipt: receipt, StopCause: cause}
	raw, _ := json.Marshal(report)
	if err = wire.Validate("NodeStopReportV2", raw); err != nil {
		return err
	}
	if err = r.journal.createAtomic(e.path(r, "report"), report); err != nil {
		return err
	}
	return r.complete(ctx, e, report)
}
func (r *Runner) complete(ctx context.Context, e *execution, report contracts.NodeStopReportV2) error {
	raw, _ := json.Marshal(report)
	if wire.Validate("NodeStopReportV2", raw) != nil || report.InstanceId != e.status.InstanceId || report.Receipt.CommandId != e.status.CommandId || report.Receipt.ClaimId != e.status.ClaimId {
		return ErrEngineUnavailable
	}
	id := report.Receipt.ContainerId
	if id != "" {
		if e.status.ContainerId != nil && id != *e.status.ContainerId {
			return ErrEngineUnavailable
		}
		if err := r.engine.Remove(ctx, id, e.record); err != nil && !errors.Is(err, ErrAbsent) {
			return err
		}
	}
	if !r.long.docker.commandAbsent(ctx, e.status.CommandId) {
		return ErrEngineUnavailable
	}
	if err := r.journal.Save(report.Receipt); err != nil {
		return err
	}
	e.report = &report
	e.status.State = "stopped"
	return nil
}

func (r *Runner) reconcileCreation(ctx context.Context, e *execution) error {
	d := r.long.docker
	if e.record.Creation == "create_unconfirmed" {
		// Even repeated 404s cannot settle an outstanding request. A delayed
		// result must materialize under the exact name and ownership labels.
		state, err := d.Inspect(ctx, e.record.Name, e.record)
		if err != nil || !untouched(state) || (e.status.ContainerId != nil && *e.status.ContainerId != state.ID) {
			return ErrEngineUnavailable
		}
		if err = e.stage(r, "cleanup", state.ID); err != nil {
			return err
		}
	}
	if e.record.Creation == "cleanup" {
		id := e.record.CleanupID
		if !hexID.MatchString(id) {
			return ErrEngineUnavailable
		}
		state, err := d.Inspect(ctx, id, e.record)
		if err == nil {
			if state.ID != id || !untouched(state) {
				return ErrEngineUnavailable
			}
			if err = d.Remove(ctx, id, e.record); err != nil {
				return err
			}
		} else if !errors.Is(err, ErrAbsent) {
			return err
		}
	}
	if _, err := d.Inspect(ctx, e.record.Name, e.record); !errors.Is(err, ErrAbsent) || !d.commandAbsent(ctx, e.status.CommandId) {
		return ErrEngineUnavailable
	}
	e.status.ContainerId = nil
	return r.prepare(ctx, e, State{ExitCode: -1}, "not_started")
}

func untouched(s State) bool {
	started, err := time.Parse(time.RFC3339Nano, s.StartedAt)
	return stopped(s) && s.Status == "created" && err == nil && started.IsZero()
}
