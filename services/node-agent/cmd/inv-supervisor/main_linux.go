//go:build linux

// The trusted PID 1 watchdog is baked into each approved image. Its timer survives
// Node-agent death; exiting PID 1 terminates all descendants in this PID namespace.
package main

import (
	"encoding/json"
	"flag"
	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/workspace"
	"os"
	"os/exec"
	"os/signal"
	"syscall"
	"time"
)

func main() {
	if len(os.Args) == 2 {
		switch os.Args[1] {
		case "--renew", "--control-status":
			os.Exit(controlClient(os.Args[1]))
		case "--renewable":
			os.Exit(runRenewable())
		}
	}
	if len(os.Args) == 2 && os.Args[1] == "--terminal-frame" {
		os.Exit(terminalFrame())
	}
	os.Exit(run())
}
func run() int {
	var expiry string
	var seconds int
	flag.StringVar(&expiry, "not-after", "", "signed upper deadline")
	flag.IntVar(&seconds, "timeout", 0, "maximum workload duration")
	flag.Parse()
	if os.Getpid() != 1 || os.Geteuid() != 65532 || seconds < 1 || seconds > 30 || len(flag.Args()) == 0 {
		return 125
	}
	// A workload with the same UID must not ptrace/alter its trusted parent.
	if _, _, err := syscall.Syscall6(syscall.SYS_PRCTL, 4, 0, 0, 0, 0, 0); err != 0 {
		return 125
	}
	now := time.Now()
	deadline, err := time.Parse(time.RFC3339Nano, expiry)
	if err != nil {
		return 125
	}
	remaining := deadline.Sub(now) - 5*time.Second
	if remaining <= 0 {
		return 124
	}
	if limit := time.Duration(seconds) * time.Second; remaining > limit {
		remaining = limit
	}
	// Covers input materialization and final capture as well as child execution.
	watchdog := time.AfterFunc(time.Until(now.Add(remaining)), func() { os.Exit(124) })
	defer watchdog.Stop()
	timer := time.NewTimer(time.Until(now.Add(remaining)))
	defer timer.Stop()
	return workload(flag.Args(), timer.C, nil)
}

func workload(argv []string, expiry <-chan time.Time, childExit func(int)) int {
	var stage string
	return workloadStage(argv, expiry, &stage, childExit)
}
func workloadStage(argv []string, expiry <-chan time.Time, stage *string, childExit func(int)) int {
	var err error
	syscall.Umask(0077)
	var input *contracts.WorkspaceInput
	workspaceID := contracts.WorkspaceId(os.Getenv("INV_WORKSPACE_ID"))
	if raw := os.Getenv("INV_WORKSPACE_INPUT"); raw != "" {
		if json.Unmarshal([]byte(raw), &input) != nil || input == nil {
			*stage = "input"
			return 125
		}
		snapshot, err := workspace.Input(input, workspaceID)
		if err != nil {
			*stage = "manifest"
			return 125
		}
		if workspace.Seed("/workspace", snapshot) != nil {
			*stage = "seed"
			return 125
		}
	}
	os.Unsetenv("INV_WORKSPACE_INPUT")
	os.Unsetenv("INV_WORKSPACE_ID")
	child := exec.Command(argv[0], argv[1:]...)
	child.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	stdout, stderr := &outputBuffer{}, &outputBuffer{}
	child.Stdout, child.Stderr = stdout, stderr
	child.WaitDelay = 100 * time.Millisecond
	child.Env = []string{"PATH=/usr/bin:/bin", "HOME=/workspace"}
	var terminal *terminalPTY
	if raw := os.Getenv("INV_TERMINAL_SPEC"); raw != "" {
		var spec contracts.TerminalSpec
		command := contracts.CommandId(os.Getenv("INV_TERMINAL_COMMAND"))
		encoded, _ := json.Marshal(command)
		if input == nil || wire.Validate("TerminalSpec", []byte(raw)) != nil || wire.Validate("CommandId", encoded) != nil || json.Unmarshal([]byte(raw), &spec) != nil {
			*stage = "terminal_spec"
			return 125
		}
		terminal, err = openTerminal(spec, command, child)
		if err != nil {
			*stage = "terminal_open"
			return 125
		}
		defer terminal.close()
	}
	os.Unsetenv("INV_TERMINAL_SPEC")
	os.Unsetenv("INV_TERMINAL_COMMAND")
	if err := child.Start(); err != nil {
		*stage = "child_start"
		return 126
	}
	if terminal != nil {
		terminal.start(stdout)
	}
	completed := make(chan error, 1)
	go func() { completed <- child.Wait() }()
	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGTERM, syscall.SIGINT)
	defer signal.Stop(signals)
	select {
	case err := <-completed:
		exitCode := child.ProcessState.ExitCode()
		if childExit != nil && exitCode < 0 {
			if status, ok := child.ProcessState.Sys().(syscall.WaitStatus); ok && status.Signaled() {
				exitCode = 128 + int(status.Signal())
			}
		}
		if terminal != nil && err != nil {
			_ = syscall.Kill(-1, syscall.SIGKILL)
			if terminal.finish() != nil {
				*stage = "terminal_failed"
				return 122
			}
		}
		if input != nil && err == nil {
			// Private PID namespace: no descendant may mutate files during capture.
			if err := syscall.Kill(-1, syscall.SIGKILL); err != nil && err != syscall.ESRCH {
				*stage = "kill_other"
                switch err {
                case syscall.EPERM: *stage="kill_perm"
                case syscall.EINVAL: *stage="kill_invalid"
                case syscall.EAGAIN: *stage="kill_again"
                case syscall.EINTR: *stage="kill_intr"
                }
                if entries,e:=os.ReadDir("/proc"); e==nil {
                    for _,entry:=range entries {
                        if name:=entry.Name(); name!="1" && name[0]>='0' && name[0]<='9' {
                            *stage+="_busy"
                            break
                        }
                    }
                }
				return 125
			}
			for {
				var status syscall.WaitStatus
				_, err := syscall.Wait4(-1, &status, 0, nil)
				if err == syscall.ECHILD {
					break
				}
				if err == syscall.EINTR {
					continue
				}
				if err != nil {
					*stage = "child_reap"
					return 125
				}
			}
			if terminal != nil && terminal.finish() != nil {
				*stage = "terminal_finish"
				return 122
			}
			snapshot, err := workspace.Capture("/workspace", workspaceID)
			if err != nil {
				*stage = "capture"
				return 122
			}
			*stage = "workspace_output"
			code := emitWorkspaceOutput(stdout, stderr, input, snapshot)
			if code == 0 && childExit != nil {
				childExit(0)
			}
			return code
		}
		_, exitedWithError := err.(*exec.ExitError)
		if err == nil || (exitedWithError && exitCode >= 0) {
			// For v2, only publish a child result once its output was captured.
			if childExit != nil {
				*stage = "output"
				if code := emitOutput(stdout, stderr, 0); code != 0 {
					return code
				}
				childExit(exitCode)
				return exitCode
			}
			return emitOutput(stdout, stderr, exitCode)
		}
		*stage = "child_wait"
		return 127
	case <-expiry:
		_ = syscall.Kill(-child.Process.Pid, syscall.SIGKILL)
		return 124
	case <-signals:
		_ = syscall.Kill(-child.Process.Pid, syscall.SIGKILL)
		return 143
	}
}
