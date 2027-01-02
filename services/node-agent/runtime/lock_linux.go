//go:build linux

package runtime

import (
	"errors"
	"os"
	"strconv"
	"syscall"

	"golang.org/x/sys/unix"
)

func lockJournal(path string) (*os.File, error) {
	fd, err := syscall.Open(path, syscall.O_CREAT|syscall.O_RDWR|syscall.O_NOFOLLOW, 0600)
	if err != nil {
		return nil, errors.New("NODE-0011: journal lock unavailable")
	}
	file := os.NewFile(uintptr(fd), path)
	if err = syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		_ = file.Close()
		return nil, errors.New("NODE-0011: another Node worker owns journal")
	}
	return file, nil
}

func openInitial(root string) (*os.File, error) {
	fd, err := unix.Open(root, unix.O_TMPFILE|unix.O_WRONLY|unix.O_CLOEXEC, 0600)
	if err != nil {
		return nil, err
	}
	return os.NewFile(uintptr(fd), root), nil
}

func publishInitial(file *os.File, path string) error {
	// Follow only our own descriptor. Unlike AT_EMPTY_PATH this does not
	// require CAP_DAC_READ_SEARCH. linkat never replaces an existing name.
	src := "/proc/self/fd/" + strconv.Itoa(int(file.Fd()))
	if err := unix.Linkat(unix.AT_FDCWD, src, unix.AT_FDCWD, path, unix.AT_SYMLINK_FOLLOW); err != nil {
		return &os.PathError{Op: "NODE-0013: publish initial journal entry", Path: path, Err: err}
	}
	return nil
}
