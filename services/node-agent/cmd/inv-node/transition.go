package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// The platform provisions this read-only directory independently of the release.
const transitionTrust = "/etc/saintvision/node-transition-approval"
const transitionPurpose = "saintvision/node-trust-transition/v1"

type transitionNode struct {
	ID         string
	Before     string
	After      string
	Floor      int
	NextPolicy int
	Policy     string
}
type transitionIntent struct {
	Purpose, Operation, Tenant, Epoch, OldChain, NewChain, NewControl string
	Expires                                                           time.Time
	Nodes                                                             map[string]transitionNode
	Executables                                                       map[string]string
}

func hashBytes(b []byte) string {
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}
func fileDigest(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err = io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}
func approveNode(raw, sig, key, pin []byte, role, id, tenant, epoch, exe string, now time.Time) (transitionIntent, error) {
	var intent transitionIntent
	block, rest := pem.Decode(key)
	if block == nil || block.Type != "PUBLIC KEY" || len(bytes.TrimSpace(rest)) != 0 || hashBytes(block.Bytes) != strings.TrimSpace(string(pin)) {
		return intent, errors.New("installed operator pin mismatch")
	}
	parsed, err := x509.ParsePKIXPublicKey(block.Bytes)
	public, ok := parsed.(ed25519.PublicKey)
	if err != nil || !ok || !ed25519.Verify(public, append([]byte(transitionPurpose+"\x00"), raw...), sig) {
		return intent, errors.New("operator signature rejected")
	}
	if err = json.Unmarshal(raw, &intent); err != nil {
		return intent, err
	}
	row, ok := intent.Nodes[role]
	if !ok || row.ID != id || intent.Purpose != transitionPurpose || intent.Epoch != epoch || intent.Tenant != tenant ||
		!now.Before(intent.Expires) || intent.Executables[role] != exe || row.NextPolicy <= row.Floor {
		return intent, errors.New("node transition binding mismatch")
	}
	return intent, nil
}

// Verify old and staged public material before the operator recreates a container.
// The durable claim prevents a second installation intent from using the same nonce.
func verifyNodeTransition(root, role, id, tenant, epoch, journal, oldCA, oldLeaf, oldPolicy string) error {
	read := func(p string) ([]byte, error) { return os.ReadFile(p) }
	vals := make([][]byte, 10)
	paths := []string{filepath.Join(root, "approval.json"), filepath.Join(root, "approval.sig"),
		filepath.Join(transitionTrust, "operator.pub"), filepath.Join(transitionTrust, "operator.spki-sha256"),
		oldCA, oldLeaf, oldPolicy, filepath.Join(root, "ca.pem"), filepath.Join(root, "node-cert.pem"), filepath.Join(root, "peer-policy-final.json")}
	for i, p := range paths {
		var err error
		vals[i], err = read(p)
		if err != nil || len(vals[i]) > 65536 {
			return errors.New("unavailable transition input")
		}
	}
	exe, err := fileDigest("/proc/self/exe")
	if err != nil {
		return err
	}
	intent, err := approveNode(vals[0], vals[1], vals[2], vals[3], role, id, tenant, epoch, exe, time.Now())
	if err != nil {
		return err
	}
	row := intent.Nodes[role]
	if hashBytes(vals[4]) != intent.OldChain || hashBytes(vals[7]) != intent.NewChain || intent.OldChain == intent.NewChain {
		return errors.New("trust anchor preimage or postimage differs")
	}
	for i, want := range map[int]string{5: row.Before, 8: row.After} {
		block, _ := pem.Decode(vals[i])
		if block == nil || block.Type != "CERTIFICATE" || hashBytes(block.Bytes) != want {
			return errors.New("certificate pin differs")
		}
	}
	type policy struct {
		Version                         int
		NodeID, TenantID, RecoveryEpoch string
		ClientFingerprints              []string
	}
	for i, want := range map[int]int{6: row.Floor, 9: row.NextPolicy} {
		var p policy
		if json.Unmarshal(vals[i], &p) != nil || p.Version != want || p.NodeID != id || p.TenantID != tenant || p.RecoveryEpoch != epoch {
			return errors.New("policy identity or version differs")
		}
		if i == 9 && (hashBytes(vals[i]) != row.Policy || len(p.ClientFingerprints) != 1 || p.ClientFingerprints[0] != intent.NewControl) {
			return errors.New("unexpected client trust")
		}
	}
	if len(intent.Operation) != 36 || strings.ContainsAny(intent.Operation, "/\\.") {
		return errors.New("invalid operation")
	}
	if err = os.MkdirAll(journal, 0700); err != nil {
		return err
	}
	claim, err := os.OpenFile(filepath.Join(journal, "transition-"+intent.Operation), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	defer claim.Close()
	if _, err = fmt.Fprintln(claim, hashBytes(vals[0])); err != nil {
		return err
	}
	if err = claim.Sync(); err != nil {
		return err
	}
	dir, err := os.Open(journal)
	if err != nil {
		return err
	}
	defer dir.Close()
	return dir.Sync()
}
