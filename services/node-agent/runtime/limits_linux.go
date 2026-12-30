package runtime

import (
	"errors"
	"io"
	"os"
	"syscall"
)

func readLimits(path string) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Sys().(*syscall.Stat_t).Uid != 0 || info.Mode().Perm()&0022 != 0 || info.Size() > 65536 {
		return nil, errors.New("root-owned limits file required")
	}
	return io.ReadAll(io.LimitReader(f, 65537))
}
