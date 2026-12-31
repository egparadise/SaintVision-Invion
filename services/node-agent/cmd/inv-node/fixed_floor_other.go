//go:build !linux

package main

import (
	"errors"
	node "github.com/egparadise/SaintVision-Invion/services/node-agent/runtime"
)

func observeFixedFloor(_ node.Config, _, _, _, _, _ string, _ int, _ int64, _ bool) (map[string]any, error) {
	return nil, errors.New("fixed layout observation requires Linux")
}

func fixedStorageReader(_ node.Config, _ []string) (func() ([]byte, error), error) {
	return nil, errors.New("fixed storage layout requires Linux")
}
