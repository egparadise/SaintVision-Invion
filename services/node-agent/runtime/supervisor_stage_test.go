package runtime

import (
	"context"
	"encoding/binary"
	"fmt"
	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"net/http"
	"testing"
	"time"
)

func TestSupervisorStage(t *testing.T) {
	for _, stage := range []string{"claim_expired", "first_stale", "watch_clock", "child_wait", "seed", "exit_kill"} {
		if got := supervisorStage([]byte("supervisor125:" + stage + "\n{}\n")); got != stage {
			t.Fatal(stage)
		}
	}
	for _, raw := range []string{"", "supervisor125:private\n", "supervisor125:claim_expired extra\n", "supervisor125:pid", "other\nsupervisor125:pid\n", "supervisor125:seed\r\n"} {
		if supervisorStage([]byte(raw)) != "" {
			t.Fatal("unexpected diagnostic")
		}
	}
}

func TestExitFrameFullDiagnosticQueue(t *testing.T) {
	d := testDocker(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/version" {
			fmt.Fprint(w, `{"ApiVersion":"1.45","MinAPIVersion":"1.24","Os":"linux"}`)
			return
		}
		msg := "supervisor125:claim_expired\n"
		h := [8]byte{2}
		binary.BigEndian.PutUint32(h[4:], uint32(len(msg)))
		w.Write(h[:])
		fmt.Fprint(w, msg)
	})
	q := make(chan string, 1)
	q <- "full"
	done := make(chan bool, 1)
	go func() {
		cause, code := d.exitFrameWithLog(context.Background(), State{ID: "test", ExitCode: 125}, contracts.ExecutionRef{}, 0, func() chan string { return q })
		done <- cause == "unknown" && code == 125
	}()
	select {
	case ok := <-done:
		if !ok || <-q != "full" {
			t.Fatal("exit or queue changed")
		}
	case <-time.After(2 * time.Second):
		<-q
		t.Fatal("diagnostics blocked receipt")
	}
}
