package runtime

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sync"
)

// One synchronous, read-only operation per import Run on this node. The
// process already holds the exclusive Journal lock across restarts.
var importLock sync.Mutex

type importResult struct {
	Request  string
	Envelope map[string]string
}

func (j *Journal) FinishModelRead(run, digest string, read func() (map[string]string, error)) (map[string]string, error) {
	importLock.Lock()
	defer importLock.Unlock()
	path := filepath.Join(j.root, fmt.Sprintf("%x.model-read", sha256.Sum256([]byte(run))))
	var saved importResult
	if err := readPrivate(path, &saved); err == nil {
		if saved.Request != digest || saved.Envelope == nil {
			return nil, errors.New("model import already sealed")
		}
		return saved.Envelope, j.syncDir()
	} else if !os.IsNotExist(err) {
		return nil, err
	}
	result, err := read()
	if err != nil {
		return nil, err
	}
	if err = j.createAtomic(path, importResult{digest, result}); err != nil {
		return nil, err
	}
	return result, nil
}
