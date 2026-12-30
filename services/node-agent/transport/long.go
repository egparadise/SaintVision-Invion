package transport

import (
	"context"
	"encoding/json"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	"io"
	"net/http"
	"time"
)

type longRoute struct {
	input, output string
	status        int
}

var longRoutes = map[string]longRoute{
	"/v2/executions/checkpoint":         {"NodeCheckpointRequestV2", "NodeCheckpointResultV2", 200},
	"/v2/executions/checkpoint-support": {"NodeCheckpointSupportRequestV2", "NodeCheckpointSupportResultV2", 200},
	"/v2/capabilities":                  {"NodeProbeInput", "NodeCapabilitiesV2", 200},
	"/v2/executions/start":              {"NodeStartRequestV2", "NodeExecutionStatusV2", 202},
	"/v2/executions/cancel":             {"NodeCancelRequestV2", "NodeExecutionStatusV2", 202},
	"/v2/executions/status":             {"NodeStatusRequestV2", "NodeStatusResultV2", 200},
	"/v2/executions/renew":              {"NodeRenewRequestV2", "NodeRenewResultV2", 200},
	"/v2/executions/receipt":            {"ExecutionRef", "NodeStopReportV2", 200},
	"/v2/terminals/frame":               {"NodeTerminalInputV2", "NodeTerminalResult", 200},
}

func (h *handler) longRequest(w http.ResponseWriter, r *http.Request, route longRoute) {
	runner, ok := h.runner.(interface {
		LongRequest(context.Context, string, []byte, func() bool) (any, int)
	})
	if !ok || r.Method != "POST" || r.URL.RawQuery != "" || r.URL.RawPath != "" {
		reject(w, 404)
		return
	}
	if r.Header.Get("Content-Type") != "application/json" || r.Header.Get("Content-Encoding") != "" {
		reject(w, 415)
		return
	}
	select {
	case h.longSlots <- struct{}{}:
		defer func() { <-h.longSlots }()
	default:
		reject(w, 429)
		return
	}
	timeout := 4500 * time.Millisecond
	if route.input == "NodeTerminalInputV2" {
		timeout = 2700 * time.Millisecond
	}
	ctx, cancel := context.WithTimeout(r.Context(), timeout)
	defer cancel()
	raw, err := io.ReadAll(io.LimitReader(r.Body, 2<<20+1))
	if err != nil || wire.Validate(route.input, raw) != nil {
		reject(w, 400)
		return
	}
	peer := r.TLS
	authorized := func() bool { return h.authority.Authorize(peer) == nil }
	if !authorized() {
		reject(w, 403)
		return
	}
	result, status := runner.LongRequest(ctx, route.input, raw, authorized)
	if status != 0 {
		reject(w, status)
		return
	}
	body, err := json.Marshal(result)
	if err != nil || ctx.Err() != nil || wire.Validate(route.output, body) != nil {
		reject(w, 503)
		return
	}
	if !authorized() {
		reject(w, 403)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(route.status)
	_, _ = w.Write(body)
}
