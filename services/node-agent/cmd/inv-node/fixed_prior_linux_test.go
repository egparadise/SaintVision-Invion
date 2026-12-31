package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"math/big"
	"strings"
	"testing"

	"github.com/egparadise/SaintVision-Invion/services/node-agent/transport"
)

func TestPriorObservation(t *testing.T) {
	pub, key, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	der, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		t.Fatal(err)
	}
	private := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: der})
	leaf := func(i int64) []byte {
		tmpl := &x509.Certificate{SerialNumber: big.NewInt(i)}
		raw, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, pub, key)
		if err != nil {
			t.Fatal(err)
		}
		return pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: raw})
	}
	old, next := leaf(1), leaf(2)
	body := map[string]any{"nonce": strings.Repeat("1", 64), "observedAt": int64(1), "servingInstanceSHA256": "instance", "certificateDER_SHA256": "old", "peerPolicySHA256": "policy", "journalIdentitySHA256": "journal", "servingPID": 1}
	raw, err := transport.CanonicalPeerFloorBody(body)
	if err != nil {
		t.Fatal(err)
	}
	sig := ed25519.Sign(key, append([]byte(transport.PeerFloorInstanceDomain), raw...))
	p := priorFloor{old, hashBytes(next), hashBytes([]byte("overlap")), body["nonce"].(string), 1, []byte("current"), hex.EncodeToString(sig)}
	wire, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	for _, bad := range [][]byte{append(bytes.Clone(wire), ' '), bytes.Repeat([]byte("x"), 193<<10), bytes.Replace(wire, []byte("{"), []byte(`{"Nonce":"duplicate",`), 1)} {
		if _, err := readPriorFloor(bytes.NewReader(bad)); err == nil {
			t.Fatal("invalid evidence accepted")
		}
	}
	proof, err := readPriorFloor(bytes.NewReader(wire))
	if err != nil {
		t.Fatal(err)
	}
	cert, policy, err := proof.selectPublic(next, private, []byte("overlap"))
	if err != nil || !bytes.Equal(cert, old) || string(policy) != "current" {
		t.Fatal("unexpected prior material")
	}
	for _, disk := range [][3][]byte{{old, private, []byte("overlap")}, {next, nil, []byte("overlap")}, {next, private, []byte("changed")}} {
		if _, _, err := proof.selectPublic(disk[0], disk[1], disk[2]); err == nil {
			t.Fatal("changed disk accepted")
		}
	}
	if proof.matches(body, private) {
		t.Fatal("reused challenge")
	}
	body["nonce"], body["observedAt"] = strings.Repeat("2", 64), int64(2)
	if !proof.matches(body, private) {
		t.Fatal("same process rejected")
	}
	for k, v := range body {
		if k == "nonce" || k == "observedAt" {
			continue
		}
		body[k] = "changed"
		if proof.matches(body, private) {
			t.Fatal(k)
		}
		body[k] = v
	}
	proof.Signature = strings.Repeat("0", 128)
	if proof.matches(body, private) {
		t.Fatal("invalid signature")
	}
}
