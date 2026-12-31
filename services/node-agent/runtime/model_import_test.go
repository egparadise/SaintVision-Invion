//go:build linux

package runtime

import (
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
)

func TestImportReadSealsOnceAcrossRestart(t *testing.T) {
	root := filepath.Join(t.TempDir(), "journal")
	j, err := OpenJournal(root, Config{})
	if err != nil {
		t.Fatal(err)
	}
	var n atomic.Int32
	read := func() (map[string]string, error) {
		n.Add(1)
		return map[string]string{"payload": "same", "signature": "sealed"}, nil
	}
	var wg sync.WaitGroup
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			reply, err := j.FinishModelRead("run", "request", read)
			if err != nil || reply["signature"] != "sealed" {
				t.Error("concurrent duplicate failed")
			}
		}()
	}
	wg.Wait()
	if err = j.Close(); err != nil {
		t.Fatal(err)
	}
	j, err = OpenJournal(root, Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	if _, err = j.FinishModelRead("run", "changed", read); err == nil {
		t.Fatal("changed request accepted")
	}
	if reply, err := j.FinishModelRead("run", "request", read); err != nil || reply["payload"] != "same" || n.Load() != 1 {
		t.Fatal("restarted read was repeated")
	}
}
