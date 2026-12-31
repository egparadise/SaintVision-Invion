package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"math/big"
	"net/url"
	"os"
	"strings"
	"syscall"
	"testing"
	"time"

	node "github.com/egparadise/SaintVision-Invion/services/node-agent/runtime"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/transport"
)

const testContribution = "stc_00000000000000000000000000"
const testEndpoint = "https://192.0.2.1:8443"

func storageDescriptor(dev, ino uint64) map[string]any {
	return map[string]any{"contributionId": testContribution, "rootVersion": 1, "source": "/srv/saintvision-contributions/" + testContribution, "device": dev, "inode": ino, "endpoint": testEndpoint}
}

func signedStorageFixture(t *testing.T, b any, expires string) (raw, sig, key, pin []byte) {
	t.Helper()
	pub, k, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	der, err := x509.MarshalPKIXPublicKey(pub)
	if err != nil {
		t.Fatal(err)
	}
	field, err := json.Marshal(b)
	if err != nil {
		t.Fatal(err)
	}
	raw = []byte(strings.TrimSuffix(strings.Replace(pythonLayout, "2099-01-01T00:00:00Z", expires, 1), "}") + ",\"storage\":" + string(field) + "}")
	sig = ed25519.Sign(k, append([]byte(layoutPurpose+"\x00"), raw...))
	return raw, sig, pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der}), []byte(hashBytes(der))
}

func TestFixedStorageSignedArguments(t *testing.T) {
	serve, _ := fixtureArgs(true)
	argv := append([]string{"/inv-node"}, serve...)
	raw, sig, key, pin := signedStorageFixture(t, storageDescriptor(1, 2), "2099-01-01T00:00:00Z")
	cpu, err := parseFixedLayout(raw, sig, key, pin, fixtureConfig, 3, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	legacySig, legacyKey, legacyPin := vectorInputs(t)
	legacy, err := parseFixedLayout([]byte(pythonLayout), legacySig, legacyKey, legacyPin, fixtureConfig, 3, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	for name, suffix := range map[string][]string{
		"legacy": nil, "enabled": {"--storage-policy", fixedPolicyPath},
		"limits":    {"--storage-policy", fixedPolicyPath, "--limits", "/config/limits.json"},
		"alias":     {"--storage-policy", fixedPolicyPath + "/"},
		"duplicate": {"--storage-policy", fixedPolicyPath, "--storage-policy", fixedPolicyPath},
		"order":     {"--storage-policy", fixedPolicyPath, "--socket", "/var/run/docker.sock"},
	} {
		data := []byte(strings.Join(append(argv, suffix...), "\x00") + "\x00")
		if (checkFixedArgs(data, fixtureConfig, cpu) == nil) != (name == "enabled" || name == "limits") || (checkFixedArgs(data, fixtureConfig, legacy) == nil) != (name == "legacy") {
			t.Fatal(name)
		}
	}
	for k, v := range map[string]any{"device": 0, "inode": 1 << 53, "rootVersion": -1, "source": "/other", "contributionId": "bad", "endpoint": "http://example.org", "extra": true} {
		b := storageDescriptor(1, 2)
		b[k] = v
		raw, sig, key, pin := signedStorageFixture(t, b, "2099-01-01T00:00:00Z")
		if _, err := parseFixedLayout(raw, sig, key, pin, fixtureConfig, 3, time.Now()); err == nil {
			t.Fatal(k)
		}
	}
	if _, err := configureStorage(fixtureConfig, t.TempDir()+"/missing", nil, nil, func(node.StoragePolicyPin) error { return nil }, &bytes.Buffer{}); err == nil {
		t.Fatal("ordinary policy failure suppressed")
	}
}

func TestFixedStorageSignedReboot(t *testing.T) {
	for _, expires := range []string{"2001-01-01T00:00:00Z", "invalid"} {
		raw, sig, key, pin := signedStorageFixture(t, storageDescriptor(1, 2), expires)
		if _, _, err := verifyFixedLayout(raw, sig, key, pin, fixtureConfig, 0, time.Now()); (err == nil) != (expires != "invalid") {
			t.Fatal("reboot expiry handling")
		}
		if _, err := parseFixedLayout(raw, sig, key, pin, fixtureConfig, 3, time.Now()); err == nil {
			t.Fatal("expired observation accepted")
		}
		sig[0] ^= 1
		if _, _, err := verifyFixedLayout(raw, sig, key, pin, fixtureConfig, 0, time.Now()); err == nil {
			t.Fatal("unsigned reboot accepted")
		}
	}
}

func fixtureLeaf(t *testing.T) *tls.Certificate {
	t.Helper()
	pub, k, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	c := fixtureConfig
	u, err := url.Parse(transport.Identity(c.TenantID, c.NodeID, c.Epoch))
	if err != nil {
		t.Fatal(err)
	}
	leaf := &x509.Certificate{SerialNumber: big.NewInt(1), NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour), ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}, URIs: []*url.URL{u}}
	der, err := x509.CreateCertificate(rand.Reader, leaf, leaf, pub, k)
	if err != nil {
		t.Fatal(err)
	}
	return &tls.Certificate{Certificate: [][]byte{der}, PrivateKey: k}
}

// The testdata harness creates a disposable chroot in a private mount namespace.
// No privileged setup or writes to host configuration in normal go test runs.
func TestFixedStoragePrivateMount(t *testing.T) {
	if os.Getenv("INV_FIXED_STORAGE_FIXTURE") != "1" {
		t.Skip("requires isolated testdata/fixed_storage_mount.sh")
	}
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	dir := "/tmp/config/"
	write := func(path string, raw []byte, uid int, mode os.FileMode) {
		t.Helper()
		must(os.WriteFile(dir+path, raw, mode))
		must(os.Chown(dir+path, uid, 1000))
		must(os.Chmod(dir+path, mode))
	}
	for _, name := range []string{"transition-layout", "transition-approval", "storage-by-cert"} {
		must(os.Mkdir(dir+name, 0750))
		must(os.Chown(dir+name, 0, 1000))
		must(os.Chmod(dir+name, 0750))
	}
	var st syscall.Stat_t
	must(syscall.Stat("/contribution", &st))
	raw, sig, key, pin := signedStorageFixture(t, storageDescriptor(st.Dev, st.Ino), "2001-01-01T00:00:00Z")
	write("transition-layout/layout.json", raw, 0, 0440)
	write("transition-layout/layout.sig", sig, 0, 0440)
	write("transition-approval/operator.pub", key, 0, 0440)
	write("transition-approval/operator.spki-sha256", pin, 0, 0440)
	serve, _ := fixtureArgs(true)
	argv := append(append([]string{"/inv-node"}, serve...), "--storage-policy", fixedPolicyPath)
	c := fixtureConfig
	boot := func(ok bool) func() ([]byte, error) {
		t.Helper()
		read, err := fixedStorageReader(c, argv)
		if (err == nil) != ok {
			t.Fatalf("unexpected signed mount result %v", err)
		}
		return read
	}
	boot(true)
	write("transition-layout/layout.sig", []byte("bad"), 0, 0440)
	boot(false)
	write("transition-layout/layout.sig", sig, 0, 0440)
	remount := func(flags uintptr) {
		t.Helper()
		must(syscall.Mount("", "/contribution", "", syscall.MS_BIND|syscall.MS_REMOUNT|flags, ""))
	}
	remount(0)
	boot(false)
	remount(syscall.MS_RDONLY)
	old, next := fixtureLeaf(t), fixtureLeaf(t)
	name := func(pair *tls.Certificate) string {
		return "storage-by-cert/" + hashBytes(pair.Certificate[0]) + ".json"
	}
	policy := func(pair *tls.Certificate, v int) []byte {
		data, err := json.Marshal(map[string]any{"root": "/contribution", "contribution_id": testContribution, "root_version": 1, "channel": map[string]any{"tenant_id": c.TenantID, "node_id": c.NodeID, "recovery_epoch": c.Epoch, "endpoint": testEndpoint, "version": v, "certificate_sha256": hashBytes(pair.Certificate[0])}})
		must(err)
		return data
	}
	must(os.WriteFile("/tmp/data/item", []byte("data"), 0600))
	install := func(pair *tls.Certificate, want int64) {
		t.Helper()
		write("node-cert.pem", pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: pair.Certificate[0]}), 0, 0444)
		read := boot(true)
		j, err := node.OpenJournal("/tmp/journal", c)
		must(err)
		defer j.Close()
		cfg := &tls.Config{GetCertificate: func(*tls.ClientHelloInfo) (*tls.Certificate, error) { return pair, nil }}
		var log bytes.Buffer
		sampler, err := configureStorage(c, fixedPolicyPath, read, cfg, j.PinStoragePolicy, &log)
		must(err)
		if want == 0 {
			if sampler != nil || !strings.Contains(log.String(), "sampling disabled") || strings.Contains(log.String(), hashBytes(pair.Certificate[0])) {
				t.Fatal("invalid policy not safely disabled")
			}
			return
		}
		if sampler == nil || sampler.Installation().ChannelVersion != want || log.Len() != 0 {
			t.Fatal("valid policy not installed", log.String())
		}
		var fields map[string]any
		must(json.Unmarshal(policy(pair, int(want)), &fields))
		delete(fields, "root")
		now := time.Now().Unix()
		fields["issued_at"] = now
		fields["expires_at"] = now + 30
		fields["nonce"] = strings.Repeat("a", 64)
		fields["project_id"] = "prj_" + strings.Repeat("0", 26)
		fields["run_id"] = "run_" + strings.Repeat("0", 26)
		fields["catalogued"] = 1
		digest := hashBytes([]byte("data"))
		fields["items"] = []any{map[string]any{"location_id": "dtl_" + strings.Repeat("0", 26), "version": 1, "relative_path": "item", "byte_size": 4, "checksum_sha256": digest}}
		challenge, err := json.Marshal(fields)
		must(err)
		request, err := json.Marshal(map[string]string{"challenge": base64.StdEncoding.EncodeToString(challenge)})
		must(err)
		result, err := sampler.Sample(context.Background(), request)
		must(err)
		payload, err := base64.StdEncoding.DecodeString(result["payload"])
		must(err)
		if !bytes.Contains(payload, []byte(digest)) {
			t.Fatal("sample digest missing")
		}
		remount(0)
		if _, err := sampler.Sample(context.Background(), request); err == nil {
			t.Fatal("writable live mount accepted")
		}
		remount(syscall.MS_RDONLY)
		must(sampler.Close())
	}
	install(old, 0)
	write(name(old), []byte("{"), 1000, 0400)
	install(old, 0)
	write(name(old), policy(next, 2), 1000, 0400)
	install(old, 0)
	write(name(next), policy(next, 2), 1000, 0400)
	must(os.Remove(dir + name(old)))
	must(os.Symlink("/config/"+name(next), dir+name(old)))
	install(old, 0)
	must(os.Remove(dir + name(old)))
	for _, field := range []string{testEndpoint, testContribution, "/contribution"} {
		write(name(old), bytes.ReplaceAll(policy(old, 1), []byte(field), []byte(field+"x")), 1000, 0400)
		install(old, 0)
	}
	write(name(old), policy(old, 1), 1000, 0600)
	install(old, 0)
	write(name(old), policy(old, 1), 1000, 0400)
	install(old, 1)
	install(old, 1) // cancellation before publication
	install(next, 2)
	install(old, 0) // cannot lower the durable floor
	install(next, 2)
	must(syscall.Unmount("/contribution", 0))
	must(os.Mkdir("/tmp/replacement", 0755))
	must(syscall.Mount("/tmp/replacement", "/contribution", "", syscall.MS_BIND, ""))
	remount(syscall.MS_RDONLY)
	boot(false)
}
