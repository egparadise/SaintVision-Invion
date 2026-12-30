// Package renewal enforces the PID 1 lease clock. A session is owned by one
// serialized control loop. Callers supply CLOCK_BOOTTIME, including suspend.
package renewal

import (
	"crypto/ed25519"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"time"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
)

const skew = 5 * time.Second

func verifiedBody(schema, domain, payload, signature string, key ed25519.PublicKey, out any) ([]byte, error) {
	raw, err := base64.StdEncoding.Strict().DecodeString(payload)
	if err != nil || len(raw) > 1<<20 {
		return nil, errors.New("invalid signed payload")
	}
	sig, err := base64.StdEncoding.Strict().DecodeString(signature)
	if err != nil || len(key) != ed25519.PublicKeySize || !ed25519.Verify(key, append([]byte(domain), raw...), sig) {
		return nil, errors.New("invalid signature")
	}
	if err = wire.Validate(schema, raw); err != nil {
		return nil, err
	}
	return raw, json.Unmarshal(raw, out)
}

// Validate bounds in seconds before converting a signed integer to time.Duration.
func validateStartBounds(start contracts.NodeStartPermitV2) error {
	if start.Launch.TimeoutSeconds < 1 || start.Launch.TimeoutSeconds > 26*60*60 {
		return errors.New("workload duration outside protocol limits")
	}
	if start.LeaseWindowSeconds < 20 || start.LeaseWindowSeconds > 50 {
		return errors.New("lease window outside protocol limits")
	}
	issued, err := time.Parse(time.RFC3339Nano, string(start.IssuedAt))
	until, deadlineErr := time.Parse(time.RFC3339Nano, string(start.Claim.NotAfter))
	if err != nil || deadlineErr != nil || !issued.Before(until) {
		return errors.New("invalid start acceptance interval")
	}
	return nil
}

// VerifyStart checks the signed message. Node admission separately checks its
// local sandbox policy, allocation proofs and the start acceptance deadline.
func VerifyStart(envelope []byte, key ed25519.PublicKey) (contracts.NodeStartPermitV2, string, error) {
	var start contracts.NodeStartPermitV2
	var signed contracts.SignedNodeStartPermitV2
	if err := wire.Validate("SignedNodeStartPermitV2", envelope); err != nil {
		return start, "", err
	}
	if err := json.Unmarshal(envelope, &signed); err != nil {
		return start, "", err
	}
	raw, err := verifiedBody("NodeStartPermitV2", "SaintVision.NodeStartPermit.v2\x00", signed.Payload, signed.Signature, key, &start)
	if err != nil {
		return start, "", err
	}
	if err := validateStartBounds(start); err != nil {
		return start, "", err
	}
	sum := sha256.Sum256(raw)
	return start, hex.EncodeToString(sum[:]), nil
}

type Session struct {
	start                   contracts.NodeStartPermitV2
	digest, keyID           string
	key                     ed25519.PublicKey
	sequence                int64
	lastBody                string
	deadline, anchor        time.Time
	total                   string
	anchorBoot, began, stop time.Duration
	terminal                bool
}

func New(start contracts.NodeStartPermitV2, digest string, key ed25519.PublicKey) (*Session, error) {
	if err := validateStartBounds(start); err != nil {
		return nil, err
	}
	if len(key) != ed25519.PublicKeySize {
		return nil, errors.New("invalid renewal key")
	}
	der, err := x509.MarshalPKIXPublicKey(key)
	if err != nil {
		return nil, err
	}
	sum := sha256.Sum256(der)
	return &Session{start: start, digest: digest, keyID: hex.EncodeToString(sum[:8]), key: append(ed25519.PublicKey(nil), key...)}, nil
}

func (s *Session) Sequence() int64     { return s.sequence }
func (s *Session) Deadline() time.Time { return s.deadline }
func (s *Session) TotalExpired(wall time.Time, boot time.Duration) bool {
	total, _ := time.Parse(time.RFC3339Nano, s.total)
	return s.sequence > 0 && (boot-s.began >= time.Duration(s.start.Launch.TimeoutSeconds)*time.Second || !s.now(wall, boot).Before(total.Add(-skew)))
}
func (s *Session) floor(boot time.Duration) time.Time { return s.anchor.Add(boot - s.anchorBoot) }
func (s *Session) now(wall time.Time, boot time.Duration) time.Time {
	if s.sequence != 0 && s.floor(boot).After(wall) {
		return s.floor(boot)
	}
	return wall
}
func (s *Session) Remaining(wall time.Time, boot time.Duration) time.Duration {
	if s.sequence == 0 || s.terminal || boot < s.anchorBoot {
		return 0
	}
	return max(0, min(s.stop-boot, s.deadline.Sub(s.now(wall, boot))-skew))
}
func (s *Session) Decide(envelope []byte, wall time.Time, boot time.Duration) string {
	if s.terminal || (s.sequence != 0 && s.Remaining(wall, boot) == 0) {
		s.terminal = true
		return "terminal"
	}
	var signed contracts.SignedExecutionRenewal
	var p contracts.ExecutionRenewal
	if len(envelope) > 16384 || wire.Validate("SignedExecutionRenewal", envelope) != nil || json.Unmarshal(envelope, &signed) != nil || signed.KeyId != s.keyID {
		return "rejected"
	}
	if _, err := verifiedBody("ExecutionRenewal", "SaintVision.ExecutionRenewal.v1\x00", signed.Payload, signed.Signature, s.key, &p); err != nil {
		return "rejected"
	}
	c := s.start.Claim
	if p.TenantId != c.TenantId || p.NodeId != c.NodeId || p.RecoveryEpoch != c.RecoveryEpoch || p.RunId != c.RunId || p.CommandId != c.CommandId || p.ClaimId != c.ClaimId || p.InstanceId != s.start.InstanceId || p.PermitDigest != s.digest {
		return "rejected"
	}
	if p.Sequence == s.sequence {
		if signed.Payload == s.lastBody {
			return "duplicate"
		}
		return "rejected"
	}
	if p.Sequence < s.sequence {
		return "stale"
	}
	if s.sequence == 0 && p.Sequence != 1 {
		return "rejected"
	}
	issued, e1 := time.Parse(time.RFC3339Nano, string(p.IssuedAt))
	end, e2 := time.Parse(time.RFC3339Nano, string(p.NotAfter))
	total, e3 := time.Parse(time.RFC3339Nano, string(p.TotalNotAfter))
	acceptUntil, e4 := time.Parse(time.RFC3339Nano, string(c.NotAfter))
	now := s.now(wall, boot)
	window := time.Duration(s.start.LeaseWindowSeconds) * time.Second
	timeout := time.Duration(s.start.Launch.TimeoutSeconds) * time.Second
	if e1 != nil || e2 != nil || e3 != nil || e4 != nil || !issued.Before(end) || end.After(total) || end.Sub(issued) > window || total.After(acceptUntil.Add(timeout+30*time.Second)) || issued.After(now.Add(skew)) {
		return "rejected"
	}
	if s.sequence != 0 && (s.total != string(p.TotalNotAfter) || end.Before(s.deadline)) {
		return "rejected"
	}
	if (s.sequence != 0 && issued.Before(s.floor(boot).Add(-skew))) || !end.Add(-skew).After(now) {
		return "stale"
	}
	anchor := issued
	if s.sequence == 0 {
		s.began = boot
	} else if old := s.floor(boot); old.After(anchor) {
		anchor = old
	}
	s.anchor, s.anchorBoot = anchor, boot
	s.sequence, s.lastBody, s.deadline, s.total = p.Sequence, signed.Payload, end, string(p.TotalNotAfter)
	s.stop = min(boot+window-skew, s.began+timeout)
	return "accepted"
}
