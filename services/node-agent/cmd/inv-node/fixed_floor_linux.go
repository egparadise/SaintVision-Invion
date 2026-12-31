package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"os"
	"reflect"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	node "github.com/egparadise/SaintVision-Invion/services/node-agent/runtime"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/transport"
)

// Descriptor walks use fixed components only. Retain every opened object through
// signing; a second walk checks that names still identify the same objects.
type fixedView struct {
	handles []*os.File
	stamps  []syscall.Stat_t
}

func (v *fixedView) close() {
	for _, f := range v.handles {
		f.Close()
	}
}
func (v *fixedView) open(parent *os.File, name string, dir bool) (*os.File, syscall.Stat_t, error) {
	var st syscall.Stat_t
	flags := syscall.O_NOFOLLOW | syscall.O_RDONLY | syscall.O_CLOEXEC | syscall.O_NONBLOCK
	if dir {
		flags |= syscall.O_DIRECTORY
	}
	fd, err := syscall.Openat(int(parent.Fd()), name, flags, 0)
	if err != nil {
		return nil, st, badFixed
	}
	f := os.NewFile(uintptr(fd), name)
	v.handles = append(v.handles, f)
	if syscall.Fstat(fd, &st) != nil {
		return nil, st, badFixed
	}
	v.stamps = append(v.stamps, fixedStamp(st, dir))
	return f, st, nil
}
func fixedStamp(st syscall.Stat_t, dir bool) syscall.Stat_t {
	// Directory listing changes need not invalidate an unrelated journal observation.
	out := syscall.Stat_t{Dev: st.Dev, Ino: st.Ino, Uid: st.Uid, Gid: st.Gid, Mode: st.Mode}
	if !dir {
		out.Nlink = st.Nlink
		out.Size = st.Size
		out.Mtim = st.Mtim
		out.Ctim = st.Ctim
	}
	return out
}
func (v *fixedView) directory(parent *os.File, name string, uid uint32, privateMode uint32) (*os.File, error) {
	f, st, err := v.open(parent, name, true)
	if err != nil || st.Uid != uid || st.Mode&0022 != 0 || st.Mode&07000 != 0 {
		return nil, badFixed
	}
	if privateMode != 0 && (st.Mode&07777 != privateMode || st.Gid != 1000) {
		return nil, badFixed
	}
	return f, nil
}

type fixedFileRule struct {
	uid       uint32
	modes     []uint32
	group1000 bool
	limit     int64
}

func (v *fixedView) read(parent *os.File, name string, rule fixedFileRule) ([]byte, error) {
	f, st, err := v.open(parent, name, false)
	if err != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Nlink != 1 || st.Uid != rule.uid || rule.group1000 && st.Gid != 1000 || st.Size < 1 || st.Size > rule.limit {
		return nil, badFixed
	}
	allowed := false
	for _, m := range rule.modes {
		if st.Mode&07777 == m {
			allowed = true
		}
	}
	if !allowed {
		return nil, badFixed
	}
	data, err := io.ReadAll(io.LimitReader(f, rule.limit+1))
	var after syscall.Stat_t
	if err != nil || int64(len(data)) != st.Size || syscall.Fstat(int(f.Fd()), &after) != nil || fixedStamp(st, false) != fixedStamp(after, false) {
		return nil, badFixed
	}
	return data, nil
}

type fixedObservation struct {
	floor                  node.PeerPolicyFloorObservation
	process, exe, instance string
	cert, key              []byte
}

func checkFixedArgs(raw []byte, c node.Config, cpu map[string]string) error {
	if len(raw) == 0 || len(raw) > 65536 || raw[len(raw)-1] != 0 || !utf8.Valid(raw) {
		return badFixed
	}
	args := strings.Split(string(raw[:len(raw)-1]), "\x00")
	if len(args) < 2 || args[0] != "/inv-node" {
		return badFixed
	}
	expected := map[string]string{"--tenant": c.TenantID, "--node": c.NodeID, "--epoch": c.Epoch, "--state": "/state/journal", "--peer-policy": "/state/peer-policy.json", "--tls-cert": "/config/node-cert.pem", "--tls-key": "/config/node-key.pem", "--client-ca": "/config/client-ca.pem", "--public-key": "/config/launch-signer.pub"}
	for k, v := range cpu {
		expected["--"+k] = v
	}
	seen := map[string]bool{}
	for i := 1; i < len(args); i++ {
		k := args[i]
		if seen[k] {
			return badFixed
		}
		seen[k] = true
		if k == "--serve" {
			continue
		}
		i++
		if i == len(args) {
			return badFixed
		}
		switch k {
		case "--storage-policy":
			if expected[k] != fixedPolicyPath || args[i] != fixedPolicyPath || (i != len(args)-1 && args[i+1] != "--limits") {
				return badFixed
			}
		case "--socket":
			if args[i] != "/var/run/docker.sock" {
				return badFixed
			}
		case "--limits":
			if i != len(args)-1 || args[i] != "/config/limits.json" {
				return badFixed
			}
		case "--listen":
			if args[i] == "" || strings.HasPrefix(args[i], "-") {
				return badFixed
			}
		default:
			v, ok := expected[k]
			if !ok || args[i] != v {
				return badFixed
			}
		}
	}
	if !seen["--serve"] {
		return badFixed
	}
	for k := range expected {
		if !seen[k] {
			return badFixed
		}
	}
	return nil
}

func (v *fixedView) process(proc, config *os.File, c node.Config, cpu map[string]string) (string, string, error) {
	// proc is a retained kernel directory for a particular task, not a PID to resolve again.
	base := fmt.Sprintf("/proc/self/fd/%d", proc.Fd())
	status, err := os.ReadFile(base + "/status")
	if err != nil {
		return "", "", badFixed
	}
	uidOK := false
	for _, line := range strings.Split(string(status), "\n") {
		if strings.HasPrefix(line, "Uid:") {
			uidOK = strings.Join(strings.Fields(line), " ") == "Uid: 1000 1000 1000 1000"
		}
	}
	raw, err := os.ReadFile(base + "/cmdline")
	if !uidOK || err != nil || checkFixedArgs(raw, c, cpu) != nil {
		return "", "", badFixed
	}
	if bytes.HasSuffix(raw, []byte("\x00--limits\x00/config/limits.json\x00")) {
		// The signed argv identifies the path, not the contents loaded at boot.
		// Retain the descriptor across signing and reject a writable mount.
		if _, err := v.read(config, "limits.json", fixedFileRule{0, []uint32{0444, 0644}, false, 65536}); err != nil {
			return "", "", badFixed
		}
		var fs syscall.Statfs_t
		const stReadonly = 1 // Linux ST_RDONLY
		if syscall.Fstatfs(int(v.handles[len(v.handles)-1].Fd()), &fs) != nil || fs.Flags&stReadonly == 0 {
			return "", "", badFixed
		}
	}
	// /proc/<task>/exe is the kernel's executable reference, never an input link.
	exe, err := os.Open(base + "/exe")
	if err != nil {
		return "", "", badFixed
	}
	v.handles = append(v.handles, exe)
	var st syscall.Stat_t
	fi, err := exe.Stat()
	self, se := os.Stat("/proc/self/exe")
	installed, ie := os.Lstat("/inv-node")
	if syscall.Fstat(int(exe.Fd()), &st) != nil || err != nil || se != nil || ie != nil || !fi.Mode().IsRegular() || !os.SameFile(fi, self) || !os.SameFile(fi, installed) || st.Uid != 0 || st.Nlink != 1 || st.Mode&0111 == 0 || st.Mode&07022 != 0 || st.Size <= 0 || st.Size > 128<<20 {
		return "", "", badFixed
	}
	v.stamps = append(v.stamps, fixedStamp(st, false))
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(exe, (128<<20)+1))
	if err != nil || n != st.Size {
		return "", "", badFixed
	}
	return hashBytes(raw), hex.EncodeToString(h.Sum(nil)), nil
}

func (v *fixedView) signedLayout(root, config *os.File, c node.Config, generation int64) (map[string]string, *contribution, error) {
	layout, err := v.directory(config, "transition-layout", 0, 0750)
	if err != nil {
		return nil, nil, err
	}
	rule := fixedFileRule{0, []uint32{0440}, true, 16384}
	raw, err := v.read(layout, "layout.json", rule)
	if err != nil {
		return nil, nil, err
	}
	sig, err := v.read(layout, "layout.sig", rule)
	if err != nil {
		return nil, nil, err
	}
	pub, err := readTransitionInput(transitionTrust+"/operator.pub", true)
	if err != nil {
		return nil, nil, err
	}
	pin, err := readTransitionInput(transitionTrust+"/operator.spki-sha256", true)
	if err != nil {
		return nil, nil, err
	}
	// Keep the independently installed target descriptors in this snapshot too.
	trust, err := v.directory(config, "transition-approval", 0, 0750)
	if err != nil {
		return nil, nil, err
	}
	trustRule := fixedFileRule{0, []uint32{0440}, true, 4096}
	pinnedPub, err := v.read(trust, "operator.pub", trustRule)
	if err != nil || !bytes.Equal(pub, pinnedPub) {
		return nil, nil, badFixed
	}
	pinnedHash, err := v.read(trust, "operator.spki-sha256", trustRule)
	if err != nil || !bytes.Equal(pin, pinnedHash) {
		return nil, nil, badFixed
	}
	// Serving has no generation argument. The observer independently pins it.
	cpu, binding, err := verifyFixedLayout(raw, sig, pub, pin, c, generation, time.Now())
	if err != nil || binding != nil && v.checkContribution(root, binding) != nil {
		return nil, nil, badFixed
	}
	return cpu, binding, nil
}

func (v *fixedView) observe(root, proc *os.File, c node.Config, generation int64, prior *priorFloor) (o fixedObservation, err error) {
	config, err := v.directory(root, "config", 0, 0)
	if err != nil {
		return o, err
	}
	cpu, _, err := v.signedLayout(root, config, c, generation)
	if err != nil {
		return o, err
	}
	public := fixedFileRule{0, []uint32{0400, 0440, 0444, 0600, 0640, 0644}, false, 65536}
	o.cert, err = v.read(config, "node-cert.pem", public)
	if err != nil {
		return o, err
	}
	o.key, err = v.read(config, "node-key.pem", fixedFileRule{1000, []uint32{0400, 0600}, false, 65536})
	if err != nil {
		return o, err
	}
	state, err := v.directory(root, "state", 1000, 0)
	if err != nil {
		return o, err
	}
	journal, err := v.directory(state, "journal", 1000, 0700)
	if err != nil {
		return o, err
	}
	policy, err := v.read(state, "peer-policy.json", public)
	if err != nil {
		return o, err
	}
	entry := fixedFileRule{1000, []uint32{0600}, false, 65536}
	floor, err := v.read(journal, ".peer-policy", entry)
	if err != nil {
		return o, err
	}
	identity, err := v.read(journal, "identity.json", entry)
	if err != nil {
		return o, err
	}
	o.cert, policy, err = prior.selectPublic(o.cert, o.key, policy)
	if err != nil {
		return o, err
	}
	o.floor, err = node.DecodePeerFloor(identity, floor, policy, c, 1000)
	if err != nil {
		return o, err
	}
	o.instance, err = node.ProcessInstanceSHA256(fmt.Sprintf("/proc/self/fd/%d", proc.Fd()))
	if err != nil {
		return o, err
	}
	o.process, o.exe, err = v.process(proc, config, c, cpu)
	return o, err
}

func observeFixedFloor(c node.Config, state, policy, cert, key, nonce string, pid int, generation int64, usePrior bool) (map[string]any, error) {
	if generation < 1 || pid < 1 || state != "/state/journal" || policy != "/state/peer-policy.json" || cert != "/config/node-cert.pem" || key != "/config/node-key.pem" {
		return nil, badFixed
	}
	root, err := os.Open("/")
	if err != nil {
		return nil, badFixed
	}
	defer root.Close()
	proc, err := os.Open("/proc/" + strconv.Itoa(pid))
	if err != nil {
		return nil, badFixed
	}
	defer proc.Close()
	var prior *priorFloor
	if usePrior {
		prior, err = readPriorFloor(os.Stdin)
		if err != nil {
			return nil, err
		}
	}
	var before, after fixedView
	defer before.close()
	defer after.close()
	o, err := before.observe(root, proc, c, generation, prior)
	if err != nil {
		return nil, err
	}
	receipt, err := transport.SignObservedPeerFloor(c, nonce, pid, o.cert, o.key, o.floor, o.process, o.exe, o.instance)
	if err != nil {
		return nil, err
	}
	if !prior.matches(receipt, o.key) {
		return nil, badFixed
	}
	last, err := after.observe(root, proc, c, generation, prior)
	if err != nil || !reflect.DeepEqual(before.stamps, after.stamps) || !reflect.DeepEqual(o, last) {
		return nil, badFixed
	}
	return receipt, nil
}
