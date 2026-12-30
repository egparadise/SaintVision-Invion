package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"testing"
	"time"
)

func TestDetachedTransitionBinding(t *testing.T) {
	public, private, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := x509.MarshalPKIXPublicKey(public)
	if err != nil {
		t.Fatal(err)
	}
	key := pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: encoded})
	now := time.Now().UTC()
	intent := transitionIntent{Purpose: transitionPurpose, Tenant: "fixture", Epoch: "epoch", Expires: now.Add(time.Minute),
		Nodes:       map[string]transitionNode{"node2": {ID: "node", Floor: 1, NextPolicy: 2}},
		Executables: map[string]string{"node2": "image"}}
	raw, err := json.Marshal(intent)
	if err != nil {
		t.Fatal(err)
	}
	sig := ed25519.Sign(private, append([]byte(transitionPurpose+"\x00"), raw...))
	for _, tc := range []struct {
		name, id, exe string
		now           time.Time
		valid         bool
	}{
		{"valid", "node", "image", now, true}, {"other device", "other", "image", now, false},
		{"different image", "node", "replacement", now, false}, {"expired", "node", "image", now.Add(time.Minute), false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, err := approveNode(raw, sig, key, []byte(hashBytes(encoded)), "node2", tc.id, "fixture", "epoch", tc.exe, tc.now)
			if (err == nil) != tc.valid {
				t.Fatalf("unexpected verification outcome: %v", err)
			}
		})
	}
}
