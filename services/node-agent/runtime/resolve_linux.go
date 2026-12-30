package runtime

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
)

type engineIdentity struct {
	Engine, Boot, Ticks, Socket string
	PID                         int
}
type createAudit struct {
	Command, Intent string
	UID             int
	LoginUID        string
	At              time.Time
	Engine          engineIdentity
}

var noProof = errors.New("engine restart or container absence not established; preserve unresolved execution")

func ticks(pid int) (string, error) {
	raw, err := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
	if err != nil {
		return "", err
	}
	fields := strings.Fields(string(raw)[strings.LastIndexByte(string(raw), ')')+1:])
	if len(fields) < 20 {
		return "", noProof
	}
	if _, err = strconv.ParseUint(fields[19], 10, 64); err != nil {
		return "", noProof
	}
	return fields[19], nil
}

// Only a direct local daemon can supply a restart witness. A proxy, an
// unidentifiable peer, and systemd socket activation without peer identity
// cannot establish the old engine process is gone.
func (d *Docker) witness(ctx context.Context, expected string) (engineIdentity, error) {
	var zero engineIdentity
	sock, err := (&net.Dialer{}).DialContext(ctx, "unix", d.socket)
	if err != nil {
		return zero, noProof
	}
	defer sock.Close()
	fd, err := sock.(*net.UnixConn).SyscallConn()
	if err != nil {
		return zero, noProof
	}
	var cred *syscall.Ucred
	if fd.Control(func(n uintptr) { cred, _ = syscall.GetsockoptUcred(int(n), syscall.SOL_SOCKET, syscall.SO_PEERCRED) }) != nil || cred == nil || cred.Uid != 0 || cred.Pid <= 1 {
		return zero, noProof
	}
	pid := int(cred.Pid)
	comm, err := os.ReadFile(fmt.Sprintf("/proc/%d/comm", pid))
	if err != nil || strings.TrimSpace(string(comm)) != "dockerd" {
		return zero, noProof
	}
	stamp, err := ticks(pid)
	if err != nil {
		return zero, noProof
	}
	boot, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil || len(strings.TrimSpace(string(boot))) != 36 {
		return zero, noProof
	}
	var info struct{ ID string }
	if expected == "" || d.request(ctx, "GET", "/info", nil, &info) != nil || info.ID != expected {
		return zero, noProof
	}
	return engineIdentity{expected, strings.TrimSpace(string(boot)), stamp, d.socket, pid}, nil
}

func (r *Runner) ResolveCreate(parent context.Context, id, limits string, resolve bool) error {
	raw, _ := json.Marshal(id)
	if len(id) != 36 || strings.ContainsAny(id, "/\\.") || wire.Validate("CommandId", raw) != nil {
		return noProof
	}
	ctx, cancel := context.WithTimeout(parent, 15*time.Second)
	defer cancel()
	settings, err := readLimits(limits)
	if err != nil {
		return err
	}
	if err = r.loadSettings(ctx, settings, true); err != nil {
		return err
	}
	rec, receipt, err := r.journal.Get(id)
	if err != nil || rec == nil || rec.V2 == nil || rec.Creation != "create_unconfirmed" || receipt != nil || rec.CleanupID != "" || rec.NeverStarted {
		return noProof
	}
	start, err := r.checkExisting(rec, true)
	if err != nil {
		return err
	}
	e := newExecution(*rec, start)
	for _, suffix := range []string{"progress", "report"} {
		if _, err = os.Lstat(e.path(r, suffix)); !os.IsNotExist(err) {
			return noProof
		}
	}
	d := r.long.docker
	current, err := d.witness(ctx, rec.EngineID)
	if err != nil {
		return err
	}
	login, err := os.ReadFile("/proc/self/loginuid")
	if err != nil {
		return noProof
	}
	audit := createAudit{id, rec.Hash, os.Getuid(), strings.TrimSpace(string(login)), time.Now().UTC(), current}
	path := e.path(r, "witness")
	if !resolve {
		if _, err = os.Lstat(path); !os.IsNotExist(err) {
			return noProof
		}
		return r.journal.createAtomic(path, audit)
	}
	var prior createAudit
	if readPrivate(path, &prior) != nil || prior.Command != id || prior.Intent != rec.Hash || prior.Engine.Engine != current.Engine || prior.Engine.Socket != current.Socket || prior.Engine.PID <= 1 || prior.Engine.Ticks == "" || prior.Engine.Boot == "" || prior.Engine == current {
		return noProof
	}
	if prior.Engine.Boot == current.Boot {
		old, err := ticks(prior.Engine.PID)
		if (err == nil && old == prior.Engine.Ticks) || (err != nil && !os.IsNotExist(err)) {
			return noProof
		}
	}
	if _, err = d.Inspect(ctx, rec.Name, *rec); !errors.Is(err, ErrAbsent) || !d.commandAbsent(ctx, rec.Claim.CommandId) {
		return noProof
	}
	if end, err := d.witness(ctx, rec.EngineID); err != nil || end != current {
		return noProof
	}
	path = e.path(r, "resolution")
	var previous createAudit
	if err = readPrivate(path, &previous); os.IsNotExist(err) {
		if err = r.journal.createAtomic(path, audit); err != nil {
			return err
		}
	} else if err != nil || previous.Command != id || previous.Intent != rec.Hash || previous.Engine != current {
		return noProof
	}
	return r.prepare(ctx, e, State{ExitCode: -1}, "unknown")
}
