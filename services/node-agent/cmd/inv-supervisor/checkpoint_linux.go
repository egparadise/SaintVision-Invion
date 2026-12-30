package main

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"os"
	"strconv"
	"sync"
	"syscall"
	"time"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/workspace"
)

type publications struct {
	mu     sync.Mutex
	hashes [16]string
	count  int
}

const readFlags = syscall.O_RDONLY | syscall.O_CLOEXEC | syscall.O_NOFOLLOW | syscall.O_NONBLOCK

func readPart(dir int, name string, limit int) ([]byte, error) {
	fd, err := syscall.Openat(dir, name, readFlags, 0)
	if err != nil {
		return nil, err
	}
	f := os.NewFile(uintptr(fd), name)
	defer f.Close()
	var a, b syscall.Stat_t
	if syscall.Fstat(fd, &a) != nil || a.Mode&syscall.S_IFMT != syscall.S_IFREG || a.Nlink != 1 || a.Size < 1 || a.Size > int64(limit) {
		return nil, workspace.ErrInvalid
	}
	raw, err := io.ReadAll(io.LimitReader(f, int64(limit)+1))
	if err != nil || int64(len(raw)) != a.Size || syscall.Fstat(fd, &b) != nil || a.Ctim != b.Ctim || a.Mtim != b.Mtim || b.Size != a.Size || b.Nlink != 1 {
		return nil, workspace.ErrInvalid
	}
	return raw, nil
}

func (p *publications) read(root string, seq int64, id contracts.WorkspaceId) ([]byte, string, int) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if seq < 1 || seq > 16 || seq > int64(p.count+1) {
		return nil, "", 409
	}
	missing := 409
	if seq > int64(p.count) {
		missing = 404
	}
	dir, err := syscall.Open(root, readFlags|syscall.O_DIRECTORY, 0)
	if errors.Is(err, syscall.ENOENT) {
		return nil, "", missing
	}
	if err != nil {
		return nil, "", 409
	}
	defer syscall.Close(dir)
	name := strconv.FormatInt(seq, 10)
	marker, err := readPart(dir, name+".ready", 64)
	if errors.Is(err, syscall.ENOENT) {
		return nil, "", missing
	}
	if err != nil || len(marker) != 64 {
		return nil, "", 409
	}
	raw, err := readPart(dir, name+".json", workspace.CheckpointBytes)
	sum := sha256.Sum256(raw)
	hash := hex.EncodeToString(sum[:])
	if err != nil || string(marker) != hash || workspace.Checkpoint(raw, id) != nil {
		return nil, "", 409
	}
	// Confirm the publication under the original name, including the directory.
	again, err := syscall.Open(root, readFlags|syscall.O_DIRECTORY, 0)
	if err != nil {
		return nil, "", 409
	}
	defer syscall.Close(again)
	var a, b syscall.Stat_t
	if syscall.Fstat(dir, &a) != nil || syscall.Fstat(again, &b) != nil || a.Dev != b.Dev || a.Ino != b.Ino {
		return nil, "", 409
	}
	check, err := readPart(again, name+".ready", 64)
	if err != nil || string(check) != hash {
		return nil, "", 409
	}
	if seq <= int64(p.count) && p.hashes[seq-1] != hash {
		return nil, "", 409
	}
	p.hashes[seq-1] = hash
	p.count = max(p.count, int(seq))
	return raw, hash, 200
}

// Keep file I/O outside the lease mutex. PID 1 owns this bounded history,
// which ends with the execution and survives node-agent restarts.
func (c *controller) checkpoint(request []byte, w io.Writer) {
	var q contracts.NodeCheckpointRequestV2
	if json.Unmarshal(request, &q) != nil || wire.Validate("NodeCheckpointRequestV2", request) != nil {
		return
	}
	start := c.permit
	out := json.NewEncoder(w)
	if start.InstanceId != q.InstanceId || start.Claim.CommandId != q.CommandId || start.Claim.ClaimId != q.ClaimId || !workspace.CheckpointEnabled(start.Launch) {
		_ = out.Encode(409)
		return
	}
	raw, sha, status := c.points.read("/tmp/inv-checkpoint-v1", q.Sequence, start.Launch.WorkspaceId)
	c.mu.Lock()
	boot, err := bootTime()
	if err != nil || c.session.Remaining(time.Now(), boot) <= 0 {
		status = 409
	}
	c.mu.Unlock()
	if status != 200 {
		_ = out.Encode(status)
		return
	}
	_ = out.Encode(contracts.NodeCheckpointResultV2{CommandId: q.CommandId, ClaimId: q.ClaimId, InstanceId: q.InstanceId, Sequence: q.Sequence, InputSha256: start.Launch.WorkspaceInput.Sha256, Sha256: sha, SizeBytes: int64(len(raw)), DataBase64: base64.StdEncoding.EncodeToString(raw)})
}
