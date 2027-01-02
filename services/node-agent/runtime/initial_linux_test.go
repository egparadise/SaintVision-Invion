package runtime

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
)

var initialStorage = StoragePolicyPin{"stc_" + strings.Repeat("0", 26), 1, 1, strings.Repeat("a", 64), strings.Repeat("b", 64), strings.Repeat("c", 64)}

func initialOpen(root string, c Config) (*Journal, error) {
	j, err := OpenJournal(root, c)
	if err != nil {
		return nil, err
	}
	if err = j.PinPeerPolicy(1, initialStorage.RootSHA256); err == nil {
		err = j.PinStoragePolicy(initialStorage)
	}
	if err != nil {
		j.Close()
		return nil, err
	}
	return j, nil
}

// Compile only the child with barriers, leaving the production binary free
// of environment switches. The parent kills it without running defers.
func crashBinary(t *testing.T) string {
	t.Helper()
	out := t.TempDir()
	path, err := filepath.Abs("journal.go")
	if err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	s := string(raw)
	replace := func(from, to string) {
		if strings.Count(s, from) != 1 {
			t.Fatal("journal barrier no longer unique", from)
		}
		s = strings.Replace(s, from, to, 1)
	}
	replace("_, writeErr := file.Write(bytes)", `crashBarrier(path, "before")
 if filepath.Base(path)==os.Getenv("INITIAL_TARGET") && os.Getenv("INITIAL_STAGE")=="during" {
  if _,err=file.Write(bytes[:len(bytes)/2]); err!=nil{return err}
  crashBarrier(path,"during")
 }
 _, writeErr := file.Write(bytes)`)
	if strings.Contains(s, "publishInitial(file, path)") {
		replace("return directory.Sync()", `if os.Getenv("INITIAL_FAIL_SYNC")=="1"{return errors.New("injected sync failure")}
 return directory.Sync()`)
		replace("err = publishInitial(file, path)", `crashBarrier(path, "ready")
 err = publishInitial(file, path)
 if err==nil {
    crashBarrier(path, "published")
    if filepath.Base(path)==os.Getenv("INITIAL_TARGET") && os.Getenv("INITIAL_STAGE")=="sync-error" {
      os.Setenv("INITIAL_FAIL_SYNC","1")
    }
 }`)
	}
	s += `
func crashBarrier(path, stage string) {
 if filepath.Base(path)==os.Getenv("INITIAL_TARGET") && stage==os.Getenv("INITIAL_STAGE") {
  fmt.Println("paused")
  os.Stdin.Read(make([]byte,1))
  os.Exit(2)
 }
}
`
	src := filepath.Join(out, "instrumented.go")
	overlay := filepath.Join(out, "overlay.json")
	spec, _ := json.Marshal(map[string]any{"Replace": map[string]string{path: src}})
	if err = os.WriteFile(src, []byte(s), 0600); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(overlay, spec, 0600); err != nil {
		t.Fatal(err)
	}
	bin := filepath.Join(out, "child")
	cmd := exec.Command("go", "test", "-c", "-overlay", overlay, "-o", bin, ".")
	if log, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build: %v %s", err, log)
	}
	return bin
}

type crashEngine struct {
	fakeEngine
	dir string
}

func (e *crashEngine) Create(ctx context.Context, r Record, p contracts.SandboxLaunchSpec) (string, error) {
	if err := os.WriteFile(filepath.Join(e.dir, "created"), nil, 0600); err != nil {
		return "", err
	}
	return e.fakeEngine.Create(ctx, r, p)
}
func (e *crashEngine) Remove(ctx context.Context, id string, r Record) error {
	if err := os.WriteFile(filepath.Join(e.dir, "removed"), nil, 0600); err != nil {
		return err
	}
	return e.fakeEngine.Remove(ctx, id, r)
}

type crashInput struct {
	Config Config
	Data   []byte
}

func TestJournalInitialCrashes(t *testing.T) {
	if base := os.Getenv("INITIAL_CHILD"); base != "" {
		var in crashInput
		if err := readPrivate(filepath.Join(base, "input"), &in); err != nil {
			t.Fatal(err)
		}
		j, err := initialOpen(filepath.Join(base, "journal"), in.Config)
		if err != nil {
			t.Fatal(err)
		}
		defer j.Close()
		engine := &crashEngine{dir: base}
		r := New(in.Config, j, engine)
		v, err := r.Execute(context.Background(), in.Data)
		if os.Getenv("INITIAL_STAGE") == "sync-error" {
			if err == nil || v.Receipt != nil || os.Getenv("INITIAL_FAIL_SYNC") != "1" {
				t.Fatal("sync failure not propagated")
			}
			target := os.Getenv("INITIAL_TARGET")
			for _, op := range []func(context.Context, []byte) (Result, error){r.Execute, r.Observe} {
				if got, err := op(context.Background(), in.Data); err == nil || got.Receipt != nil {
					t.Fatal("unsynced record used")
				}
			}
			if !strings.HasSuffix(target, ".receipt") && engine.removes != 0 {
				t.Fatal("removed before sync")
			}
			os.Unsetenv("INITIAL_FAIL_SYNC")
			got, err := r.Observe(context.Background(), in.Data)
			if strings.HasSuffix(target, ".intent") {
				if err == nil || got.Receipt != nil || engine.creates != 0 {
					t.Fatal("ambiguous command changed")
				}
			} else if err != nil || got.Receipt == nil || engine.starts != 1 || engine.removes != 1 {
				t.Fatal("sync retry failed", err)
			}
			fmt.Println("refused")
			return
		}
		t.Fatal("barrier missed", err)
	}
	bin := crashBinary(t)
	t.Run("intent/sync-error", func(t *testing.T) { crashRecord(t, bin, "intent", "sync-error") })
	t.Run("stopped/sync-error", func(t *testing.T) { crashRecord(t, bin, "stopped", "sync-error") })
	t.Run("receipt/sync-error", func(t *testing.T) { crashRecord(t, bin, "receipt", "sync-error") })
	for _, kind := range []string{"identity", "peer", "storage", "fence", "intent", "stopped", "receipt"} {
		for _, stage := range []string{"before", "during", "ready", "published"} {
			t.Run(kind+"/"+stage, func(t *testing.T) { crashRecord(t, bin, kind, stage) })
		}
	}
}

func crashRecord(t *testing.T, bin, kind, stage string) {
	c, p, k := fixture(t)
	p.Allocations[0].Lease.FencingToken = c.Epoch + ":2"
	data := signed(t, p, k)
	id := string(p.Claim.CommandId)
	// Interrupt the second lease. The first lease must retain its committed
	// high-water mark even if the second one has never been published.
	name := map[string]string{
		"identity": "identity.json", "peer": ".peer-policy",
		"storage": ".storage-" + initialStorage.ContributionID,
		"fence":   string(p.Allocations[1].Lease.LeaseId) + ".fence",
	}[kind]
	if name == "" {
		name = id + "." + kind
	}
	base := t.TempDir()
	root := filepath.Join(base, "journal")
	raw, err := json.Marshal(crashInput{c, data})
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(base, "input"), raw, 0600); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	child := exec.CommandContext(ctx, bin, "-test.run=^TestJournalInitialCrashes$")
	child.Env = append(os.Environ(), "INITIAL_CHILD="+base, "INITIAL_TARGET="+name, "INITIAL_STAGE="+stage)
	stdin, err := child.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	defer stdin.Close()
	stdout, err := child.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err = child.Start(); err != nil {
		t.Fatal(err)
	}
	line, err := bufio.NewReader(stdout).ReadString('\n')
	published := stage == "published" || stage == "sync-error"
	if stage == "sync-error" {
		if err != nil || line != "refused\n" || child.Wait() != nil {
			t.Fatal("sync failure not reported")
		}
	} else {
		if err != nil || line != "paused\n" {
			child.Process.Kill()
			child.Wait()
			t.Fatalf("missed %s %s: %q %v", kind, stage, line, err)
		}
		path := filepath.Join(root, name)

		for i := 0; i < 10; i++ {
			b, readErr := os.ReadFile(path)
			if published && (readErr != nil || !json.Valid(b)) || !published && !os.IsNotExist(readErr) {
				t.Errorf("invalid publication %s %s size=%d", kind, stage, len(b))
				break
			}
			time.Sleep(time.Millisecond)
		}
		if err = child.Process.Kill(); err != nil {
			t.Fatal(err)
		}
		if child.Wait() == nil || child.ProcessState.Sys().(syscall.WaitStatus).Signal() != syscall.SIGKILL {
			t.Fatal("child not killed")
		}
	}
	if stage == "sync-error" {
		return
	}
	for marker, want := range map[string]bool{"created": kind == "stopped" || kind == "receipt", "removed": kind == "receipt"} {
		if _, err := os.Stat(filepath.Join(base, marker)); (err == nil) != want || err != nil && !os.IsNotExist(err) {
			t.Fatal("wrong engine boundary", marker)
		}
	}
	entries, err := os.ReadDir(root)
	if err != nil {
		t.Fatal(err)
	}
	allowed := map[string]bool{".lock": true, "identity.json": true, ".peer-policy": true, ".storage-" + initialStorage.ContributionID: true, id + ".intent": true, id + ".stopped": true, id + ".receipt": true}
	for _, a := range p.Allocations {
		allowed[string(a.Lease.LeaseId)+".fence"] = true
	}
	for _, entry := range entries {
		info, err := entry.Info()
		if err != nil || !allowed[entry.Name()] || info.Mode() != 0600 || info.Sys().(*syscall.Stat_t).Nlink != 1 || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Geteuid()) {
			t.Fatal("unexpected journal entry or metadata")
		}
	}
	j, err := initialOpen(root, c)
	if err != nil {
		t.Fatal("restart rejected", kind, stage, err)
	}
	defer j.Close()
	engine := &fakeEngine{}
	r := New(c, j, engine)
	if err = r.EnableLong(context.Background(), ""); err != nil {
		t.Fatal("restart rejected", kind, stage, err)
	}
	if kind == "identity" || kind == "peer" || kind == "storage" {
		return
	}
	if kind == "fence" {
		if published {
			var floor struct {
				Token   uint64
				Command string
			}
			if err := readPrivate(filepath.Join(root, name), &floor); err != nil || floor.Token != 1 || floor.Command != id {
				t.Fatal("second fence lost", err)
			}
		}
		for _, n := range []string{"1", "2"} {
			other := p
			other.Claim.CommandId = contracts.CommandId(uuid())
			other.Allocations = append([]contracts.NodeAllocation(nil), p.Allocations...)
			other.Allocations[0].Lease.FencingToken = c.Epoch + ":" + n
			v, err := Verify(signed(t, other, k), c)
			if err != nil {
				t.Fatal(err)
			}
			if _, err = j.Begin(v, "other"); err == nil || !strings.Contains(err.Error(), "NODE-0014") {
				t.Fatal("fence lost", err)
			}
		}
	}
	rec, receipt, err := j.Get(id)
	accepted := kind == "intent" && published || kind == "stopped" || kind == "receipt"
	if err != nil || (rec != nil) != accepted || (receipt != nil) != (kind == "receipt" && published) {
		t.Fatal("wrong durable state", err)
	}
	if kind == "stopped" {
		candidate, err := j.Prepared(*rec)
		if err != nil || (candidate != nil) != published {
			t.Fatal("wrong candidate", err)
		}
		if !published {
			if v, err := r.Observe(context.Background(), data); err == nil || v.Receipt != nil {
				t.Fatal("absence proved stop")
			}
		}
		// The stopped container still exists until Remove succeeds.
		engine.state = State{ID: strings.Repeat("a", 64), Status: "exited", StartedAt: time.Now().UTC().Format(time.RFC3339Nano)}
		engine.removeFail = true
		if v, err := r.Observe(context.Background(), data); err == nil || v.Receipt != nil || engine.removes != 1 {
			t.Fatal("unconfirmed removal acknowledged")
		}
		engine.removeFail = false
	}
	observed, err := r.Observe(context.Background(), data)
	settled := kind == "stopped" || kind == "receipt"
	if (err == nil) != settled || (observed.Receipt != nil) != settled || engine.creates != 0 || engine.starts != 0 {
		t.Fatal("wrong observation", err)
	}
	if kind == "stopped" && engine.removes != 2 {
		t.Fatal("did not verify removal")
	}
	var wg sync.WaitGroup
	for range 2 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			v, err := r.Execute(context.Background(), data)
			if accepted && !settled {
				if err == nil || v.Receipt != nil {
					t.Error("ambiguous acceptance replayed")
				}
			} else if err != nil || v.Receipt == nil || settled && v.Receipt.ReceiptId != observed.Receipt.ReceiptId {
				t.Error("bad replay", err)
			}
		}()
	}
	wg.Wait()
	if accepted && (engine.creates != 0 || engine.starts != 0) || !accepted && (engine.creates != 1 || engine.starts != 1) {
		t.Fatal("execution count", engine.creates, engine.starts)
	}
}

func TestJournalInitialPublication(t *testing.T) {
	c, p, _ := fixture(t)
	root := filepath.Join(t.TempDir(), "journal")
	j, err := initialOpen(root, c)
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	for _, name := range []string{"identity.json", ".peer-policy", ".storage-" + initialStorage.ContributionID} {
		info, err := os.Lstat(filepath.Join(root, name))
		if err != nil || info.Mode() != 0600 || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Geteuid()) || info.Sys().(*syscall.Stat_t).Nlink != 1 {
			t.Fatal("private file required", name, err)
		}
	}
	path := filepath.Join(root, string(p.Claim.CommandId)+".intent")
	start := make(chan struct{})
	done := make(chan int, 8)
	for i := range 8 {
		go func() {
			<-start
			err := j.create(path, i)
			if err == nil {
				done <- i
			} else if os.IsExist(err) {
				done <- -1
			} else {
				done <- -2
			}
		}()
	}
	close(start)
	winner := -1
	for range 8 {
		i := <-done
		if i == -2 || i >= 0 && winner >= 0 {
			t.Error("not exclusive", i)
		}
		if i >= 0 {
			winner = i
		}
	}
	var got int
	if winner < 0 || readPrivate(path, &got) != nil || got != winner {
		t.Fatal("winner overwritten")
	}
	// Continuous readers sample the real, uninstrumented writer.
	for i := range 32 {
		target := filepath.Join(root, fmt.Sprintf("sample-%d", i))
		result := make(chan error, 1)
		go func() { result <- j.create(target, strings.Repeat("x", 65536)); close(result) }()
		for {
			b, err := os.ReadFile(target)
			if err == nil {
				if len(b) != 65538 || !json.Valid(b) {
					t.Fatal("partial JSON visible")
				}
				if err = <-result; err != nil {
					t.Fatal(err)
				}
				break
			}
			if !os.IsNotExist(err) {
				t.Fatal(err)
			}
			select {
			case err = <-result:
				if err != nil {
					t.Fatal(err)
				}
				if _, err = os.Stat(target); err != nil {
					t.Fatal(err)
				}
			default:
			}
			time.Sleep(time.Millisecond)
		}
	}
}

func TestJournalInitialCorruption(t *testing.T) {
	for _, content := range []string{"", "{"} {
		c, p, k := fixture(t)
		data := signed(t, p, k)
		permit, err := Verify(data, c)
		if err != nil {
			t.Fatal(err)
		}
		id := string(p.Claim.CommandId)
		for _, name := range []string{"identity.json", ".peer-policy", ".storage-" + initialStorage.ContributionID, string(p.Allocations[0].Lease.LeaseId) + ".fence", id + ".intent", id + ".receipt", id + ".stopped"} {
			j := journalFor(t, c)
			path := filepath.Join(j.root, name)
			if strings.HasSuffix(name, ".receipt") || strings.HasSuffix(name, ".stopped") {
				if _, err = j.Begin(permit, "synthetic"); err != nil {
					t.Fatal(err)
				}
			}
			if err = os.WriteFile(path, []byte(content), 0600); err != nil {
				t.Fatal(err)
			}
			if err = j.create(path, 1); !os.IsExist(err) {
				t.Fatal("collision", err)
			}
			j.Close()
			j, err = initialOpen(j.root, c)
			if strings.HasSuffix(name, ".json") || strings.HasPrefix(name, ".") {
				if err == nil {
					j.Close()
					t.Fatal("corrupt setup accepted", name)
				}
			} else {
				if err != nil {
					t.Fatal(err)
				}
				r := New(c, j, &fakeEngine{})
				err = r.EnableLong(context.Background(), "")
				if strings.HasSuffix(name, ".receipt") || strings.HasSuffix(name, ".intent") {
					if err == nil {
						t.Fatal("corrupt journal accepted", name)
					}
				} else {
					if err != nil {
						t.Fatal(err)
					}
					if strings.HasSuffix(name, ".fence") {
						if _, err = j.Begin(permit, "synthetic"); err == nil {
							t.Fatal("corrupt fence accepted")
						}
					} else {
						if v, err := r.Observe(context.Background(), data); err == nil || v.Receipt != nil {
							t.Fatal("corrupt stop accepted")
						}
					}
				}
				j.Close()
			}
			if b, err := os.ReadFile(path); err != nil || string(b) != content {
				t.Fatal("damaged entry changed", name)
			}
		}
	}
}
