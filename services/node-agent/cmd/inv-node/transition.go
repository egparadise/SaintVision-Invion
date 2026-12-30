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
	ID          string
	Before      string
	After       string
	Floor       int
	NextPolicy  int
	NextVersion int
	Policy      string
}
type successionBinding struct {
	Operation, Approval string
	Checkpoint          struct {
		Devices map[string]struct {
			ID        string
			Installed map[string]string
		}
	}
}

type deviceLayout struct{ Directory, Ca, Leaf, Policy, PolicyDirectory string }

func (layout deviceLayout) matches(ca, leaf, policy string) bool {
	if !filepath.IsAbs(layout.Directory) || filepath.Clean(layout.Directory) != layout.Directory {
		return false
	}
	for _, name := range []string{layout.Ca, layout.Leaf, layout.Policy} {
		if name == "" || name == "." || name == ".." || filepath.Base(name) != name {
			return false
		}
	}
	policyDirectory := layout.Directory
	if layout.PolicyDirectory != "" {
		if layout.PolicyDirectory != "/state" || layout.Directory != "/config" ||
			layout.Ca != "client-ca.pem" || layout.Leaf != "node-cert.pem" || layout.Policy != "peer-policy.json" {
			return false
		}
		policyDirectory = layout.PolicyDirectory
	}
	return ca == filepath.Join(layout.Directory, layout.Ca) && leaf == filepath.Join(layout.Directory, layout.Leaf) &&
		policy == filepath.Join(policyDirectory, layout.Policy)
}

type transitionIntent struct {
	DeviceFiles                                                       map[string]deviceLayout
	Succession                                                        *successionBinding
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

// Bind an independently approved handover to this machine's installed public files.
func checkSuccession(intent transitionIntent, role, journal string, ca, leaf, policy []byte) error {
	if len(intent.Operation) != 36 || strings.ContainsAny(intent.Operation, "/\\.") {
		return errors.New("invalid operation")
	}
	if _, err := os.Lstat(filepath.Join(journal, "closed-"+intent.Operation)); !os.IsNotExist(err) {
		return errors.New("operation closed")
	}
	prev := intent.Succession
	if prev == nil {
		return nil
	}
	if len(prev.Operation) != 36 || strings.ContainsAny(prev.Operation, "/\\.") || prev.Operation == intent.Operation {
		return errors.New("invalid predecessor")
	}
	view, ok := prev.Checkpoint.Devices[role]
	if !ok || view.ID != intent.Nodes[role].ID || view.Installed["ca"] != hashBytes(ca) ||
		view.Installed["leaf"] != hashBytes(leaf) || view.Installed["policy"] != hashBytes(policy) {
		return errors.New("signed installed checkpoint differs")
	}
	if err := os.MkdirAll(journal, 0700); err != nil {
		return err
	}
	// Publish a complete, immutable tombstone, including across a process loss.
	marker, err := os.CreateTemp(journal, ".supersede-")
	if err != nil {
		return err
	}
	defer os.Remove(marker.Name())
	_, err = marker.WriteString(intent.Operation)
	if err == nil {
		err = marker.Sync()
	}
	closeErr := marker.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	target := filepath.Join(journal, "closed-"+prev.Operation)
	if err = os.Link(marker.Name(), target); err != nil {
		if !os.IsExist(err) {
			return err
		}
		data, readErr := os.ReadFile(target)
		if readErr != nil || string(data) != intent.Operation {
			return errors.New("predecessor already replaced")
		}
	}
	directory, err := os.Open(journal)
	if err != nil {
		return err
	}
	defer directory.Close()
	return directory.Sync()
}

// Verify old and staged public material before the operator recreates a container.
// The durable claim prevents a second installation intent from using the same nonce.
func verifyNodeTransition(root, role, id, tenant, epoch, journal, oldCA, oldLeaf, oldPolicy string) error {
	read := func(p string) ([]byte, error) {
		return readTransitionInput(p, oldCA == "/config/client-ca.pem" && oldPolicy == "/state/peer-policy.json")
	}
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
	if !intent.DeviceFiles[role].matches(oldCA, oldLeaf, oldPolicy) {
		return errors.New("installed file paths differ")
	}
	if err := checkSuccession(intent, role, journal, vals[4], vals[5], vals[6]); err != nil {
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
	tmp, err := os.CreateTemp(journal, ".claim-")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	wanted := hashBytes(vals[0]) + "\n"
	_, err = tmp.WriteString(wanted)
	if err == nil {
		err = tmp.Sync()
	}
	closeErr := tmp.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	target := filepath.Join(journal, "transition-"+intent.Operation)
	if err = os.Link(tmp.Name(), target); err != nil {
		if !os.IsExist(err) {
			return err
		}
		actual, readErr := os.ReadFile(target)
		if readErr != nil || string(actual) != wanted {
			return errors.New("conflicting node claim")
		}
	}
	dir, err := os.Open(journal)
	if err != nil {
		return err
	}
	defer dir.Close()
	return dir.Sync()
}

// Emit a product stage receipt after recreation, from the approved executable and
// its installed files. The control adapter independently challenges the live peer.
func reportNodeTransition(root, role, id, tenant, epoch, journal, ca, leaf, policy, keyPath string) error {
	paths := []string{filepath.Join(root, "approval.json"), filepath.Join(root, "approval.sig"),
		filepath.Join(transitionTrust, "operator.pub"), filepath.Join(transitionTrust, "operator.spki-sha256"),
		ca, leaf, policy, filepath.Join(root, "rotation.json")}
	values := make([][]byte, len(paths))
	for i, path := range paths {
		data, err := readTransitionInput(path, ca == "/config/client-ca.pem" && policy == "/state/peer-policy.json")
		if err != nil || len(data) > 65536 {
			return errors.New("unavailable transition receipt input")
		}
		values[i] = data
	}
	exe, err := fileDigest("/proc/self/exe")
	if err != nil {
		return err
	}
	intent, err := approveNode(values[0], values[1], values[2], values[3], role, id, tenant, epoch, exe, time.Now())
	if err != nil {
		return err
	}
	if len(intent.Operation) != 36 || strings.ContainsAny(intent.Operation, "/\\.") {
		return errors.New("invalid operation")
	}
	if !intent.DeviceFiles[role].matches(ca, leaf, policy) {
		return errors.New("installed file paths differ")
	}
	claim, err := os.ReadFile(filepath.Join(journal, "transition-"+intent.Operation))
	if _, closedErr := os.Lstat(filepath.Join(journal, "closed-"+intent.Operation)); !os.IsNotExist(closedErr) {
		return errors.New("operation closed")
	}
	if os.IsNotExist(err) && intent.Succession != nil {
		if err = checkSuccession(intent, role, journal, values[4], values[5], values[6]); err != nil {
			return err
		}
		// This node was already installed before takeover. Bind the new receipt to its current files.
	} else if err != nil || string(claim) != hashBytes(values[0])+"\n" {
		return errors.New("unclaimed transition")
	}
	row := intent.Nodes[role]
	certBlock, _ := pem.Decode(values[5])
	if hashBytes(values[4]) != intent.NewChain || hashBytes(values[6]) != row.Policy || certBlock == nil || hashBytes(certBlock.Bytes) != row.After {
		return errors.New("running configuration differs")
	}
	var proposal struct {
		SchemaVersion, RotationID, NodeID, TenantID, RecoveryEpoch, NextNodeCertificateSHA256 string
		TargetChannelVersion                                                                  int
	}
	if err = json.Unmarshal(values[7], &proposal); err != nil {
		return err
	}
	if proposal.NodeID != id || proposal.TenantID != tenant || proposal.RecoveryEpoch != epoch ||
		proposal.NextNodeCertificateSHA256 != row.After || proposal.TargetChannelVersion != row.NextVersion {
		return errors.New("proposal differs from installed identity")
	}
	keyBytes, err := os.ReadFile(keyPath)
	if err != nil {
		return err
	}
	keyBlock, _ := pem.Decode(keyBytes)
	if keyBlock == nil {
		return errors.New("invalid TLS key")
	}
	parsed, err := x509.ParsePKCS8PrivateKey(keyBlock.Bytes)
	key, ok := parsed.(ed25519.PrivateKey)
	if err != nil || !ok {
		return errors.New("invalid node signing key")
	}
	cert, err := x509.ParseCertificate(certBlock.Bytes)
	if err != nil || !key.Public().(ed25519.PublicKey).Equal(cert.PublicKey) {
		return errors.New("installed key differs")
	}
	body := map[string]any{"schemaVersion": proposal.SchemaVersion, "rotationId": proposal.RotationID,
		"proposalDigest": hashBytes(values[7]), "targetChannelVersion": row.NextVersion,
		"nodeId": id, "installedNodeCertificateSHA256": row.After, "restartObserved": true,
		"installedAt": time.Now().UTC().Format(time.RFC3339Nano)}
	canonical, err := json.Marshal(body)
	if err != nil {
		return err
	}
	body["nodeSignature"] = hex.EncodeToString(ed25519.Sign(key, append(canonical, '\n')))
	receipt, err := json.Marshal(body)
	if err != nil {
		return err
	}
	binding := map[string]string{"purpose": transitionPurpose + "/installation", "operation": intent.Operation,
		"approval": hashBytes(values[0]), "executable": exe, "receipt": hashBytes(append(receipt, '\n'))}
	proof, err := json.Marshal(binding)
	if err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(map[string]any{"receipt": body, "binding": binding,
		"signature": hex.EncodeToString(ed25519.Sign(key, append(proof, '\n')))})
}
