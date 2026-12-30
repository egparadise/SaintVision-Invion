package main

import (
	"archive/tar"
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"math/big"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/egparadise/SaintVision-Invion/services/node-agent/transport"
)

// Exercise the shipped CLI twice against a real serving inv-node at PID 1.
// docker import builds an ephemeral scratch filesystem without pulling a base image.
func TestFixedFloorServingCLI(t *testing.T) {
	if os.Getenv("GITHUB_ACTIONS") != "true" && os.Getenv("INV_RUN_FIXED_FLOOR_DOCKER") != "1" {
		t.Skip("set INV_RUN_FIXED_FLOOR_DOCKER=1 for the disposable Docker CLI test")
	}
	tmp := t.TempDir()
	bin := filepath.Join(tmp, "inv-node")
	build := exec.Command("go", "build", "-o", bin, ".")
	build.Env = append(os.Environ(), "CGO_ENABLED=0")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build: %v %s", err, out)
	}
	binary, err := os.ReadFile(bin)
	if err != nil {
		t.Fatal(err)
	}
	pub, private, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	uri, err := url.Parse(transport.Identity(fixtureConfig.TenantID, fixtureConfig.NodeID, fixtureConfig.Epoch))
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	leaf := &x509.Certificate{SerialNumber: big.NewInt(1), URIs: []*url.URL{uri}, NotBefore: now.Add(-time.Hour), NotAfter: now.Add(time.Hour), ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	der, err := x509.CreateCertificate(rand.Reader, leaf, leaf, pub, private)
	if err != nil {
		t.Fatal(err)
	}
	cert := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
	pk, err := x509.MarshalPKCS8PrivateKey(private)
	if err != nil {
		t.Fatal(err)
	}
	key := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: pk})
	sig, operator, pin := vectorInputs(t)
	policy, err := json.Marshal(map[string]any{"version": 1, "tenantId": fixtureConfig.TenantID, "nodeId": fixtureConfig.NodeID, "recoveryEpoch": fixtureConfig.Epoch, "expiresAt": now.Add(time.Hour).UTC().Format(time.RFC3339), "clientFingerprints": []string{strings.Repeat("1", 64)}})
	if err != nil {
		t.Fatal(err)
	}
	docker := func(t *testing.T, args ...string) string {
		t.Helper()
		out, err := exec.Command("docker", args...).CombinedOutput()
		if err != nil {
			t.Fatalf("docker %s: %v %s", args[0], err, out)
		}
		return strings.TrimSpace(string(out))
	}
	for _, fixed := range []bool{false, true} {
		t.Run(map[bool]string{true: "fixed", false: "standard"}[fixed], func(t *testing.T) {
			uid := 0
			if fixed {
				uid = 1000
			}
			file := filepath.Join(tmp, fmt.Sprintf("root-%d.tar", uid))
			f, err := os.Create(file)
			if err != nil {
				t.Fatal(err)
			}
			archive := tar.NewWriter(f)
			add := func(name string, kind byte, mode int64, owner, group int, data []byte, link string) {
				t.Helper()
				h := &tar.Header{Name: name, Mode: mode, Uid: owner, Gid: group, Typeflag: kind, Size: int64(len(data)), Linkname: link}
				if err := archive.WriteHeader(h); err != nil {
					t.Fatal(err)
				}
				if len(data) > 0 {
					if _, err := archive.Write(data); err != nil {
						t.Fatal(err)
					}
				}
			}
			dir := func(s string, mode int64, u, g int) { add(s, tar.TypeDir, mode, u, g, nil, "") }
			entry := func(s string, mode int64, u, g int, data []byte) { add(s, tar.TypeReg, mode, u, g, data, "") }
			for _, s := range []string{"etc", "etc/saintvision", "config"} {
				dir(s, 0755, 0, 0)
			}
			dir("state", 0755, uid, uid)
			dir("state/journal", 0700, uid, uid)
			entry("inv-node", 0755, 0, 0, binary)
			if fixed {
				for _, s := range []string{"config/transition-approval", "config/transition-layout"} {
					dir(s, 0750, 0, 1000)
				}
				add("etc/saintvision/node-transition-approval", tar.TypeSymlink, 0777, 0, 0, nil, "/config/transition-approval")
				entry("config/transition-approval/operator.pub", 0440, 0, 1000, operator)
				entry("config/transition-approval/operator.spki-sha256", 0440, 0, 1000, pin)
				entry("config/transition-layout/layout.json", 0440, 0, 1000, []byte(pythonLayout))
				entry("config/transition-layout/layout.sig", 0440, 0, 1000, sig)
				entry("config/node-key.pem", 0600, uid, uid, key)
				entry("config/node-cert.pem", 0644, 0, 0, cert)
				entry("config/client-ca.pem", 0644, 0, 0, cert)
				entry("config/launch-signer.pub", 0644, 0, 0, pub)
				entry("state/peer-policy.json", 0644, 0, 0, policy)
			} else {
				entry("state/node-key.pem", 0600, 0, 0, key)
				entry("state/node-cert.pem", 0600, 0, 0, cert)
				entry("state/ca.pem", 0600, 0, 0, cert)
				entry("state/signer.pub", 0600, 0, 0, pub)
				entry("state/peer-policy.json", 0600, 0, 0, policy)
			}
			if err := archive.Close(); err != nil {
				t.Fatal(err)
			}
			if err := f.Close(); err != nil {
				t.Fatal(err)
			}
			image := docker(t, "import", file)
			t.Cleanup(func() { docker(t, "image", "rm", image) })
			serve, observe := fixtureArgs(fixed)
			run := []string{"run", "-d", "--read-only", "--cap-drop", "ALL", "--network", "none", "--user", fmt.Sprintf("%d:%d", uid, uid), "--tmpfs", fmt.Sprintf("/state/journal:rw,noexec,nosuid,nodev,mode=0700,uid=%d,gid=%d", uid, uid), image, "/inv-node"}
			id := docker(t, append(run, serve...)...)
			t.Cleanup(func() { docker(t, "rm", "-f", id) })
			for end := time.Now().Add(15 * time.Second); ; {
				logs := docker(t, "logs", id)
				if strings.Contains(logs, "\"listening\"") {
					break
				}
				if time.Now().After(end) {
					t.Fatalf("server readiness: %s", logs)
				}
				time.Sleep(150 * time.Millisecond)
			}
			invoke := func(args []string, valid bool) {
				t.Helper()
				cmd := exec.Command("docker", append([]string{"exec", id, "/inv-node"}, args...)...)
				var stdout, stderr bytes.Buffer
				cmd.Stdout = &stdout
				cmd.Stderr = &stderr
				err := cmd.Run()
				if !valid {
					if err == nil || cmd.ProcessState.ExitCode() != 1 || stdout.Len() != 0 {
						t.Fatal("refusal did not fail closed", err)
					}
					return
				}
				if err != nil {
					t.Fatalf("observer: %v %s", err, stderr.String())
				}
				dec := json.NewDecoder(&stdout)
				dec.UseNumber()
				var body map[string]any
				if dec.Decode(&body) != nil {
					t.Fatal("invalid receipt")
				}
				encoded, _ := body["nodeSignature"].(string)
				signature, err := hex.DecodeString(encoded)
				delete(body, "nodeSignature")
				raw, canonicalErr := transport.CanonicalPeerFloorBody(body)
				if err != nil || canonicalErr != nil || !ed25519.Verify(pub, append([]byte(transport.PeerFloorInstanceDomain), raw...), signature) || body["nonce"] != strings.Repeat("4", 64) || body["journalUID"] != json.Number(fmt.Sprint(uid)) || body["servingExecutableSHA256"] != hashBytes(binary) || body["peerPolicySHA256"] != hashBytes(policy) {
					t.Fatal("unexpected v2 signed receipt")
				}
			}
			selected := append(append([]string{}, observe...), "--fixed-layout-generation", "3")
			invoke(observe, !fixed)
			invoke(selected, fixed)
			if fixed {
				selected[len(selected)-1] = "4"
				invoke(selected, false)
			}
		})
	}
}
