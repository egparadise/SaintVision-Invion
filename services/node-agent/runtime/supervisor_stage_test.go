package runtime

import "testing"

func TestSupervisorStage(t *testing.T) {
	for _, stage := range []string{"claim_expired", "first_stale", "watch_clock", "child_wait", "seed", "exit_kill"} {
		if got := supervisorStage([]byte("supervisor125:" + stage + "\n{}\n")); got != stage {
			t.Fatal(stage)
		}
	}
	for _, raw := range []string{"", "supervisor125:private\n", "supervisor125:claim_expired extra\n", "supervisor125:pid", "other\nsupervisor125:pid\n", "supervisor125:seed\r\n"} {
		if supervisorStage([]byte(raw)) != "" {
			t.Fatal("unexpected diagnostic")
		}
	}
}
