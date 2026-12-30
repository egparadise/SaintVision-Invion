package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

// Exercise the shipped Python dispatch as well as the real PID 1 and observer.
func TestFixedFloorPackagedHost(t *testing.T) {
	if os.Getenv("GITHUB_ACTIONS") != "true" && os.Getenv("INV_RUN_FIXED_FLOOR_DOCKER") != "1" {
		t.Skip("requires disposable Linux Docker and a private mount namespace")
	}
	repo, err := filepath.Abs("../../../..")
	if err != nil {
		t.Fatal(err)
	}
	python, err := exec.LookPath("python")
	if err != nil {
		t.Fatal(err)
	}
	tmp := t.TempDir()
	binary := filepath.Join(tmp, "inv-node")
	operator := filepath.Join(tmp, "operator.tar")
	build := exec.Command("go", "build", "-o", binary, ".")
	build.Env = append(os.Environ(), "CGO_ENABLED=0")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build: %v %s", err, out)
	}
	pack := exec.Command(python, "-B", filepath.Join(repo, "tools", "package_normal_renewal.py"), "--repository", repo, "--output", operator)
	if out, err := pack.CombinedOutput(); err != nil {
		t.Fatalf("package: %v %s", err, out)
	}
	cmd := exec.Command("sudo", "-n", "unshare", "--mount", "--propagation", "private", python, "-B", "testdata/fixed_floor_host.py", repo, binary, operator)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("host observation: %v %s", err, out)
	}
	t.Log(string(out))
}
