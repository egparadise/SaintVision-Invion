package main

import (
	"crypto/sha256"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
)

func TestAtomicCheckpoint(t *testing.T) {
	dir := t.TempDir()
	const id = "wsp_01J00000000000000000000000"
	const raw = `{"directories":[],"files":[{"dataBase64":"MQ==","executable":false,"path":"progress","sha256":"6b86b273ff34fce19d6b804eff5a3f5747ada4eaa22f1d49c01e52ddb7875b4b","sizeBytes":1}],"format":"workspace-snapshot:1","workspaceId":"wsp_01J00000000000000000000000"}`
	var p publications
	want := func(n int64, status int) {
		t.Helper()
		data, _, got := p.read(dir, n, id)
		if got != status || (status == 200 && string(data) != raw) {
			t.Fatalf("status %d want %d", got, status)
		}
	}
	put := func(path, data string) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, path), []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
	}
	want(0, 409)
	want(17, 409)
	want(2, 409)
	put("1.json", raw)
	want(1, 404)
	put("tmp", fmt.Sprintf("%x", sha256.Sum256([]byte(raw))))
	if err := os.Rename(filepath.Join(dir, "tmp"), filepath.Join(dir, "1.ready")); err != nil {
		t.Fatal(err)
	}
	want(1, 200)
	want(1, 200)
	changed := strings.Replace(raw, "progress", "progress2", 1)
	put("1.json", changed)
	put("1.ready", fmt.Sprintf("%x", sha256.Sum256([]byte(changed))))
	want(1, 409)
	put("1.ready", fmt.Sprintf("%x", sha256.Sum256([]byte(raw))))
	put("1.json", raw+" ")
	want(1, 409)
	put("1.json", raw)
	must := func(err error) {
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.Link(filepath.Join(dir, "1.json"), filepath.Join(dir, "link")))
	want(1, 409)
	must(os.Remove(filepath.Join(dir, "1.json")))
	must(os.Symlink("link", filepath.Join(dir, "1.json")))
	want(1, 409)
	must(syscall.Mkfifo(filepath.Join(dir, "2.ready"), 0600))
	want(2, 409)
	must(os.Remove(filepath.Join(dir, "2.ready")))
	link := filepath.Join(t.TempDir(), "points")
	must(os.Symlink(dir, link))
	if _, _, status := p.read(link, 2, id); status != 409 {
		t.Fatal("directory link")
	}
	put("2.json", strings.Repeat("x", 65537))
	put("2.ready", fmt.Sprintf("%x", sha256.Sum256([]byte(raw))))
	want(2, 409)
	for n := int64(2); n <= 16; n++ {
		put(fmt.Sprintf("%d.json", n), raw)
		put(fmt.Sprintf("%d.ready", n), fmt.Sprintf("%x", sha256.Sum256([]byte(raw))))
		want(n, 200)
	}
	want(17, 409)
	want(16, 200)
	must(os.Remove(filepath.Join(dir, "16.ready")))
	want(16, 409)
}
