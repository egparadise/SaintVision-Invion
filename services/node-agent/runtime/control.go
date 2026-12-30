package runtime

import (
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
"fmt"
	"sync"
	"time"
)

func (d *Docker) commandAbsent(ctx context.Context, id contracts.CommandId) bool {
	filter, _ := json.Marshal(map[string][]string{"label": {"ai.saintvision.command=" + string(id)}})
	var found []struct{ ID string }
	return d.request(ctx, "GET", "/containers/json?all=true&filters="+url.QueryEscape(string(filter)), nil, &found) == nil && found != nil && len(found) == 0
}
func readStream(r io.Reader, stream byte, limit int) ([]byte, error) {
	var data []byte
	for frames := 0; frames < 64; frames++ {
		var h [8]byte
		_, err := io.ReadFull(r, h[:])
		if err == io.EOF {
			return data, nil
		}
		if err != nil || h[0] != stream || h[1] != 0 || h[2] != 0 || h[3] != 0 {
			return nil, ErrEngineUnavailable
		}
		size := int(binary.BigEndian.Uint32(h[4:]))
		if size <= 0 || size > limit-len(data) {
			return nil, ErrEngineUnavailable
		}
		b := make([]byte, size)
		if _, err = io.ReadFull(r, b); err != nil {
			return nil, err
		}
		data = append(data, b...)
	}
	return nil, ErrEngineUnavailable
}
func (d *Docker) control(ctx context.Context, id string, item *contracts.SignedExecutionRenewal) (contracts.SupervisorControlResultV2, error) {
	var zero contracts.SupervisorControlResultV2
	nonce := make([]byte, 32)
	if _, err := rand.Read(nonce); err != nil || !hexID.MatchString(id) {
		return zero, ErrEngineUnavailable
	}
	request := contracts.SupervisorControlRequestV2{Nonce: hex.EncodeToString(nonce), Operation: "status", Renewal: item}
	mode := "--control-status"
	if item != nil {
		request.Operation = "renew"
		mode = "--renew"
	}
	data, _ := json.Marshal(request)
	if len(data) > 16384 {
		return zero, ErrEngineUnavailable
	}
	config := map[string]any{"AttachStdin": true, "AttachStdout": true, "AttachStderr": true, "Tty": false, "Privileged": false, "User": "65532:65532", "Cmd": []string{"/inv-supervisor", mode}}
	var created struct{ ID string }
	if err := d.request(ctx, "POST", "/containers/"+id+"/exec", config, &created); err != nil || !hexID.MatchString(created.ID) {
		return zero, ErrEngineUnavailable
	}
	version, err := d.apiVersion(ctx)
	if err != nil {
		return zero, err
	}
	socket, err := (&net.Dialer{}).DialContext(ctx, "unix", d.socket)
	if err != nil {
		return zero, err
	}
	defer socket.Close()
	deadline := time.Now().Add(2 * time.Second)
	if t, ok := ctx.Deadline(); ok && t.Before(deadline) {
		deadline = t
	}
	if socket.SetDeadline(deadline) != nil {
		return zero, ErrEngineUnavailable
	}
	req, err := http.NewRequestWithContext(ctx, "POST", "http://docker/"+version+"/exec/"+created.ID+"/start", bytes.NewBufferString(`{"Detach":false,"Tty":false}`))
	if err != nil {
		return zero, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Connection", "Upgrade")
	req.Header.Set("Upgrade", "tcp")
	if req.Write(socket) != nil {
		return zero, ErrEngineUnavailable
	}
	reader := bufio.NewReader(socket)
	response, err := http.ReadResponse(reader, req)
	if err != nil || response.StatusCode != 101 {
		return zero, ErrEngineUnavailable
	}
	if _, err = socket.Write(data); err != nil || socket.(*net.UnixConn).CloseWrite() != nil {
		return zero, ErrEngineUnavailable
	}
	raw, err := readStream(reader, 1, 16384)
	var answer contracts.SupervisorControlResultV2
	if err != nil || wire.Validate("SupervisorControlResultV2", raw) != nil || json.Unmarshal(raw, &answer) != nil || answer.Nonce != request.Nonce {
		return zero, ErrEngineUnavailable
	}
	var info struct {
		Running     bool
		ExitCode    *int
		ContainerID string
	}
	if d.request(ctx, "GET", "/exec/"+created.ID+"/json", nil, &info) != nil || info.Running || info.ExitCode == nil || *info.ExitCode != 0 || info.ContainerID != id {
		return zero, ErrEngineUnavailable
	}
	return answer, nil
}

// One bounded, best-effort sink. Never wait on stderr while holding the execution lock.
var supervisorLogs = sync.OnceValue(func() chan string {
	queue := make(chan string, 16)
	go func() {
		for stage := range queue {
			_, _ = os.Stderr.WriteString("supervisor125:" + stage + "\n")
		}
	}()
	return queue
})

func (d *Docker) exitFrame(ctx context.Context, s State, ref contracts.ExecutionRef, minSeq int64) (string, int) {
	return d.exitFrameWithLog(ctx, s, ref, minSeq, supervisorLogs)
}

func (d *Docker) exitFrameWithLog(ctx context.Context, s State, ref contracts.ExecutionRef, minSeq int64, logs func() chan string) (string, int) {
	version, err := d.apiVersion(ctx)
	if err != nil {
		return "unknown", s.ExitCode
	}
	req, err := http.NewRequestWithContext(ctx, "GET", "http://docker/"+version+"/containers/"+s.ID+"/logs?stdout=false&stderr=true&follow=false", nil)
	if err != nil {
		return "unknown", s.ExitCode
	}
	response, err := d.client.Do(req)
	if err != nil {
		return "unknown", s.ExitCode
	}
	defer response.Body.Close()
	raw, err := readStream(response.Body, 2, 1024)
 if bytes.HasPrefix(raw,[]byte("kill-observed ")) {
    var number int
    var empty bool
    if n,_:=fmt.Sscanf(string(raw),"kill-observed %d %t",&number,&empty);n==2 && number>0 && number<4096 {println("kill-class",number,empty)}
    }
    println("local-frame",s.ExitCode,response.StatusCode,len(raw),err==nil)
	if response.StatusCode == 200 && err == nil && s.ExitCode == 125 {
		if stage := supervisorStage(raw); stage != "" {
			select {
			case logs() <- stage:
			default:
			}
		}
	}
	var f contracts.SupervisorExitV2
	if response.StatusCode != 200 || err != nil || !bytes.HasSuffix(raw, []byte("\n")) || bytes.Count(raw, []byte("\n")) != 1 || wire.Validate("SupervisorExitV2", raw) != nil || json.Unmarshal(raw, &f) != nil || f.CommandId != ref.CommandId || f.InstanceId != ref.InstanceId || f.Sequence < max(1, minSeq) || f.NotAfter == nil {
		return "unknown", s.ExitCode
	}
	if f.Cause == "exited" && f.ChildExitCode != nil {
		if (*f.ChildExitCode == 0 && s.ExitCode == 0) || (*f.ChildExitCode != 0 && s.ExitCode == 100) {
			return f.Cause, int(*f.ChildExitCode)
		}
	}
	expected, ok := map[string]int{"cancelled": 143, "renewal_expired": 123, "total_limit": 124}[f.Cause]
	if ok && s.ExitCode == expected && f.ChildExitCode == nil {
		return f.Cause, s.ExitCode
	}
	return "unknown", s.ExitCode
}

// Diagnostics never influence the exit frame, cause, or receipt.
func supervisorStage(raw []byte) string {
	line, _, ok := bytes.Cut(raw, []byte("\n"))
	if !ok || !bytes.HasPrefix(line, []byte("supervisor125:")) {
		return ""
	}
	stage := string(line[len("supervisor125:"):])
	switch stage {
	case "pid", "uid", "prctl", "bootstrap", "keys", "permit", "argv", "timeout", "session", "listen",
		"start_clock", "claim_time", "issued_time", "claim_order", "claim_window", "future", "claim_expired",
		"first_stale", "first_terminal", "first_rejected", "watch_clock", "control_clock", "finish_clock",
		"exit_pid", "exit_kill", "input", "manifest", "seed", "terminal_spec", "terminal_open", "child_start",
		"terminal_failed", "child_kill", "child_reap", "terminal_finish", "capture", "workspace_output",
		"output", "child_wait", "workload":
		return stage
	}
	return ""
}
