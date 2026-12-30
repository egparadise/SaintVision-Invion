package renewal

import (
	"crypto/ed25519"
	"encoding/json"
	"os"
	"testing"
	"time"
)

func TestFixedVectors(t *testing.T) {
	var vectors struct {
		StartPublicKey, RenewalPublicKey []byte
		PermitDigest, RenewalKeyId       string
		StartCases                       []struct {
			Name     string
			Envelope json.RawMessage
			Valid    bool
		}
		RenewalScenarios []struct {
			Name  string
			Steps []struct {
				Wall                               time.Time
				BootMillis, Sequence, StopInMillis int64
				Result                             string
				Renewal                            json.RawMessage
			}
		}
	}
	raw, err := os.ReadFile("../../../../contracts/fixtures/long-running-v2.json")
	if err != nil {
		t.Fatal(err)
	}
	if err = json.Unmarshal(raw, &vectors); err != nil {
		t.Fatal(err)
	}
	if len(vectors.StartCases) != 8 || len(vectors.RenewalScenarios) != 24 {
		t.Fatal("incomplete fixture")
	}
	for _, v := range vectors.StartCases {
		t.Run(v.Name, func(t *testing.T) {
			_, _, err := VerifyStart(v.Envelope, vectors.StartPublicKey)
			if (err == nil) != v.Valid {
				t.Fatalf("valid=%t err=%v", v.Valid, err)
			}
		})
	}
	start, digest, err := VerifyStart(vectors.StartCases[0].Envelope, vectors.StartPublicKey)
	if err != nil || digest != vectors.PermitDigest {
		t.Fatalf("start digest mismatch: %v", err)
	}
	for _, scenario := range vectors.RenewalScenarios {
		t.Run(scenario.Name, func(t *testing.T) {
			s, err := New(start, digest, ed25519.PublicKey(vectors.RenewalPublicKey))
			if err != nil || s.keyID != vectors.RenewalKeyId {
				t.Fatal("key mismatch")
			}
			for i, v := range scenario.Steps {
				boot := time.Duration(v.BootMillis) * time.Millisecond
				got := s.Decide(v.Renewal, v.Wall, boot)
				left := s.Remaining(v.Wall, boot).Milliseconds()
				if got != v.Result || s.Sequence() != v.Sequence || left != v.StopInMillis {
					t.Fatalf("step %d: got (%s,%d,%d) want (%s,%d,%d)", i, got, s.Sequence(), left, v.Result, v.Sequence, v.StopInMillis)
				}
			}
		})
	}
}
