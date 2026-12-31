package runtime

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/url"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/workspace"
)

func (d *Docker) checkpointSupport(ctx context.Context, image string) (bool, int) {
	var local struct {
		ID     string
		Config *struct {
			Labels  map[string]string
			Volumes map[string]any
		}
	}
	if d == nil || d.request(ctx, "GET", "/images/"+url.PathEscape(image)+"/json", nil, &local) != nil || local.ID == "" || local.Config == nil {
		return false, http.StatusServiceUnavailable
	}
	if local.ID != image {
		return false, http.StatusConflict
	}
	labels := local.Config.Labels
	supported := len(local.Config.Volumes) == 0 &&
		labels["ai.saintvision.checkpoint"] == "workspace-v1" &&
		labels["ai.saintvision.workspace"] == "snapshot-tmpfs-v1" &&
		labels["ai.saintvision.supervisor"] == "deadline-v1" &&
		labels["ai.saintvision.output"] == "bounded-streams-v1"
	return supported, 0
}

func (e *execution) checkpointActive(ref contracts.ExecutionRef) bool {
	return e.matches(ref) && e.status.State == "running" && e.cause == "" && e.report == nil && e.status.ContainerId != nil
}

func (r *Runner) checkpoint(ctx context.Context, kind string, raw []byte, authorized func() bool) (any, int) {
	if wire.Validate(kind, raw) != nil {
		return nil, 400
	}
	if !authorized() {
		return nil, 403
	}
	d := r.long.docker
	if kind == "NodeCheckpointSupportRequestV2" {
		var q contracts.NodeCheckpointSupportRequestV2
		if json.Unmarshal(raw, &q) != nil {
			return nil, 400
		}
		if q.ImageDigest != r.config.Image {
			return nil, 409
		}
		supported, status := d.checkpointSupport(ctx, q.ImageDigest)
		if status != 0 {
			return nil, status
		}
		return contracts.NodeCheckpointSupportResultV2{ImageDigest: q.ImageDigest, Supported: supported}, 0
	}
	var q contracts.NodeCheckpointRequestV2
	if json.Unmarshal(raw, &q) != nil {
		return nil, 400
	}
	ref := contracts.ExecutionRef{CommandId: q.CommandId, ClaimId: q.ClaimId, InstanceId: q.InstanceId}
	e := r.long.find(q.CommandId)
	if e == nil || d == nil {
		return nil, 409
	}
	e.mu.Lock()
	if !e.checkpointActive(ref) {
		e.mu.Unlock()
		return nil, 409
	}
	launch, record, id := e.permit.Launch, e.record, *e.status.ContainerId
	e.mu.Unlock()
	// Never hold the renewal lock across a Docker round trip.
	if !workspace.CheckpointEnabled(launch) {
		return nil, 403
	}
	running := func() bool {
		state, err := d.Inspect(ctx, id, record)
		return err == nil && state.ID == id && state.Running && !state.Restarting
	}
	if !running() {
		return nil, 409
	}
	data, err := d.execSupervisor(ctx, id, "--checkpoint", raw, 98304)
	if err != nil || !running() {
		return nil, 409
	}
	if !authorized() {
		return nil, 403
	}
	e.mu.Lock()
	active := e.checkpointActive(ref) && *e.status.ContainerId == id
	e.mu.Unlock()
	if !active {
		return nil, 409
	}
	if bytes.Equal(bytes.TrimSpace(data), []byte("404")) {
		return nil, 404
	}
	return checkpointResult(q, launch, data)
}

func checkpointResult(q contracts.NodeCheckpointRequestV2, launch contracts.SandboxLaunchSpec, data []byte) (any, int) {
	var reply contracts.NodeCheckpointResultV2
	if wire.Validate("NodeCheckpointResultV2", data) != nil || json.Unmarshal(data, &reply) != nil || reply.CommandId != q.CommandId || reply.ClaimId != q.ClaimId || reply.InstanceId != q.InstanceId || reply.Sequence != q.Sequence || launch.WorkspaceInput == nil || reply.InputSha256 != launch.WorkspaceInput.Sha256 {
		return nil, 409
	}
	payload, err := base64.StdEncoding.Strict().DecodeString(reply.DataBase64)
	sum := sha256.Sum256(payload)
	if err != nil || base64.StdEncoding.EncodeToString(payload) != reply.DataBase64 || int64(len(payload)) != reply.SizeBytes || hex.EncodeToString(sum[:]) != reply.Sha256 || workspace.Checkpoint(payload, launch.WorkspaceId) != nil {
		return nil, 409
	}
	return reply, 0
}
