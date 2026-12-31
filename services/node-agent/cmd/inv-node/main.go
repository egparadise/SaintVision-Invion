package main

import (
	"context"
	"crypto/ed25519"
	"crypto/tls"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	node "github.com/egparadise/SaintVision-Invion/services/node-agent/runtime"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/transfer"
	transport "github.com/egparadise/SaintVision-Invion/services/node-agent/transport"
	"io"
	"net"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"
)

const fixedPolicyPath = "/config/storage-by-cert"

var (
	errFixedMount        = errors.New("NODE-0060: signed contribution mount differs")
	errPolicyFile        = errors.New("policy file missing or unsafe")
	errPolicyJSON        = errors.New("invalid policy JSON")
	errPolicyScope       = errors.New("policy differs from signed contribution")
	errPolicyCertificate = errors.New("policy certificate mismatch")
)

// Only fixed, operator-facing errors may reach stderr. In particular, a
// journal error can contain a private path and must not be printed verbatim.
func configureStorage(c node.Config, path string, read func() ([]byte, error), tlsConfig *tls.Config, pin func(node.StoragePolicyPin) error, log io.Writer) (*transport.ConfiguredStorage, error) {
	if read == nil {
		return transport.NewStorageSampler(c, path, tlsConfig, pin)
	}
	pinFailed := false
	configured, err := transport.NewStorageSamplerFromReader(c, read, tlsConfig, func(p node.StoragePolicyPin) error {
		err := pin(p)
		pinFailed = err != nil
		return err
	})
	if err != nil {
		reason := "policy schema, node identity or certificate rejected"
		switch err {
		case errFixedMount:
			return nil, errFixedMount
		case errPolicyFile, errPolicyJSON, errPolicyScope, errPolicyCertificate:
			reason = err.Error()
		}
		if pinFailed {
			reason = "policy version floor or durable installation rejected"
		}
		fmt.Fprintln(log, "NODE-0060: storage sampling disabled:", reason)
		return nil, nil
	}
	return configured, nil
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
func run() error {
	var config node.Config
	var state, socket, key, permit string
	var recoverOnly, serve bool
	var listen, tlsCert, tlsKey, clientCA, peerPolicy string
	var witness, resolve string
	flag.StringVar(&witness, "witness-create", "", "record engine identity for one unresolved create")
	flag.StringVar(&resolve, "resolve-create", "", "settle a witnessed create after verified local engine restart")
	var adoption, fresh bool
	flag.BoolVar(&adoption, "adoption-check", false, "read-only execution compatibility check")
	flag.BoolVar(&fresh, "initial-journal", false, "allow an absent journal only for new observation-only deployment")
	var limits string
	flag.StringVar(&limits, "limits", "", "operator v2 execution limits")
	var objectRoot string
	var storagePolicy string
	var observePeerFloor bool
	var peerFloorNonce string
	var peerFloorServingPID int
	var fixedGeneration string
	priorFloorRequested := flag.Bool("fixed-prior-floor", false, "verify a pre-publication observation from stdin for the same running instance")
	flag.StringVar(&fixedGeneration, "fixed-layout-generation", "", "observe only the signed fixed layout at this generation")
	flag.StringVar(&config.TenantID, "tenant", "", "verified tenant")
	flag.StringVar(&config.NodeID, "node", "", "registered Node")
	flag.StringVar(&config.Epoch, "epoch", "", "operator-provisioned epoch")
	flag.StringVar(&config.Profile, "profile", "", "local allowed profile")
	flag.StringVar(&config.Image, "image", "", "local allowed image content digest")
	flag.StringVar(&config.Executable, "executable", "", "allowed container executable")
	flag.StringVar(&state, "state", "", "private durable journal directory")
	flag.StringVar(&key, "public-key", "", "pinned Ed25519 public key file")
	flag.StringVar(&permit, "permit", "", "signed permit JSON file")
	flag.StringVar(&socket, "socket", "/var/run/docker.sock", "local Docker Unix socket")
	flag.BoolVar(&recoverOnly, "recover", false, "reconcile owned pending executions without restarting")
	flag.BoolVar(&serve, "serve", false, "serve the authenticated Node execution endpoint")
	flag.StringVar(&listen, "listen", "127.0.0.1:8443", "explicit Node listen address")
	flag.StringVar(&tlsCert, "tls-cert", "", "Node server certificate chain PEM")
	flag.StringVar(&tlsKey, "tls-key", "", "private Node TLS key PEM")
	flag.StringVar(&clientCA, "client-ca", "", "explicit Control Plane client CA PEM")
	flag.StringVar(&peerPolicy, "peer-policy", "", "versioned local Control Plane allowlist JSON")
	flag.StringVar(&objectRoot, "objects", "", "optional private read-only content directory; SHA256 filenames")
	flag.StringVar(&storagePolicy, "storage-policy", "", "optional private approved storage sample configuration")
	flag.BoolVar(&observePeerFloor, "observe-peer-policy-floor", false, "read/sign existing durable peer floor without journal mutation")
	flag.StringVar(&peerFloorNonce, "peer-floor-nonce", "", "fresh operator peer-floor observation nonce")
	flag.IntVar(&peerFloorServingPID, "peer-floor-serving-pid", 1, "actual serving inv-node PID (container default 1)")
	var transition, role, receipt string
	flag.StringVar(&receipt, "transition-receipt", "", "emit the recreated node installation receipt")
	flag.StringVar(&transition, "verify-transition", "", "verify and consume a staged operator approval")
	flag.StringVar(&role, "transition-role", "", "installed deployment role")
	flag.Parse()
	if witness != "" || resolve != "" {
		if (witness != "" && resolve != "") || adoption || serve || permit != "" || recoverOnly || transition != "" || receipt != "" || observePeerFloor || flag.NArg() != 0 || limits == "" {
			return fmt.Errorf("exclusive offline operation required")
		}
	}
	if fresh && !adoption {
		return fmt.Errorf("initial journal only allowed in adoption check")
	}
	if adoption && (serve || permit != "" || recoverOnly || transition != "" || receipt != "" || observePeerFloor || flag.NArg() != 0) {
		return fmt.Errorf("exclusive adoption check required")
	}
	fixedRequested := false
	flag.Visit(func(f *flag.Flag) {
		if f.Name == "fixed-layout-generation" {
			fixedRequested = true
		}
	})
	if *priorFloorRequested && !fixedRequested {
		return fmt.Errorf("prior observation requires fixed layout")
	}
	if fixedRequested && !observePeerFloor {
		return fmt.Errorf("fixed layout requires peer floor observation")
	}
	if observePeerFloor {
		if !strictPeerFloorArguments(os.Args[1:]) || serve || recoverOnly || permit != "" || storagePolicy != "" || state == "" || config.TenantID == "" || config.NodeID == "" || config.Epoch == "" {
			return fmt.Errorf("NODE-0005: exclusive explicit peer floor observation required")
		}
		if fixedRequested {
			generation, err := strconv.ParseInt(fixedGeneration, 10, 64)
			if err != nil || generation <= 0 || strconv.FormatInt(generation, 10) != fixedGeneration {
				return fmt.Errorf("invalid fixed layout generation")
			}
			result, err := observeFixedFloor(config, state, peerPolicy, tlsCert, tlsKey, peerFloorNonce, peerFloorServingPID, generation, *priorFloorRequested)
			if err != nil {
				return err
			}
			return json.NewEncoder(os.Stdout).Encode(result)
		}
		result, err := transport.ObservePeerPolicyFloor(config, state, peerPolicy, tlsCert, tlsKey, peerFloorNonce, peerFloorServingPID)
		if err != nil {
			return err
		}
		return json.NewEncoder(os.Stdout).Encode(result)
	}
	if receipt != "" {
		if transition != "" || serve || permit != "" || recoverOnly || state == "" {
			return fmt.Errorf("receipt requires exclusive mode and durable state")
		}
		return reportNodeTransition(receipt, role, config.NodeID, config.TenantID, config.Epoch, state, clientCA, tlsCert, peerPolicy, tlsKey)
	}
	if transition != "" {
		if serve || permit != "" || recoverOnly || state == "" {
			return fmt.Errorf("choose one execution mode and durable state")
		}
		return verifyNodeTransition(transition, role, config.NodeID, config.TenantID, config.Epoch, state, clientCA, tlsCert, peerPolicy)
	}
	if serve && (recoverOnly || permit != "") {
		return fmt.Errorf("NODE-0005: choose one execution mode")
	}
	config.MaxCPU = 1000
	config.MaxMemory = 512 * 1024 * 1024
	config.MaxTimeout = 30 * time.Second
	if state == "" || config.NodeID == "" || config.TenantID == "" || config.Epoch == "" || config.Profile == "" || config.Image == "" || config.Executable == "" {
		return fmt.Errorf("NODE-0005: explicit local configuration required")
	}
	public, err := transport.SafeFile(key, false)
	if err != nil || len(public) != ed25519.PublicKeySize {
		return fmt.Errorf("NODE-0005: pinned public key unavailable")
	}
	config.PublicKey = ed25519.PublicKey(public)
	if adoption {
		report, checkErr := node.CheckAdoption(config, state, socket, limits, fresh)
		if err := json.NewEncoder(os.Stdout).Encode(report); err != nil {
			return err
		}
		return checkErr
	}
	// Docker can request a stop as soon as PID 1 starts. Capture it before
	// policy validation, but never turn a failed trust check into success.
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	// Stage the exact validated floor. A failed policy or TLS check must not
	// create a journal or advance a previous installation's durable floor.
	var fixedRead func() ([]byte, error)
	if serve && storagePolicy == fixedPolicyPath {
		fixedRead, err = fixedStorageReader(config, os.Args)
		if err != nil {
			return err
		}
	}
	var journal *node.Journal
	var authority *transport.Authority
	var tlsConfig *tls.Config
	var version int64
	var digest string
	if serve {
		finishAuth := watchAuthentication(ctx, cancel)
		authority, err = transport.NewAuthority(config, clientCA, peerPolicy, func(v int64, h string) error {
			if journal != nil {
				return journal.PinPeerPolicy(v, h)
			}
			version, digest = v, h
			return nil
		})
		if err != nil {
			finishAuth()
			return err
		}
		tlsConfig, err = authority.TLS(tlsCert, tlsKey)
		finishAuth()
		if err != nil {
			return err
		}
		if ctx.Err() != nil {
			return nil
		}
	}
	journal, err = node.OpenJournal(state, config)
	if err != nil {
		return err
	}
	defer journal.Close()
	if serve {
		if err := journal.PinPeerPolicy(version, digest); err != nil {
			return err
		}
	}
	engine, err := node.NewDocker(socket)
	if err != nil {
		return err
	}
	runner := node.New(config, journal, engine)
	if witness != "" || resolve != "" {
		id := witness
		if resolve != "" {
			id = resolve
		}
		return runner.ResolveCreate(ctx, id, limits, resolve != "")
	}
	if serve {
		var objects *transfer.Source
		if objectRoot != "" {
			objects, err = transfer.Open(objectRoot)
			if err != nil {
				return fmt.Errorf("NODE-0043: object directory unavailable")
			}
			defer objects.Close()
		}
		var sampler transport.StorageSampler
		var storageInstallation *node.StoragePolicyPin
		if storagePolicy != "" {
			configured, err := configureStorage(config, storagePolicy, fixedRead, tlsConfig, journal.PinStoragePolicy, os.Stderr)
			if err != nil {
				return err
			}
			if configured != nil {
				defer configured.Close()
				configured.SetImportJournal(journal)
				sampler = configured
				receipt := configured.Installation()
				storageInstallation = &receipt
			}
		}
		listener, err := net.Listen("tcp", listen)
		if err != nil {
			return fmt.Errorf("NODE-0042: Node listen failed")
		}
		defer listener.Close()
		if ctx.Err() != nil {
			return nil
		}
		if err := runner.EnableLong(ctx, limits); err != nil {
			return err
		}
		// Fixed-format local startup record contains no credential or request data.
		startup := map[string]any{"listening": listener.Addr().String()}
		if storageInstallation != nil {
			startup["storagePolicy"] = storageInstallation
			startup["operationalAcceptanceAssessed"] = false
			startup["tenantId"] = config.TenantID
			startup["nodeId"] = config.NodeID
			startup["recoveryEpoch"] = config.Epoch
		}
		if err = json.NewEncoder(os.Stdout).Encode(startup); err != nil {
			return err
		}
		return transport.Serve(ctx, listener, tlsConfig, transport.HandlerWithStorage(authority, runner, objects, sampler))
	}
	if recoverOnly {
		results, err := runner.Recover(ctx)
		if err != nil {
			return err
		}
		return json.NewEncoder(os.Stdout).Encode(results)
	}
	file, err := os.Open(permit)
	if err != nil {
		return fmt.Errorf("NODE-0003: permit unavailable")
	}
	defer file.Close()
	raw, err := io.ReadAll(io.LimitReader(file, 2*1024*1024+1))
	if err != nil {
		return fmt.Errorf("NODE-0003: permit unreadable")
	}
	result, err := runner.Execute(ctx, raw)
	if err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(result)
}

// This new observation contract has one spelling and one occurrence per field.
// Existing execution flag parsing is unchanged; ambiguous observation commands
// cannot produce an acknowledgement used by a normal renewal.
func strictPeerFloorArguments(args []string) bool {
	required := map[string]bool{"--tenant": true, "--node": true, "--epoch": true, "--state": true, "--peer-policy": true, "--tls-cert": true, "--tls-key": true, "--peer-floor-nonce": true}
	seen := map[string]bool{}
	for i := 0; i < len(args); i++ {
		arg := args[i]
		if seen[arg] {
			return false
		}
		seen[arg] = true
		if arg == "--observe-peer-policy-floor" || arg == "--fixed-prior-floor" {
			continue
		}
		if !required[arg] && arg != "--peer-floor-serving-pid" && arg != "--fixed-layout-generation" {
			return false
		}
		i++
		if i >= len(args) || args[i] == "" {
			return false
		}
	}
	if !seen["--observe-peer-policy-floor"] || (seen["--fixed-prior-floor"] && !seen["--fixed-layout-generation"]) {
		return false
	}
	for name := range required {
		if !seen[name] {
			return false
		}
	}
	return true
}

// Only stalled startup authentication may be interrupted by a second signal.
// Disarm or join the callback before touching the journal. During serving,
// NotifyContext stays registered through Shutdown and all deferred cleanup.
func watchAuthentication(ctx context.Context, stop context.CancelFunc) func() {
	done := make(chan struct{})
	disarm := context.AfterFunc(ctx, func() {
		stop()
		close(done)
	})
	return func() {
		if !disarm() {
			<-done
		}
	}
}
