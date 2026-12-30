package workspace

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
)

func TestCheckpointLimitsAndMarker(t *testing.T) {
	s := example()
	s.Directories = []string{}
	f := s.Files[0]
	f.Path = "inv-checkpoint-v1.enabled"
	wrap := func(body string) contracts.SandboxLaunchSpec {
		set := func(data []byte) (string, string) {
			sum := sha256.Sum256(data)
			return hex.EncodeToString(sum[:]), base64.StdEncoding.EncodeToString(data)
		}
		f.Sha256, f.DataBase64 = set([]byte(body))
		f.SizeBytes = int64(len(body))
		s.Files = []contracts.WorkspaceSnapshotFile{f}
		raw, _ := json.Marshal(s)
		hash, data := set(raw)
		return contracts.SandboxLaunchSpec{WorkspaceId: s.WorkspaceId, WorkspaceInput: &contracts.WorkspaceInput{Sha256: hash, SizeBytes: int64(len(raw)), DataBase64: data}}
	}
	if CheckpointEnabled(contracts.SandboxLaunchSpec{}) || CheckpointEnabled(wrap("1\n")) || !CheckpointEnabled(wrap("1")) {
		t.Fatal("marker")
	}
	for _, n := range []int{32768, 32769} {
		body := strings.Repeat("x", n)
		sum := sha256.Sum256([]byte(body))
		raw := []byte(fmt.Sprintf(`{"directories":[],"files":[{"dataBase64":"%s","executable":false,"path":"\ud83c\udf31","sha256":"%x","sizeBytes":%d}],"format":"workspace-snapshot:1","workspaceId":"%s"}`, base64.StdEncoding.EncodeToString([]byte(body)), sum, n, s.WorkspaceId))
		if (Checkpoint(raw, s.WorkspaceId) == nil) != (n == 32768) || Checkpoint(append(raw, '\n'), s.WorkspaceId) == nil {
			t.Fatal(n)
		}
	}
}
