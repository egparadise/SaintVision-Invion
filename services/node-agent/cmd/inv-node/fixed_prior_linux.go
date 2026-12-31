package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"io"

	"github.com/egparadise/SaintVision-Invion/services/node-agent/transport"
)

// Only public material from the frozen publication. A prior signature binds the
// actual running instance to the certificate and durable policy before the write.
type priorFloor struct {
	Certificate     []byte
	DiskCertificate string
	DiskPolicy      string
	Nonce           string
	ObservedAt      int64
	Policy          []byte
	Signature       string
}

func readPriorFloor(r io.Reader) (*priorFloor, error) {
	const limit = 192 << 10
	data, err := io.ReadAll(io.LimitReader(r, limit+1))
	var p priorFloor
	if err != nil || len(data) > limit || json.Unmarshal(data, &p) != nil {
		return nil, badFixed
	}
	encoded, err := json.Marshal(p)
	n, errNonce := hex.DecodeString(p.Nonce)
	if err != nil || !bytes.Equal(data, encoded) || errNonce != nil || len(n) != 32 || p.ObservedAt <= 0 ||
		len(p.Certificate) == 0 || len(p.Certificate) > 65536 || len(p.Policy) == 0 || len(p.Policy) > 65536 {
		return nil, badFixed
	}
	return &p, nil
}

func (p *priorFloor) selectPublic(cert, key, policy []byte) ([]byte, []byte, error) {
	if p == nil {
		return cert, policy, nil
	}
	// No key rollover is supported during ordinary leaf renewal.
	if hashBytes(cert) != p.DiskCertificate || hashBytes(policy) != p.DiskPolicy {
		return nil, nil, badFixed
	}
	if _, err := tls.X509KeyPair(cert, key); err != nil {
		return nil, nil, badFixed
	}
	return p.Certificate, p.Policy, nil
}

func (p *priorFloor) matches(receipt map[string]any, key []byte) bool {
	if p == nil {
		return true
	}
	// Reconstruct only the historical challenge fields. Every other field
	// must come from this fresh measurement, including process and journal IDs.
	body := make(map[string]any, len(receipt))
	for k, v := range receipt {
		if k != "nodeSignature" {
			body[k] = v
		}
	}
	body["nonce"], body["observedAt"] = p.Nonce, p.ObservedAt
	raw, err := transport.CanonicalPeerFloorBody(body)
	pair, parseErr := tls.X509KeyPair(p.Certificate, key)
	private, ok := pair.PrivateKey.(ed25519.PrivateKey)
	signature, sigErr := hex.DecodeString(p.Signature)
	return err == nil && parseErr == nil && ok && sigErr == nil && p.Nonce != receipt["nonce"] &&
		ed25519.Verify(private.Public().(ed25519.PublicKey), append([]byte(transport.PeerFloorInstanceDomain), raw...), signature)
}
