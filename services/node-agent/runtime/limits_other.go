//go:build !linux

package runtime

func readLimits(path string) ([]byte, error) { return nil, ErrEngineUnavailable }
