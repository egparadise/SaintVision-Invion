package transport

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	"github.com/egparadise/SaintVision-Invion/services/node-agent/internal/wire"
	node "github.com/egparadise/SaintVision-Invion/services/node-agent/runtime"
)

const importDomain = "saintvision/model-import-stop/v1\x00"

func (s *ConfiguredStorage) SetImportJournal(j *node.Journal) { s.journal = j }

func (s *ConfiguredStorage) modelRead(ctx context.Context, raw []byte, closeOnly bool) (map[string]string, error) {
	denied := errors.New("model import unavailable")
	var input contracts.NodeStorageSampleInput
	if s.journal == nil || json.Unmarshal(raw, &input) != nil || !s.current() {
		return nil, denied
	}
	data, err := base64.StdEncoding.Strict().DecodeString(input.Challenge)
	if err != nil || len(data) > 65536 || wire.StrictJSON(data) != nil {
		return nil, denied
	}
	var req struct {
		Attempt   int64           `json:"attempt"`
		Challenge json.RawMessage `json:"challenge"`
		Lease     json.RawMessage `json:"lease"`
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	if dec.Decode(&req) != nil || req.Attempt != 1 || wire.Validate("ResourceLease", req.Lease) != nil || wire.Validate("NodeStorageChallenge", req.Challenge) != nil {
		return nil, denied
	}
	var c contracts.NodeStorageChallenge
	var l contracts.ResourceLease
	var policy contracts.NodeStorageRootConfig
	current, err := s.read()
	if err != nil || sha256.Sum256(current) != s.hash || json.Unmarshal(current, &policy) != nil || json.Unmarshal(req.Challenge, &c) != nil || json.Unmarshal(req.Lease, &l) != nil ||
		c.Channel != policy.Channel || c.Contribution_id != policy.Contribution_id || c.Root_version != policy.Root_version ||
		len(c.Items) != 1 || c.Items[0].Relative_path != "data.bin" || c.Items[0].Byte_size != 5 || c.Items[0].Checksum_sha256 == nil ||
		l.RunId != c.Run_id || l.TenantId != c.Channel.Tenant_id || !strings.HasPrefix(l.FencingToken, c.Channel.Recovery_epoch+":") || l.Amount != 1 {
		return nil, denied
	}
	expires, err := time.Parse(time.RFC3339Nano, string(l.ExpiresAt))
	if err != nil {
		return nil, denied
	}
	sum := sha256.Sum256(data)
	digest := hex.EncodeToString(sum[:])
	return s.journal.FinishModelRead(string(c.Run_id), digest, func() (map[string]string, error) {
		var sample map[string]string
		if !closeOnly && time.Now().Before(expires) && c.Expires_at <= expires.Unix() {
			body, _ := json.Marshal(contracts.NodeStorageSampleInput{Challenge: base64.StdEncoding.EncodeToString(req.Challenge)})
			sample, _ = s.Sample(ctx, body)
		}
		// Collect is synchronous and has closed every file, even on failure.
		// A null sample can release the lease but cannot commit a manifest.
		pair, err := s.tls.GetCertificate(nil)
		if err != nil || s.sampler.CheckCertificate(pair) != nil || !s.current() {
			return nil, denied
		}
		var id [16]byte
		if _, err = rand.Read(id[:]); err != nil {
			return nil, err
		}
		id[6] = id[6]&15 | 64
		id[8] = id[8]&63 | 128
		receipt := fmt.Sprintf("%x-%x-%x-%x-%x", id[:4], id[4:6], id[6:8], id[8:10], id[10:])
		payload, err := json.Marshal(map[string]any{"requestSha256": digest, "stopReceipt": receipt, "sample": sample, "stoppedAt": time.Now().Unix()})
		if err != nil {
			return nil, err
		}
		sig := ed25519.Sign(pair.PrivateKey.(ed25519.PrivateKey), append([]byte(importDomain), payload...))
		return map[string]string{"payload": base64.StdEncoding.EncodeToString(payload), "signature": base64.StdEncoding.EncodeToString(sig)}, nil
	})
}
