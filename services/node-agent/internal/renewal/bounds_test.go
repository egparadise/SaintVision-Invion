package renewal

import (
	"crypto/ed25519"
	"crypto/rand"
	"encoding/json"
	"os"
	"testing"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
)

func TestStartBoundsAtBothEntryPoints(t *testing.T) {
	var fixture struct {
		StartCases []struct{ Envelope struct{ Payload []byte } }
	}
	raw, err := os.ReadFile("../../../../contracts/fixtures/long-running-v2.json")
	if err != nil {
		t.Fatal(err)
	}
	if err = json.Unmarshal(raw, &fixture); err != nil {
		t.Fatal(err)
	}
	public, private, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	const issued = "2030-01-02T03:04:05Z"
	const later = "2030-01-02T03:04:06Z"
	for _, tc := range []struct {
		name            string
		seconds, window int64
		until           string
		valid           bool
	}{
		{"lower bounds", 1, 20, later, true}, {"upper bounds", 93600, 50, later, true},
		{"zero duration", 0, 20, later, false}, {"over ceiling", 93601, 50, later, false},
		{"duration overflow", 10000000000, 50, later, false}, {"largest schema integer", 9007199254740991, 50, later, false},
		{"short window", 1, 19, later, false}, {"long window", 1, 51, later, false},
		{"empty interval", 1, 20, issued, false}, {"reversed interval", 1, 20, "2030-01-02T03:04:04Z", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var body map[string]any
			if err := json.Unmarshal(fixture.StartCases[0].Envelope.Payload, &body); err != nil {
				t.Fatal(err)
			}
			body["launch"].(map[string]any)["timeoutSeconds"] = tc.seconds
			body["leaseWindowSeconds"] = tc.window
			body["claim"].(map[string]any)["notAfter"] = tc.until
			body["issuedAt"] = issued
			payload, err := json.Marshal(body)
			if err != nil {
				t.Fatal(err)
			}
			signature := ed25519.Sign(private, append([]byte("SaintVision.NodeStartPermit.v2\x00"), payload...))
			envelope, err := json.Marshal(map[string][]byte{"payload": payload, "signature": signature})
			if err != nil {
				t.Fatal(err)
			}
			var typed contracts.NodeStartPermitV2
			if err = json.Unmarshal(payload, &typed); err != nil {
				t.Fatal(err)
			}
			_, _, signedErr := VerifyStart(envelope, public)
			_, directErr := New(typed, "fixture", public)
			if (signedErr == nil) != tc.valid || (directErr == nil) != tc.valid {
				t.Fatalf("valid=%v VerifyStart=%v New=%v", tc.valid, signedErr, directErr)
			}
		})
	}
}
