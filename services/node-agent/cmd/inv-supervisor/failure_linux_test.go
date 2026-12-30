package main

import (
	"os"
	"os/exec"
	"testing"
)

func TestLocalSupervisorFailure(t *testing.T) {
	if os.Getenv("INV_LOCAL_FAILURE_TEST") == "1" {
		os.Exit(runRenewable())
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestLocalSupervisorFailure$")
	cmd.Env = append(os.Environ(), "INV_LOCAL_FAILURE_TEST=1")
	out, err := cmd.CombinedOutput()
	if err == nil || cmd.ProcessState.ExitCode() != 125 || string(out) != "supervisor125:pid\n" {
		t.Fatal("wrong failure or output")
	}
}

func TestWorkspaceFailureStage(t *testing.T) {
	t.Setenv("INV_WORKSPACE_INPUT", "invalid")
	var stage string
	if workloadStage([]string{"unused"}, nil, &stage, nil) != 125 || stage != "input" {
		t.Fatal("input")
	}
}
