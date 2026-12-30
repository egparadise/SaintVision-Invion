package workspace

import (
	"bytes"
	"encoding/json"
	"fmt"
	"unicode/utf16"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
)

const CheckpointBytes = 65536

func CheckpointEnabled(p contracts.SandboxLaunchSpec) bool {
	if p.WorkspaceInput == nil {
		return false
	}
	s, err := Input(p.WorkspaceInput, p.WorkspaceId)
	if err != nil {
		return false
	}
	for _, f := range s.Files {
		if f.Path == "inv-checkpoint-v1.enabled" {
			return f.DataBase64 == "MQ=="
		}
	}
	return false
}

// Checkpoint manifests use the same sorted, compact ASCII JSON as the CP.
// Decode verifies paths, ancestry, ordering, file hashes and base64 first.
func Checkpoint(raw []byte, id contracts.WorkspaceId) error {
	if len(raw) > CheckpointBytes {
		return ErrInvalid
	}
	s, err := Decode(raw, id)
	if err != nil || len(s.Files) == 0 || len(s.Files)+len(s.Directories) > 128 {
		return ErrInvalid
	}
	var total int64
	for _, f := range s.Files {
		total += f.SizeBytes
	}
	if total > 32768 {
		return ErrInvalid
	}
	var obj map[string]any
	if json.Unmarshal(raw, &obj) != nil {
		return ErrInvalid
	}
	var compact, ascii bytes.Buffer
	enc := json.NewEncoder(&compact)
	enc.SetEscapeHTML(false)
	if enc.Encode(obj) != nil {
		return ErrInvalid
	}
	for _, u := range utf16.Encode([]rune(string(bytes.TrimSuffix(compact.Bytes(), []byte("\n"))))) {
		if u < 127 {
			ascii.WriteByte(byte(u))
		} else {
			fmt.Fprintf(&ascii, "\\u%04x", u)
		}
	}
	if !bytes.Equal(raw, ascii.Bytes()) {
		return ErrInvalid
	}
	return nil
}
