package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"errors"
	node "github.com/egparadise/SaintVision-Invion/services/node-agent/runtime"
	"io"
	"path"
	"regexp"
	"strings"
	"time"
)

const layoutPurpose = "saintvision/node-nonroot-bind-layout/v1"

var badFixed = errors.New("NODE-0041: fixed-layout peer floor unavailable")
var layoutUUID = regexp.MustCompile("^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
var layoutNode = regexp.MustCompile("^nod_[0-9A-HJKMNP-TV-Z]{26}$")
var layoutDigest = regexp.MustCompile("^[0-9a-f]{64}$")

// Accept exact field names and reject duplicate keys, including nested objects.
func layoutObject(raw []byte, names ...string) (map[string]json.RawMessage, error) {
	d := json.NewDecoder(bytes.NewReader(raw))
	token, err := d.Token()
	if err != nil || token != json.Delim('{') {
		return nil, badFixed
	}
	fields := map[string]json.RawMessage{}
	for d.More() {
		token, err = d.Token()
		name, ok := token.(string)
		if err != nil || !ok || fields[name] != nil {
			return nil, badFixed
		}
		var value json.RawMessage
		if d.Decode(&value) != nil {
			return nil, badFixed
		}
		fields[name] = value
	}
	if _, err = d.Token(); err != nil {
		return nil, badFixed
	}
	if _, err = d.Token(); err != io.EOF || len(names) != len(fields) {
		return nil, badFixed
	}
	for _, name := range names {
		if fields[name] == nil {
			return nil, badFixed
		}
	}
	return fields, nil
}

func parseFixedLayout(raw, sig, key, pin []byte, c node.Config, generation int64, now time.Time) (map[string]string, error) {
	if generation < 1 {
		return nil, badFixed
	}
	args, _, err := verifyFixedLayout(raw, sig, key, pin, c, generation, now)
	return args, err
}

func verifyFixedLayout(raw, sig, key, pin []byte, c node.Config, generation int64, now time.Time) (map[string]string, *contribution, error) {
	block, rest := pem.Decode(key)
	if len(raw) > 16384 || block == nil || block.Type != "PUBLIC KEY" || len(bytes.TrimSpace(rest)) != 0 || hashBytes(block.Bytes) != strings.TrimSpace(string(pin)) {
		return nil, nil, badFixed
	}
	pub, err := x509.ParsePKIXPublicKey(block.Bytes)
	pk, ok := pub.(ed25519.PublicKey)
	if err != nil || !ok || !ed25519.Verify(pk, append([]byte(layoutPurpose+"\x00"), raw...), sig) {
		return nil, nil, badFixed
	}
	names := []string{"purpose", "tenant", "epoch", "node", "generation", "expires", "image", "configSource", "stateSource", "containerSpec", "socket", "cpuArgs"}
	fields, err := layoutObject(raw, names...)
	if err != nil {
		fields, err = layoutObject(raw, append(names, "storage")...)
	}
	if err != nil {
		return nil, nil, err
	}
	value := func(k string) string { var s string; _ = json.Unmarshal(fields[k], &s); return s }
	var n int64
	if json.Unmarshal(fields["generation"], &n) != nil || n < 1 || (generation != 0 && n != generation) || value("purpose") != layoutPurpose ||
		!layoutUUID.MatchString(c.TenantID) || !layoutUUID.MatchString(c.Epoch) || !layoutNode.MatchString(c.NodeID) ||
		value("tenant") != c.TenantID || value("epoch") != c.Epoch || value("node") != c.NodeID {
		return nil, nil, badFixed
	}
	end, err := time.Parse(time.RFC3339Nano, value("expires"))
	_, offset := end.Zone()
	// The host checks expiry for fresh admission and pins the original
	// admission time for the exact same container on reboot. Only a live
	// observation (explicit generation) requires unexpired approval now.
	if err != nil || offset != 0 || (generation != 0 && !end.After(now)) {
		return nil, nil, badFixed
	}
	src := value("configSource")
	if !path.IsAbs(src) || path.Clean(src) != src || strings.Count(src, "/") < 2 || value("stateSource") != src+"/state" ||
		!strings.HasPrefix(value("image"), "sha256:") || !layoutDigest.MatchString(strings.TrimPrefix(value("image"), "sha256:")) || !layoutDigest.MatchString(value("containerSpec")) {
		return nil, nil, badFixed
	}
	if !bytes.Equal(fields["socket"], []byte("null")) {
		socket, err := layoutObject(fields["socket"], "source", "target", "writable", "group")
		if err != nil {
			return nil, nil, err
		}
		var group uint32
		var source, target string
		if json.Unmarshal(socket["source"], &source) != nil || json.Unmarshal(socket["target"], &target) != nil || source != "/var/run/docker.sock" || target != source || string(socket["writable"]) != "true" || json.Unmarshal(socket["group"], &group) != nil || group == 0 || group == ^uint32(0) {
			return nil, nil, badFixed
		}
	}
	cpu, err := layoutObject(fields["cpuArgs"], "profile", "image", "executable")
	if err != nil {
		return nil, nil, err
	}
	args := map[string]string{}
	for k, r := range cpu {
		var v string
		if json.Unmarshal(r, &v) != nil || v == "" {
			return nil, nil, badFixed
		}
		args[k] = v
	}
	var binding *contribution
	if rawStorage, ok := fields["storage"]; ok {
		binding, err = parseContribution(rawStorage)
		if err != nil {
			return nil, nil, badFixed
		}
		args["storage-policy"] = fixedPolicyPath
	}
	return args, binding, nil
}
