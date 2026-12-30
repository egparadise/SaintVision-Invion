//go:build !linux

package main

import (
	"errors"
	"os"
	"path/filepath"
)

func readTransitionInput(path string, fixedLayout bool) ([]byte, error) {
	if filepath.Dir(path) == transitionTrust {
		return nil, errors.New("transition trust requires Linux")
	}
	return os.ReadFile(path)
}
