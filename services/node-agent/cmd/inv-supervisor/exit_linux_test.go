package main

import (
	"bufio"
	"errors"
	"io"
	"os"
	"os/exec"
	"strconv"
	"syscall"
	"testing"
	"time"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
)

func TestWorkloadSignalExit(t *testing.T) {
	var child int
	got := workload([]string{"/bin/sh", "-c", "kill -TERM $$"}, nil, func(code int) { child = code })
	if got != 143 || child != 143 {
		t.Fatalf("child SIGTERM: workload %d, child %d", got, child)
	}
}

// This test deliberately runs the termination path only inside a fresh PID
// namespace. The detached sleeper holds the notification pipe until killed.
func TestExitWithFullStderrAndDetachedChild(t *testing.T) {
	if os.Getenv("INV_EXIT_NS_HELPER") == "1" {
		if os.Getpid() != 1 {
			os.Exit(90)
		}
		child := exec.Command("/bin/sleep", "10")
		child.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
		witness := os.NewFile(3, "child lifetime")
		child.ExtraFiles = []*os.File{witness}
		if child.Start() != nil {
			os.Exit(91)
		}
		witness.Close()
		fd := int(os.Stderr.Fd())
		if syscall.SetNonblock(fd, true) != nil {
			os.Exit(92)
		}
		block := make([]byte, 4096)
		// Fill even the residual space at the end of the pipe.
		for _, chunk := range [][]byte{block, block[:1]} {
			for {
				_, err := syscall.Write(fd, chunk)
				if errors.Is(err, syscall.EAGAIN) {
					break
				}
				if err != nil {
					os.Exit(93)
				}
			}
		}
		if syscall.SetNonblock(fd, false) != nil {
			os.Exit(94)
		}
		os.Stdout.WriteString("ready\n")
		exitNamespace(contracts.SupervisorExitV2{Cause: "cancelled", Version: 2}, 143)
	}
	if os.Getenv("INV_TEST_EXIT_PIDNS") != "1" {
		t.Skip("requires a runner authorized to create private PID namespaces")
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestExitWithFullStderrAndDetachedChild$")
	cmd.SysProcAttr = &syscall.SysProcAttr{Cloneflags: syscall.CLONE_NEWPID}
	cmd.Env = append(os.Environ(), "INV_EXIT_NS_HELPER=1")
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer r.Close()
	defer w.Close()
	cmd.ExtraFiles = []*os.File{w}
	full, err := cmd.StderrPipe()
	if err != nil {
		t.Fatal(err)
	}
	defer full.Close()
	ready, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer cmd.Process.Kill()
	w.Close()
	if msg, err := bufio.NewReader(ready).ReadString('\n'); err != nil || msg != "ready\n" {
		t.Fatalf("helper startup: %q %v", msg, err)
	}
	start := time.Now()
	if err = r.SetReadDeadline(start.Add(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	var b [1]byte
	if _, err = r.Read(b[:]); err != io.EOF {
		t.Fatalf("detached child still holds pipe: %v", err)
	}
	if err := cmd.Wait(); err == nil || cmd.ProcessState.ExitCode() != 143 {
		t.Fatalf("PID 1 exit: %s %v", strconv.Itoa(cmd.ProcessState.ExitCode()), err)
	}
	if d := time.Since(start); d > time.Second {
		t.Fatalf("blocked exit frame delayed shutdown: %s", d)
	}
}
