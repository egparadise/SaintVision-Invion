package runtime

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"testing"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
)

func TestCheckpointSupportUsesPinnedLocalImage(t *testing.T) {
	image := "sha256:" + strings.Repeat("a", 64)
	for _, label := range []string{"workspace-v1", "", "unknown"} {
		d := testDocker(t, func(w http.ResponseWriter, r *http.Request) {
			if r.Method != "GET" {
				t.Errorf("unexpected %s", r.Method)
			}
			if r.URL.Path == "/version" {
				fmt.Fprint(w, `{"ApiVersion":"1.45","MinAPIVersion":"1.24","Os":"linux"}`)
				return
			}
			if r.URL.Path != "/v1.45/images/"+image+"/json" {
				t.Errorf("unexpected image query")
			}
			fmt.Fprintf(w, `{"Id":%q,"Config":{"Labels":{"ai.saintvision.checkpoint":%q,"ai.saintvision.workspace":"snapshot-tmpfs-v1","ai.saintvision.supervisor":"deadline-v1","ai.saintvision.output":"bounded-streams-v1"}}}`, image, label)
		})
		r := &Runner{config: Config{Image: image}, long: &longRuntime{docker: d}}
		call := func(id string, auth bool) int {
			q, _ := json.Marshal(contracts.NodeCheckpointSupportRequestV2{ImageDigest: id})
			result, status := r.LongRequest(context.Background(), "NodeCheckpointSupportRequestV2", q, func() bool { return auth })
			if status == 0 && result != (contracts.NodeCheckpointSupportResultV2{ImageDigest: image, Supported: label == "workspace-v1"}) {
				t.Fatalf("wrong support response: %+v", result)
			}
			return status
		}
		if call(image, false) != 403 || call("tag", true) != 400 || call("sha256:"+strings.Repeat("b", 64), true) != 409 {
			t.Fatal("scope")
		}
		if call(image, true) != 0 {
			t.Fatal("label", label)
		}
	}
}

func TestCheckpointSupportDoesNotGuessOnInspectionFailure(t *testing.T) {
	image := "sha256:" + strings.Repeat("a", 64)
	q, _ := json.Marshal(contracts.NodeCheckpointSupportRequestV2{ImageDigest: image})
	for _, tc := range []struct {
		body string
		want int
	}{
		{"", 503},
		{"{}", 503},
		{fmt.Sprintf(`{"Id":%q}`, image), 503},
		{`{"Id":"other","Config":{}}`, 409},
	} {
		d := testDocker(t, func(w http.ResponseWriter, req *http.Request) {
			if req.URL.Path == "/version" {
				fmt.Fprint(w, `{"ApiVersion":"1.45","MinAPIVersion":"1.24","Os":"linux"}`)
				return
			}
			if tc.body == "" {
				w.WriteHeader(http.StatusInternalServerError)
				return
			}
			fmt.Fprint(w, tc.body)
		})
		r := &Runner{config: Config{Image: image}, long: &longRuntime{docker: d}}
		result, status := r.LongRequest(context.Background(), "NodeCheckpointSupportRequestV2", q, func() bool { return true })
		if status != tc.want || result != nil {
			t.Fatalf("inspection failure returned %d, %+v", status, result)
		}
	}
}

func TestCheckpointReplyBindsAttemptAndInput(t *testing.T) {
	const id = "00000000-0000-4000-8000-000000000001"
	q := contracts.NodeCheckpointRequestV2{CommandId: id, ClaimId: id, InstanceId: id, Sequence: 1}
	launch := contracts.SandboxLaunchSpec{WorkspaceId: "wsp_01J00000000000000000000000", WorkspaceInput: &contracts.WorkspaceInput{Sha256: strings.Repeat("a", 64)}}
	raw := []byte(`{"directories":[],"files":[{"dataBase64":"MQ==","executable":false,"path":"progress","sha256":"6b86b273ff34fce19d6b804eff5a3f5747ada4eaa22f1d49c01e52ddb7875b4b","sizeBytes":1}],"format":"workspace-snapshot:1","workspaceId":"wsp_01J00000000000000000000000"}`)
	sum := sha256.Sum256(raw)
	result := contracts.NodeCheckpointResultV2{CommandId: id, ClaimId: id, InstanceId: id, Sequence: 1, InputSha256: launch.WorkspaceInput.Sha256, Sha256: hex.EncodeToString(sum[:]), SizeBytes: int64(len(raw)), DataBase64: base64.StdEncoding.EncodeToString(raw)}
	check := func(v contracts.NodeCheckpointResultV2, want int) {
		t.Helper()
		body, _ := json.Marshal(v)
		if _, got := checkpointResult(q, launch, body); got != want {
			t.Fatalf("got %d", got)
		}
	}
	check(result, 0)
	bad := result
	bad.Sequence++
	check(bad, 409)
	bad = result
	bad.SizeBytes++
	check(bad, 409)
	bad = result
	bad.InputSha256 = bad.Sha256
	check(bad, 409)
	bad = result
	bad.InstanceId = "00000000-0000-4000-8000-000000000002"
	check(bad, 409)
	r := Runner{long: &longRuntime{docker: &Docker{}, entries: map[contracts.CommandId]*execution{q.CommandId: {status: contracts.NodeExecutionStatusV2{CommandId: id, ClaimId: id, InstanceId: id, State: "stopped"}}}}}
	body, _ := json.Marshal(q)
	if _, status := r.LongRequest(context.Background(), "NodeCheckpointRequestV2", body, func() bool { return true }); status != 409 {
		t.Fatal(status)
	}
}
