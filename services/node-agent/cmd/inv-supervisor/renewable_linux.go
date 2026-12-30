package main

import (
	"bytes"
	"crypto/ed25519"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"os/signal"
	"sync"
	"syscall"
	"time"
	"unsafe"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/renewal"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
)

const controlAddress = "@inv-control-v1"
const frameLimit = 16 << 10

// SupervisorBootstrap is supplied only by the trusted container creator.
type supervisorBootstrap struct {
	Permit, Renewal      json.RawMessage
	StartKey, RenewalKey []byte
}

func bootTime() (time.Duration, error) {
	var ts syscall.Timespec
	_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 7, uintptr(unsafe.Pointer(&ts)), 0)
	if errno != 0 {
		return 0, errno
	}
	return time.Duration(ts.Nano()), nil
}

type controller struct {
	points  publications
	mu      sync.Mutex
	session *renewal.Session
	permit  contracts.NodeStartPermitV2
}

func (c *controller) expiry(wall time.Time, boot time.Duration) (string, int) {
	if c.session.Remaining(wall, boot) > 0 {
		return "", 0
	}
	if c.session.TotalExpired(wall, boot) {
		return "total_limit", 124
	}
	return "renewal_expired", 123
}
func (c *controller) finish(cause string, code int, child *int64) {
	ts := contracts.Timestamp(c.session.Deadline().UTC().Format(time.RFC3339Nano))
	frame := contracts.SupervisorExitV2{Version: 2, CommandId: c.permit.Claim.CommandId, InstanceId: c.permit.InstanceId, Sequence: c.session.Sequence(), NotAfter: &ts, Cause: cause, ChildExitCode: child}
	exitNamespace(frame, code)
}

// Only PID 1 in a private execution namespace calls this function. Kill every
// descendant, including a process that started a new session. A full stderr
// pipe must never keep the namespace alive while the exit frame is written.
func exitNamespace(frame contracts.SupervisorExitV2, code int) {
	if os.Getpid() != 1 {
		os.Exit(localFailure("exit_pid"))
	}
	time.AfterFunc(100*time.Millisecond, func() { os.Exit(code) })
	// A completed workload with no remaining children needs no broadcast
	// to unrelated Docker exec relays. PID 1 exit closes the namespace.
	// Keep the immediate stop path for cancellation and all deadline cases.
	var status syscall.WaitStatus
	if frame.Cause != "exited" || !childrenGone(&status) {
		if err := syscall.Kill(-1, syscall.SIGKILL); err != nil && err != syscall.ESRCH {
			os.Exit(localFailure("exit_kill"))
		}
	}
	raw, err := json.Marshal(frame)
	if err == nil && len(raw)+1 <= 1024 {
		_, _ = os.Stderr.Write(append(raw, '\n'))
	}
	os.Exit(code)
}
func (c *controller) watchdog() {
	for {
		c.mu.Lock()
		boot, err := bootTime()
		if err != nil {
			c.finish("supervisor_error", localFailure("watch_clock"), nil)
		}
		if cause, code := c.expiry(time.Now(), boot); cause != "" {
			c.finish(cause, code, nil)
		}
		wait := min(100*time.Millisecond, c.session.Remaining(time.Now(), boot))
		c.mu.Unlock()
		time.Sleep(wait)
	}
}
func readFrame(r io.Reader) ([]byte, error) {
	raw, err := io.ReadAll(io.LimitReader(r, frameLimit+1))
	if len(raw) > frameLimit {
		return nil, errors.New("control frame exceeds limit")
	}
	return raw, err
}
func (c *controller) serve(conn *net.UnixConn) {
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(time.Second))
	raw, err := readFrame(conn)
	if err == nil && bytes.HasPrefix(raw, []byte("checkpoint:")) {
		c.checkpoint(raw[len("checkpoint:"):], conn)
		return
	}
	if err != nil || wire.Validate("SupervisorControlRequestV2", raw) != nil {
		return
	}
	var req contracts.SupervisorControlRequestV2
	if json.Unmarshal(raw, &req) != nil || ((req.Operation == "renew") != (req.Renewal != nil)) {
		return
	}
	c.mu.Lock()
	boot, err := bootTime()
	if err != nil {
		c.finish("supervisor_error", localFailure("control_clock"), nil)
	}
	now := time.Now()
	if cause, code := c.expiry(now, boot); cause != "" {
		c.finish(cause, code, nil)
	}
	result := "ok"
	if req.Renewal != nil {
		envelope, _ := json.Marshal(req.Renewal)
		result = c.session.Decide(envelope, now, boot)
	}
	ts := contracts.Timestamp(c.session.Deadline().UTC().Format(time.RFC3339Nano))
	answer := contracts.SupervisorControlResultV2{Nonce: req.Nonce, InstanceId: c.permit.InstanceId, Sequence: c.session.Sequence(), NotAfter: &ts, State: "running", Result: result}
	c.mu.Unlock()
	_ = json.NewEncoder(conn).Encode(answer)
}
func (c *controller) listen(l *net.UnixListener) {
	slots := make(chan struct{}, 4)
	for {
		conn, err := l.AcceptUnix()
		if err != nil {
			return
		}
		select {
		case slots <- struct{}{}:
			go func() { defer func() { <-slots }(); c.serve(conn) }()
		default:
			_ = conn.Close()
		}
	}
}

// PID 1 only. A blocked or closed log pipe must never delay termination.
// Only fixed names reach the local Docker stderr stream, never a receipt.
func localFailure(stage string) int {
	if syscall.SetNonblock(2, true) == nil {
		_, _ = syscall.Write(2, []byte("supervisor125:"+stage+"\n"))
	}
	return 125
}

func runRenewable() int {
	if os.Getpid() != 1 {
		return localFailure("pid")
	}
	if os.Geteuid() != 65532 {
		return localFailure("uid")
	}

	if _, _, err := syscall.Syscall6(syscall.SYS_PRCTL, 4, 0, 0, 0, 0, 0); err != 0 {
		return localFailure("prctl")
	}
	var init supervisorBootstrap
	if json.Unmarshal([]byte(os.Getenv("INV_SUPERVISOR_V2")), &init) != nil {
		return localFailure("bootstrap")
	}
	if bytes.Equal(init.StartKey, init.RenewalKey) {
		return localFailure("keys")
	}

	os.Unsetenv("INV_SUPERVISOR_V2")
	start, digest, err := renewal.VerifyStart(init.Permit, ed25519.PublicKey(init.StartKey))
	if err != nil {
		return localFailure("permit")
	}
	if len(start.Launch.Argv) == 0 {
		return localFailure("argv")
	}
	if start.Launch.TimeoutSeconds > 93600 {
		return localFailure("timeout")
	}

	session, err := renewal.New(start, digest, init.RenewalKey)
	if err != nil {
		return localFailure("session")
	}
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: controlAddress, Net: "unix"})
	if err != nil {
		return localFailure("listen")
	}
	defer l.Close()
	boot, err := bootTime()
	now := time.Now()
	limit, errLimit := time.Parse(time.RFC3339Nano, string(start.Claim.NotAfter))
	issued, errIssued := time.Parse(time.RFC3339Nano, string(start.IssuedAt))
	if err != nil {
		return localFailure("start_clock")
	}
	if errLimit != nil {
		return localFailure("claim_time")
	}
	if errIssued != nil {
		return localFailure("issued_time")
	}
	if !limit.After(issued) {
		return localFailure("claim_order")
	}
	if limit.Sub(issued) > 30*time.Second {
		return localFailure("claim_window")
	}
	if issued.After(now.Add(5 * time.Second)) {
		return localFailure("future")
	}
	if !limit.Add(-5 * time.Second).After(now) {
		return localFailure("claim_expired")
	}
	switch session.Decide(init.Renewal, now, boot) {
	case "accepted":
	case "stale":
		return localFailure("first_stale")
	case "terminal":
		return localFailure("first_terminal")
	default:
		return localFailure("first_rejected")
	}

	c := controller{session: session, permit: start}
	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGTERM, syscall.SIGINT)
	defer signal.Stop(signals)
	go func() {
		<-signals
		c.mu.Lock()
		c.finish("cancelled", 143, nil)
	}()
	go c.watchdog()
	go c.listen(l)
	var childCode *int64
	stage := "workload"
	code := workloadStage(start.Launch.Argv, nil, &stage, func(n int) {
		if n >= 0 {
			value := int64(n)
			childCode = &value
		}
	})
	c.mu.Lock()
	defer c.mu.Unlock()
	boot, err = bootTime()
	if err != nil {
		c.finish("supervisor_error", localFailure("finish_clock"), nil)
	}
	if cause, ec := c.expiry(time.Now(), boot); cause != "" {
		c.finish(cause, ec, nil)
	}
	if childCode != nil && code == int(*childCode) {
		if code != 0 {
			code = 100
		}
		c.finish("exited", code, childCode)
	}
	if code == 143 && childCode == nil {
		c.finish("cancelled", 143, nil)
	}
	c.finish("supervisor_error", localFailure(stage), nil)
	return 125
}
func controlClient(mode string) int {
	// This per-exec relay passes the exact bytes through. PID 1 validates
	// the request schema and signature before mutating its deadline, and
	// inv-node validates the response schema and nonce before recording an
	// ACK. Do not compile the entire contract bundle in each short-lived relay.
	raw, err := readFrame(os.Stdin)
	if err != nil || wire.StrictJSON(raw) != nil {
		return 125
	}
	var req contracts.SupervisorControlRequestV2
	if mode == "--checkpoint" {
		raw = append([]byte("checkpoint:"), raw...)
	} else if json.Unmarshal(raw, &req) != nil || ((req.Operation == "renew") != (mode == "--renew")) {
		return 125
	}
	conn, err := net.DialTimeout("unix", controlAddress, time.Second)
	if err != nil {
		return 125
	}
	defer conn.Close()
	sock := conn.(*net.UnixConn)
	_ = sock.SetDeadline(time.Now().Add(time.Second))
	fd, err := sock.SyscallConn()
	if err != nil {
		return 125
	}
	pid1 := false
	if fd.Control(func(fd uintptr) {
		cred, e := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
		pid1 = e == nil && cred.Pid == 1
	}) != nil || !pid1 {
		return 125
	}
	if _, err = sock.Write(raw); err != nil || sock.CloseWrite() != nil {
		return 125
	}
	if mode == "--checkpoint" {
		response, err := io.ReadAll(io.LimitReader(sock, 98305))
		if err != nil || len(response) > 98304 || wire.StrictJSON(response) != nil {
			return 125
		}
		if _, err = os.Stdout.Write(response); err != nil {
			return 125
		}
		return 0
	}
	response, err := readFrame(sock)
	if err != nil || wire.StrictJSON(response) != nil {
		return 125
	}
	var answer contracts.SupervisorControlResultV2
	if json.Unmarshal(response, &answer) != nil || answer.Nonce != req.Nonce {
		return 125
	}
	if _, err = os.Stdout.Write(response); err != nil {
		return 125
	}
	return 0
}
