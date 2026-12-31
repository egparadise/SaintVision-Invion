package transport

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	node "github.com/egparadise/SaintVision-Invion/services/node-agent/runtime"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/telemetry"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/transfer"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"sync"
	"time"
)

type Executor interface {
	Execute(context.Context, []byte) (node.Result, error)
	Observe(context.Context, []byte) (node.Result, error)
}
type handler struct {
	longSlots      chan struct{}
	authority      *Authority
	runner         Executor
	slot           chan struct{}
	controlSlot    chan struct{}
	cancelSlots    chan struct{}
	quarantineSlot chan struct{}
	transferSlot   chan struct{}
	terminalSlot   chan struct{}
	objects        *transfer.Source
	storage        StorageSampler
	storageSlot    chan struct{}
}

func HandlerWithStorage(authority *Authority, runner Executor, objects *transfer.Source, storage StorageSampler) http.Handler {
	h := Handler(authority, runner, objects).(*handler)
	h.storage, h.storageSlot = storage, make(chan struct{}, 1)
	return h
}

func Handler(authority *Authority, runner Executor, objects ...*transfer.Source) http.Handler {
	h := &handler{longSlots: make(chan struct{}, 8), authority: authority, runner: runner, slot: make(chan struct{}, 1), controlSlot: make(chan struct{}, 1),
		// v1 executes one command at a time. Keep room for a second
		// cancellation while one waits for its durable receipt.
		cancelSlots: make(chan struct{}, 2), quarantineSlot: make(chan struct{}, 1),
		transferSlot: make(chan struct{}, 2), terminalSlot: make(chan struct{}, 1)}
	if len(objects) == 1 {
		h.objects = objects[0]
	}
	return h
}
func reject(w http.ResponseWriter, status int) {
	w.Header().Set("Content-Type", "application/problem+json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{"type": "about:blank", "title": "Node request rejected", "status": status, "code": "NODE-0040", "retryable": false})
}
func (h *handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if h.authority.Authorize(r.TLS) != nil {
		reject(w, 403)
		return
	}
	if route, ok := longRoutes[r.URL.Path]; ok {
		h.longRequest(w, r, route)
		return
	}
	probe := r.URL.Path == "/v1/heartbeats"
	snapshot := r.URL.Path == "/v1/snapshots"
	chunk := r.URL.Path == "/v1/objects/read"
	terminal := r.URL.Path == "/v1/terminals/frame"
	cancelling := r.URL.Path == "/v1/executions/cancel"
	quarantine := r.URL.Path == "/v1/builds/quarantine"
	storageSample := r.URL.Path == "/v1/storage/sample"
	if r.Method != "POST" || (r.URL.Path != "/v1/executions" && r.URL.Path != "/v1/executions/receipts" && !probe && !cancelling && !quarantine && !snapshot && !chunk && !terminal && !storageSample) || r.URL.RawQuery != "" || r.URL.RawPath != "" {
		reject(w, 404)
		return
	}
	if r.Header.Get("Content-Type") != "application/json" || r.Header.Get("Content-Encoding") != "" {
		reject(w, 415)
		return
	}
	slot := h.slot
	if probe || snapshot {
		slot = h.controlSlot
	} else if cancelling {
		slot = h.cancelSlots
	} else if quarantine {
		slot = h.quarantineSlot
	}
	if chunk {
		slot = h.transferSlot
	}
	if terminal {
		slot = h.terminalSlot
	}
	if storageSample {
		if h.storage == nil {
			reject(w, 503)
			return
		}
		slot = h.storageSlot
	}
	select {
	case slot <- struct{}{}:
		defer func() { <-slot }()
	default:
		if snapshot { log.Print("snapshot-busy-429"); root := os.Getenv("PRIVATE"); if _,err := os.Stat(root+"/release-on-busy"); err==nil { _ = os.Remove(root+"/arm") } }
		reject(w, 429)
		return
	}
	raw, err := io.ReadAll(io.LimitReader(r.Body, 2*1024*1024+1))
	contract := "SignedNodePermit"
	if probe || snapshot {
		contract = "NodeProbeInput"
	}
	if chunk {
		contract = "NodeChunkInput"
	}
	if terminal {
		contract = "NodeTerminalInput"
	}
	if storageSample {
		contract = "NodeStorageSampleInput"
	}
	if quarantine {
		contract = "BuildQuarantineRequest"
	}
	if err != nil || len(raw) > 2*1024*1024 || wire.Validate(contract, raw) != nil {
		reject(w, 400)
		return
	}
	// Revalidate after potentially slow request-body delivery, then monitor live
	// authority while execution runs. Revocation cancels work on existing TLS too.
	if h.authority.Authorize(r.TLS) != nil {
		reject(w, 403)
		return
	}
	if storageSample {
		ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
		defer cancel()
		result, err := h.storage.Sample(ctx, raw)
		if err != nil || ctx.Err() != nil || h.authority.Authorize(r.TLS) != nil {
			reject(w, 403)
			return
		}
		body, err := json.Marshal(result)
		if err != nil || wire.Validate("NodeStorageSignedSample", body) != nil {
			reject(w, 503)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(body)
		return
	}
	if quarantine {
		recorder, ok := h.runner.(interface {
			Quarantine(context.Context, []byte) (contracts.BuildQuarantineReceipt, error)
		})
		if !ok {
			reject(w, 503)
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
		defer cancel()
		result, err := recorder.Quarantine(ctx, raw)
		if err != nil || ctx.Err() != nil {
			reject(w, 503)
			return
		}
		if h.authority.Authorize(r.TLS) != nil {
			reject(w, 403)
			return
		}
		body, err := json.Marshal(result)
		if err != nil || wire.Validate("BuildQuarantineReceipt", body) != nil {
			reject(w, 503)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(body)
		return
	}
	if terminal {
		engine, ok := h.runner.(interface {
			Terminal(context.Context, []byte) (contracts.NodeTerminalResult, error)
		})
		if !ok {
			reject(w, 503)
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
		defer cancel()
		result, err := engine.Terminal(ctx, raw)
		if h.authority.Authorize(r.TLS) != nil {
			reject(w, 403)
			return
		}
		if errors.Is(err, node.ErrTerminalUnavailable) {
			reject(w, 409)
			return
		}
		if err != nil {
			reject(w, 403)
			return
		}
		body, err := json.Marshal(result)
		if err != nil || wire.Validate("NodeTerminalResult", body) != nil {
			reject(w, 503)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(body)
		return
	}
	if chunk {
		var input transfer.Request
		_ = json.Unmarshal(raw, &input)
		ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
		defer cancel()
		result, err := h.objects.Read(ctx, input)
		if err != nil || h.authority.Authorize(r.TLS) != nil {
			reject(w, 503)
			return
		}
		body, err := json.Marshal(result)
		if err != nil || wire.Validate("NodeChunkResult", body) != nil {
			reject(w, 503)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(body)
		return
	}
	if probe || snapshot {
		var input struct {
			Nonce string `json:"nonce"`
		}
		_ = json.Unmarshal(raw, &input)
		config := h.authority.config
		result := map[string]any{}
		responseContract := "NodeProbeResult"
		if snapshot {
            // Disposable CI only: synchronize the real observer with the CLI.
            root := os.Getenv("PRIVATE")
            if _, err := os.Stat(root+"/arm"); root != "" && err == nil {
                if err := os.WriteFile(root+"/held", []byte("held"), 0600); err != nil { panic(err) }
                for i := 0; i < 800; i++ {
                    if _, err := os.Stat(root+"/arm"); err != nil { break }
                    time.Sleep(10*time.Millisecond)
                }
            }
            ctx, cancel := context.WithTimeout(r.Context(), 4*time.Second)
			defer cancel()
			var err error
			result, err = telemetry.Sample(ctx)
			if err != nil || h.authority.Authorize(r.TLS) != nil {
				reject(w, 503)
				return
			}
			responseContract = "NodeResourceSnapshot"
		}
		for k, v := range map[string]any{"nonce": input.Nonce, "tenantId": config.TenantID, "nodeId": config.NodeID, "recoveryEpoch": config.Epoch, "profileVersion": config.Profile, "observedAt": time.Now().UTC().Format(time.RFC3339Nano)} {
			result[k] = v
		}
		body, _ := json.Marshal(result)
		if wire.Validate(responseContract, body) != nil {
			reject(w, 503)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(body)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 35*time.Second)
	defer cancel()
	monitorDone := make(chan struct{})
	defer close(monitorDone)
	go func() {
		ticker := time.NewTicker(100 * time.Millisecond)
		defer ticker.Stop()
		for {
			select {
			case <-monitorDone:
				return
			case <-ctx.Done():
				return
			case <-ticker.C:
				if h.authority.Authorize(r.TLS) != nil {
					cancel()
					return
				}
			}
		}
	}()
	var result node.Result
	if cancelling {
		stopper, ok := h.runner.(interface {
			Cancel(context.Context, []byte) (node.Result, error)
		})
		if !ok {
			reject(w, 503)
			return
		}
		result, err = stopper.Cancel(ctx, raw)
	} else if r.URL.Path == "/v1/executions/receipts" {
		result, err = h.runner.Observe(ctx, raw)
	} else {
		result, err = h.runner.Execute(ctx, raw)
	}
	if err != nil {
		reject(w, 503)
		return
	}
	if h.authority.Authorize(r.TLS) != nil {
		reject(w, 403)
		return
	}
	body, err := json.Marshal(result)
	if err != nil || len(body) > 1048576 || wire.Validate("NodeExecutionResult", body) != nil {
		reject(w, 503)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(200)
	_, _ = w.Write(body)
}

// Limits simultaneous TLS handshakes/connections; authenticated execution is serial.
type limitedListener struct {
	net.Listener
	slots chan struct{}
}
type limitedConn struct {
	net.Conn
	once    sync.Once
	release func()
}

func (c *limitedConn) Close() error { err := c.Conn.Close(); c.once.Do(c.release); return err }
func (l *limitedListener) Accept() (net.Conn, error) {
	for {
		c, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		select {
		case l.slots <- struct{}{}:
			return &limitedConn{Conn: c, release: func() { <-l.slots }}, nil
		default:
			_ = c.Close()
		}
	}
}
func Serve(ctx context.Context, listener net.Listener, config *tls.Config, handler http.Handler) error {
	bounded := &limitedListener{Listener: listener, slots: make(chan struct{}, 16)}
	server := &http.Server{Handler: handler, TLSConfig: config, ReadHeaderTimeout: 3 * time.Second, ReadTimeout: 5 * time.Second, WriteTimeout: 40 * time.Second, IdleTimeout: 5 * time.Second, MaxHeaderBytes: 8192, ErrorLog: log.New(io.Discard, "", 0), BaseContext: func(net.Listener) context.Context { return ctx }}
	stopped := make(chan struct{})
	defer close(stopped)
	shutdownDone := make(chan struct{})
	go func() {
		defer close(shutdownDone)
		select {
		case <-stopped:
			return
		case <-ctx.Done():
			shutdown, cancel := context.WithTimeout(context.Background(), 8*time.Second)
			defer cancel()
			_ = server.Shutdown(shutdown)
		}
	}()
	err := server.Serve(tls.NewListener(bounded, config))
	if errors.Is(err, http.ErrServerClosed) {
		<-shutdownDone
		return nil
	}
	return err
}
