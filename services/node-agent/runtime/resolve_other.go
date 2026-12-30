//go:build !linux

package runtime

import "context"

func (r *Runner) ResolveCreate(context.Context, string, string, bool) error {
	return ErrEngineUnavailable
}
