package main

import (
	"errors"
	"io"
	"os"
	"path/filepath"
	"syscall"
)

// The platform owns both sides of the fixed link. Open the exact target using
// directory descriptors so a payload-controlled link is never followed.
func readTransitionInput(path string, fixedLayout bool) ([]byte, error) {
	if filepath.Dir(path) != transitionTrust {
		return os.ReadFile(path)
	}
	denied := errors.New("independent transition trust unavailable")
	name := filepath.Base(path)
	if name != "operator.pub" && name != "operator.spki-sha256" {
		return nil, denied
	}
	info, err := os.Lstat(transitionTrust)
	if err != nil {
		return nil, denied
	}
	if info.IsDir() && !fixedLayout {
		// Conventional independent trust directory for the legacy layout.
		return os.ReadFile(path)
	}
	target, err := os.Readlink(transitionTrust)
	if err != nil || target != "/config/transition-approval" {
		return nil, denied
	}
	for _, dir := range []string{"/", "/etc", "/etc/saintvision", "/config", target} {
		fd, err := syscall.Open(dir, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
		if err != nil {
			return nil, denied
		}
		var owner syscall.Stat_t
		var mount syscall.Statfs_t
		ok := syscall.Fstat(fd, &owner) == nil && owner.Uid == 0 && owner.Mode&0022 == 0 &&
			syscall.Fstatfs(fd, &mount) == nil && mount.Flags&1 != 0
		if dir == target && ok {
			if owner.Gid != 1000 || owner.Mode&07777 != 0750 {
				syscall.Close(fd)
				return nil, denied
			}
			key, err := syscall.Openat(fd, name, syscall.O_RDONLY|syscall.O_NONBLOCK|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
			syscall.Close(fd)
			if err != nil {
				return nil, denied
			}
			file := os.NewFile(uintptr(key), name)
			defer file.Close()
			if syscall.Fstat(key, &owner) != nil || owner.Uid != 0 || owner.Mode&syscall.S_IFMT != syscall.S_IFREG ||
				owner.Nlink != 1 || owner.Gid != 1000 || owner.Mode&07777 != 0440 || owner.Size <= 0 || owner.Size > 4096 ||
				syscall.Fstatfs(key, &mount) != nil || mount.Flags&1 == 0 {
				return nil, denied
			}
			data, err := io.ReadAll(io.LimitReader(file, 4097))
			if err != nil || int64(len(data)) != owner.Size {
				return nil, denied
			}
			return data, nil
		}
		syscall.Close(fd)
		if !ok {
			return nil, denied
		}
	}
	return nil, denied
}
