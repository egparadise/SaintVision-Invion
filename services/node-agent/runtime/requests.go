package runtime

import (
	"context"
	"encoding/base64"
	"encoding/json"
	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	"sync"
	"time"
)

func (r *Runner) LongRequest(ctx context.Context, kind string, raw []byte, authorized func() bool) (any, int) {
	l := r.long
	if l == nil {
		return nil, 404
	}
	switch kind {
	case "NodeCheckpointRequestV2", "NodeCheckpointSupportRequestV2":
		return r.checkpoint(ctx, kind, raw, authorized)
	case "NodeProbeInput":
		var q contracts.NodeProbeInput
		json.Unmarshal(raw, &q)
		l.mu.Lock()
		defer l.mu.Unlock()
		keys := []contracts.NodeRenewalKeyV2{}
		for id, k := range l.keys {
			keys = append(keys, contracts.NodeRenewalKeyV2{KeyId: id, State: k.State})
		}
		return contracts.NodeCapabilitiesV2{Nonce: q.Nonce, TenantId: contracts.TenantId(r.config.TenantID), NodeId: contracts.NodeId(r.config.NodeID), RecoveryEpoch: r.config.Epoch, ProfileVersion: r.config.Profile, ObservedAt: timestamp(), Protocols: l.settings.Protocols, RenewalKeys: keys, Limits: l.settings.NodeExecutionLimitsV2, Active: l.active}, 0
	case "NodeStartRequestV2", "NodeCancelRequestV2":
		var q contracts.NodeStartRequestV2
		if json.Unmarshal(raw, &q) != nil {
			return nil, 400
		}
		return r.admit(ctx, q, kind == "NodeCancelRequestV2", authorized)
	case "NodeStatusRequestV2":
		var q contracts.NodeStatusRequestV2
		json.Unmarshal(raw, &q)
		result := contracts.NodeStatusResultV2{}
		for _, ref := range q.Items {
			e := l.find(ref.CommandId)
			if e == nil {
				result.Items = append(result.Items, contracts.NodeExecutionStatusV2{CommandId: ref.CommandId, ClaimId: ref.ClaimId, InstanceId: ref.InstanceId, State: "unknown", ObservedAt: timestamp()})
				continue
			}
			e.mu.Lock()
			matches := e.matches(ref)
			status := e.view()
			e.mu.Unlock()
			if !matches {
				return nil, 409
			}
			result.Items = append(result.Items, status)
		}
		return result, 0
	case "ExecutionRef":
		var ref contracts.ExecutionRef
		json.Unmarshal(raw, &ref)
		e := l.find(ref.CommandId)
		if e == nil {
			return nil, 409
		}
		e.mu.Lock()
		defer e.mu.Unlock()
		if !e.matches(ref) || e.report == nil {
			return nil, 409
		}
		return e.report, 0
	case "NodeRenewRequestV2":
		var q contracts.NodeRenewRequestV2
		json.Unmarshal(raw, &q)
		result := contracts.NodeRenewResultV2{Items: make([]contracts.RenewalAck, len(q.Items))}
		var group sync.WaitGroup
		for i, item := range q.Items {
			body, err := base64.StdEncoding.Strict().DecodeString(item.Payload)
			var p contracts.ExecutionRenewal
			if err != nil || wire.Validate("ExecutionRenewal", body) != nil || json.Unmarshal(body, &p) != nil {
				group.Wait()
				return nil, 400
			}
			group.Add(1)
			go func() { defer group.Done(); result.Items[i] = l.renew(ctx, r, item, p) }()
		}
		group.Wait()
		return result, 0
	case "NodeTerminalInputV2":
		var q contracts.NodeTerminalInputV2
		json.Unmarshal(raw, &q)
		p, d, err := r.checkLong(q.Permit, true)
		if err != nil || p.Launch.Terminal == nil {
			return nil, 403
		}
		e := l.find(p.Claim.CommandId)
		if e == nil {
			return nil, 409
		}
		e.mu.Lock()
		defer e.mu.Unlock()
		if e.record.Hash != d.Hash || e.status.State != "running" {
			return nil, 409
		}
		if _, err = e.confirm(ctx, r, nil); err != nil {
			return nil, 503
		}
		until, err := time.Parse(time.RFC3339Nano, string(*e.status.NotAfter))
		if err != nil || !time.Now().Before(until.Add(-5*time.Second)) {
			return nil, 410
		}
		frameCtx, cancel := context.WithDeadline(ctx, until.Add(-5*time.Second))
		defer cancel()
		answer, err := l.docker.Terminal(frameCtx, e.record, q.Frame)
		if err != nil || answer.CommandId != p.Claim.CommandId || answer.SessionId != p.Launch.Terminal.SessionId || answer.Nonce != q.Frame.Nonce {
			return nil, 503
		}
		return answer, 0
	}
	return nil, 404
}
func (l *longRuntime) renew(ctx context.Context, r *Runner, item contracts.SignedExecutionRenewal, p contracts.ExecutionRenewal) contracts.RenewalAck {
	ack := contracts.RenewalAck{CommandId: p.CommandId, InstanceId: p.InstanceId, Sequence: p.Sequence, State: "unknown", Result: "rejected"}
	e := l.find(p.CommandId)
	if e == nil {
		return ack
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	if !e.matches(contracts.ExecutionRef{CommandId: p.CommandId, ClaimId: p.ClaimId, InstanceId: p.InstanceId}) || item.KeyId != e.record.V2.Renewal.KeyId {
		return ack
	}
	ack.State = e.status.State
	if e.cause != "" || e.report != nil {
		ack.Result = "terminal"
		return ack
	}
	result, err := e.confirm(ctx, r, &item)
	if err != nil {
		ack.Result = "unavailable"
		return ack
	}
	ack.Result = result
	ack.State = e.status.State
	ack.NotAfter = e.status.NotAfter
	if result == "accepted" || result == "duplicate" {
		got, _ := time.Parse(time.RFC3339Nano, string(*ack.NotAfter))
		want, _ := time.Parse(time.RFC3339Nano, string(p.NotAfter))
		if p.Sequence != e.status.AcceptedSequence || !got.Equal(want) {
			ack.Result = "unavailable"
		}
	}
	return ack
}
