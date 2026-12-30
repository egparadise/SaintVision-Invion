package main

import (
	"os"
	"syscall"
	"time"
)

// After child.Wait, PID 1 adopts the workload's orphaned descendants.
// __WALL includes clone children even when their exit signal isn't SIGCHLD.
// A Docker exec process may share the PID namespace without being our child.
// Never identify a trusted process by its name, executable or arguments.
func quiesceWorkspace() string {
	if os.Getpid() != 1 {
		return "child_reap"
	}
	return drainWorkspace(func() (int, error) {
		var status syscall.WaitStatus
		return syscall.Wait4(-1, &status, syscall.WALL|syscall.WNOHANG, nil)
	}, func() error { return syscall.Kill(-1, syscall.SIGKILL) }, aloneInNamespace)
}

func drainWorkspace(wait func() (int, error), kill func() error, alone func() (bool, error)) string {
	// Reaping remains under the existing execution watchdog. Only after
	// ECHILD and a nonempty namespace do we allow a single half-second
	// grace period for external processes, never extending the lease.
	var deadline time.Time
	signalled := false
	for deadline.IsZero() || time.Now().Before(deadline) {
		pid, err := wait()
		switch {
		case err == syscall.EINTR || (err == nil && pid > 0):
			continue
		case err == nil && pid == 0:
			if !signalled {
				if err := kill(); err != nil && err != syscall.ESRCH {
					return "child_kill"
				}
				signalled = true
			}
		case err == syscall.ECHILD:
			// No workload tree remains. A concurrent external relay must also
			// disappear before capture. A failed or incomplete scan is not proof.
			empty, err := alone()
			if err != nil {
				return "child_scan"
			}
			if empty && (deadline.IsZero() || time.Now().Before(deadline)) {
				return ""
			}
			if deadline.IsZero() {
				deadline = time.Now().Add(500 * time.Millisecond)
			}
		default:
			return "child_reap"
		}
		time.Sleep(5 * time.Millisecond)
	}
	return "child_busy"
}

func aloneInNamespace() (bool, error) {
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return false, err
	}
	init := false
	for _, entry := range entries {
		name := entry.Name()
		if name == "1" {
			init = true
		} else if name[0] >= '0' && name[0] <= '9' {
			return false, nil
		}
	}
	if !init {
		return false, syscall.ENOENT
	}
	return true, nil
}

func childrenGone(status *syscall.WaitStatus) bool {
	_, err := syscall.Wait4(-1, status, syscall.WALL|syscall.WNOHANG, nil)
	return err == syscall.ECHILD
}
