//go:build linux && fleettrustfixture

package main

import (
	"os"
	"testing"
)

// Exercised by the image job as the serving UID inside each disposable image.
func TestInstalledFixedApprovalTrust(t *testing.T) {
	expected := os.Getenv("SYNTHETIC_APPROVAL_MOUNT")
	if expected == "" {
		t.Fatal("explicit trust fixture required")
	}
	if os.Geteuid() != 1000 {
		t.Fatal("not running as the serving UID")
	}
	for _, name := range []string{"operator.pub", "operator.spki-sha256"} {
		path := transitionTrust + "/" + name
		data, err := readTransitionInput(path, true)
		if expected == "valid" {
			if err != nil || len(data) == 0 {
				t.Fatal("independent public trust unreadable")
			}
			if f, err := os.OpenFile(path, os.O_WRONLY, 0); err == nil {
				f.Close()
				t.Fatal("serving account can write public trust")
			}
		} else if err == nil && (expected != "missing-key" || name == "operator.pub") {
			t.Fatal("invalid trust accepted")
		}
	}
}
