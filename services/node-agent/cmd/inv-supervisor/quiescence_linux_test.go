package main

import (
	"os"
	"os/exec"
	"syscall"
	"testing"
	"time"
)

// Run this test binary as PID 1 in an isolated Docker PID namespace.
// Never broadcast a signal from a host test process.
func TestWorkspaceNamespaceBarrier(t *testing.T) {
	if os.Getpid() != 1 || os.Getenv("INV_TEST_WORKSPACE_PID1") != "1" {
		t.Skip("requires a private PID namespace")
	}
	if os.Getenv("INV_TEST_BUSY_EXEC") == "1" {
		until := time.Now().Add(10 * time.Second)
		for {
			if _, err := os.Stat("/tmp/exec-started"); err == nil {
				break
			}
			if time.Now().After(until) {
				t.Fatal("missing external process")
			}
			time.Sleep(10 * time.Millisecond)
		}
		if got := quiesceWorkspace(); got != "child_busy" {
			t.Fatal("external process was not refused", got)
		}
		return
	}
	for _, program := range []string{
		"sleep 20",
		"while true; do sleep 0.01 & wait; done",
	} {
		// The late writer has its own session. No executable or argv is exempt.
		child := exec.Command("/bin/sh", "-c", program, "inv-supervisor", "--control-status")
		child.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
		if err := child.Start(); err != nil {
			t.Fatal(err)
		}
		time.Sleep(50 * time.Millisecond)
		if got := quiesceWorkspace(); got != "" {
			t.Fatal(got)
		}
		if empty, err := aloneInNamespace(); err != nil || !empty {
			t.Fatal("survivor")
		}
		if err := syscall.Kill(child.Process.Pid, 0); err != syscall.ESRCH {
			t.Fatal("writer survived")
		}
		child.Process.Release()
	}
}
