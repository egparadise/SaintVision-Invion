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
	if os.Getenv("INV_TEST_HEAVY_CHILD") == "1" {
		child := exec.Command("python3", "-c", "import time; buf=bytearray(512*1024*1024); open('/tmp/allocated','w').close(); time.sleep(15)")
		child.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
		if err := child.Start(); err != nil {
			t.Fatal(err)
		}
		until := time.Now().Add(10 * time.Second)
		for {
			if _, err := os.Stat("/tmp/allocated"); err == nil {
				break
			}
			if time.Now().After(until) {
				t.Fatal("allocation not observed")
			}
			time.Sleep(10 * time.Millisecond)
		}
		began := time.Now()
		if got := quiesceWorkspace(); got != "" {
			t.Fatal(got)
		}
		t.Log("heavy child drain ms", time.Since(began).Milliseconds())
		child.Process.Release()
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

func TestReapingPrecedesExternalGrace(t *testing.T) {
	calls := 0
	wait := func() (int, error) {
		calls++
		switch calls {
		case 1:
			return 0, nil
		case 2:
			time.Sleep(550 * time.Millisecond)
			return 42, nil
		default:
			return -1, syscall.ECHILD
		}
	}
	scans := 0
	got := drainWorkspace(wait, func() error { return nil }, func() (bool, error) { scans++; return scans == 2, nil })
	if got != "" || calls != 4 {
		t.Fatal(got, calls)
	}
	if got := drainWorkspace(func() (int, error) { return 0, nil }, func() error { return syscall.EACCES }, nil); got != "child_kill" {
		t.Fatal(got)
	}
}
