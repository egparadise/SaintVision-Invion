package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	node "github.com/egparadise/SaintVision-Invion/services/node-agent/runtime"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

var fixtureConfig = node.Config{TenantID: "00000000-0000-4000-8000-000000000001", NodeID: "nod_" + strings.Repeat("0", 26), Epoch: "00000000-0000-4000-8000-000000000002"}

func vectorInputs(t *testing.T) ([]byte, []byte, []byte) {
	t.Helper()
	der, err := hex.DecodeString(pythonPub)
	if err != nil {
		t.Fatal(err)
	}
	sig, err := hex.DecodeString(pythonSig)
	if err != nil {
		t.Fatal(err)
	}
	return sig, pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der}), []byte(hashBytes(der))
}
func TestFixedFloorPythonLayoutAndScope(t *testing.T) {
	sig, key, pin := vectorInputs(t)
	for _, fault := range []string{"valid", "missing-signature", "modified", "wrong-pin", "node", "epoch", "tenant", "generation", "expired"} {
		t.Run(fault, func(t *testing.T) {
			c := fixtureConfig
			raw := []byte(pythonLayout)
			s := sig
			p := pin
			g := int64(3)
			now := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
			switch fault {
			case "missing-signature":
				s = nil
			case "modified":
				raw = append(raw, ' ')
			case "wrong-pin":
				p = []byte(strings.Repeat("0", 64))
			case "node":
				c.NodeID = "nod_" + strings.Repeat("1", 26)
			case "epoch":
				c.Epoch = c.TenantID
			case "tenant":
				c.TenantID = c.Epoch
			case "generation":
				g++
			case "expired":
				now = time.Date(2099, 1, 1, 0, 0, 0, 0, time.UTC)
			}
			cpu, err := parseFixedLayout(raw, s, key, p, c, g, now)
			if (err == nil) != (fault == "valid") {
				t.Fatal("unexpected layout disposition", err)
			}
			if err == nil && cpu["executable"] != "/probe" {
				t.Fatal("wrong Python CPU descriptor")
			}
		})
	}
}
func TestFixedFloorStrictSignedFields(t *testing.T) {
	pub, k, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	der, err := x509.MarshalPKIXPublicKey(pub)
	if err != nil {
		t.Fatal(err)
	}
	key := pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der})
	for _, raw := range []string{strings.Replace(pythonLayout, "{\"configSource\"", "{\"operatorKey\":\"self\",\"configSource\"", 1), strings.Replace(pythonLayout, "\"profile\":", "\"profile\":\"extra\",\"profile\":", 1), strings.Replace(pythonLayout, "/synthetic/config/state", "/state/other", 1)} {
		b := []byte(raw)
		s := ed25519.Sign(k, append([]byte(layoutPurpose+"\x00"), b...))
		if _, err := parseFixedLayout(b, s, key, []byte(hashBytes(der)), fixtureConfig, 3, time.Now()); err == nil {
			t.Fatal("malformed signed fields accepted")
		}
	}
}
func TestFixedFloorAnchoredEntries(t *testing.T) {
	path := t.TempDir()
	root, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	name := filepath.Join(path, "file")
	if err = os.WriteFile(name, []byte("sample"), 0600); err != nil {
		t.Fatal(err)
	}
	rule := fixedFileRule{uint32(os.Getuid()), []uint32{0600}, false, 64}
	var a, b fixedView
	defer a.close()
	defer b.close()
	if _, err = a.read(root, "file", rule); err != nil {
		t.Fatal(err)
	}
	if err = os.Rename(name, name+".old"); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(name, []byte("sample"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = b.read(root, "file", rule); err != nil || a.stamps[0] == b.stamps[0] {
		t.Fatal("same-byte inode replacement undetected")
	}
	if err = os.Symlink(name, name+".link"); err != nil {
		t.Fatal(err)
	}
	if _, err = b.read(root, "file.link", rule); err == nil {
		t.Fatal("symlink accepted")
	}
	if err = os.Chmod(name, 0644); err != nil {
		t.Fatal(err)
	}
	if _, err = b.read(root, "file", rule); err == nil {
		t.Fatal("public mode accepted")
	}
	rule.modes = []uint32{0644}
	rule.uid++
	if _, err = b.read(root, "file", rule); err == nil {
		t.Fatal("wrong owner accepted")
	}
}
func fixtureArgs(fixed bool) ([]string, []string) {
	ca, cert, key, signer := "/state/ca.pem", "/state/node-cert.pem", "/state/node-key.pem", "/state/signer.pub"
	if fixed {
		ca, cert, key, signer = "/config/client-ca.pem", "/config/node-cert.pem", "/config/node-key.pem", "/config/launch-signer.pub"
	}
	c := fixtureConfig
	common := []string{"--tenant", c.TenantID, "--node", c.NodeID, "--epoch", c.Epoch, "--state", "/state/journal", "--peer-policy", "/state/peer-policy.json", "--tls-cert", cert, "--tls-key", key}
	serve := append([]string{"--serve"}, common...)
	serve = append(serve, "--public-key", signer, "--client-ca", ca, "--profile", "lan-test-v1", "--image", "sha256:"+strings.Repeat("3", 64), "--executable", "/probe", "--listen", "0.0.0.0:8443")
	observe := append([]string{"--observe-peer-policy-floor"}, common...)
	observe = append(observe, "--peer-floor-nonce", strings.Repeat("4", 64))
	return serve, observe
}
func TestFixedFloorExactServingArguments(t *testing.T) {
	var l struct {
		CPU map[string]string `json:"cpuArgs"`
	}
	if err := json.Unmarshal([]byte(pythonLayout), &l); err != nil {
		t.Fatal(err)
	}
	serve, _ := fixtureArgs(true)
	args := append([]string{"/inv-node"}, serve...)
	for name, suffix := range map[string][]string{
		"limits":     {"--limits", "/config/limits.json"},
		"wrong":      {"--limits", "/state/limits.json"},
		"alias-path": {"--limits", "/config/./limits.json"},
		"repeat":     {"--limits", "/config/limits.json", "--limits", "/config/limits.json"},
		"equals":     {"--limits=/config/limits.json"},
		"short":      {"-limits", "/config/limits.json"},
		"reordered":  {"--limits", "/config/limits.json", "--socket", "/var/run/docker.sock"},
		"missing":    {"--limits"},
	} {
		raw := []byte(strings.Join(append(args, suffix...), "\x00") + "\x00")
		if (checkFixedArgs(raw, fixtureConfig, l.CPU) == nil) != (name == "limits") {
			t.Fatal(name)
		}
	}
	for _, fault := range []string{"valid", "cpu", "cert", "other-journal", "alias", "missing-value", "unexpected-mode", "foreign-binary"} {
		t.Run(fault, func(t *testing.T) {
			a := append([]string(nil), args...)
			switch fault {
			case "cpu":
				a[len(a)-3] = "/other"
			case "cert", "other-journal":
				for i, k := range a {
					if k == "--tls-cert" && fault == "cert" || k == "--state" && fault == "other-journal" {
						a[i+1] = "/other"
					}
				}
			case "alias":
				a = append(a, "-profile=lan-test-v1")
			case "missing-value":
				a = a[:len(a)-1]
			case "unexpected-mode":
				a = append(a, "--recover")
			case "foreign-binary":
				a[0] = "/other"
			}
			raw := []byte(strings.Join(a, "\x00") + "\x00")
			if (checkFixedArgs(raw, fixtureConfig, l.CPU) == nil) != (fault == "valid") {
				t.Fatal("unexpected argument disposition")
			}
		})
	}
}
