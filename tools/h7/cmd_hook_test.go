package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestHookRecordsPickedAnswers(t *testing.T) {
	for _, c := range []struct{ pick, agent, grants, owner string }{
		{"Grant #900: xbe/release/bytes/module/filesystem +2048", "", "\t900\txbe/release/bytes/module/filesystem\t2048\n", ""},
		{"valve tools/code/* 3fa9c2d1", "", "", "valve tools/code/* 3fa9c2d1\n"},
		{"Grant #900: xbe/release/bytes +2048", "a9", "", ""}, // a subagent's event
		{"No, pay by savings", "", "", ""},
		{"Grant #900: tools/code/* +5 and more", "", "", ""},
	} {
		d := t.TempDir()
		t.Setenv("H7_STATE", d)
		agent := ""
		if c.agent != "" {
			agent = `"agent_id":"` + c.agent + `",`
		}
		hookEvent(strings.NewReader(`{` + agent + `"hook_event_name":"PostToolUse","tool_name":"AskUserQuestion","tool_response":{"answers":{"Q?":` + mustJSON(c.pick) + `}}}`))
		g, _ := os.ReadFile(filepath.Join(d, "granted.tsv"))
		o, _ := os.ReadFile(filepath.Join(d, "owner.tsv"))
		if (c.grants == "") != (len(g) == 0) || !strings.HasSuffix(string(g), c.grants) || string(o) != c.owner { // the row starts with the time
			t.Errorf("%q: grants %q owner %q", c.pick, g, o)
		}
	}
}

func TestHookTokenRow(t *testing.T) {
	d := t.TempDir()
	t.Setenv("H7_STATE", d)
	tr := filepath.Join(d, "agent-a1.jsonl")
	lines := []string{
		`{"type":"user","message":{"role":"user","content":"ROLE: author\nTICKET: #7\nx"}}`,
		`{"type":"assistant","message":{"id":"m1","model":"claude-sonnet-5-5","usage":{"input_tokens":2,"cache_creation_input_tokens":10,"cache_read_input_tokens":100,"output_tokens":5}}}`,
		`{"type":"assistant","message":{"id":"m1","model":"claude-sonnet-5-5","usage":{"input_tokens":2,"cache_creation_input_tokens":10,"cache_read_input_tokens":100,"output_tokens":9}}}`,
		`not json`,
		`{"type":"assistant","message":{"id":"m2","model":"claude-sonnet-5-5","usage":{"input_tokens":1,"output_tokens":4}}}`,
	}
	os.WriteFile(tr, []byte(strings.Join(lines, "\n")+"\n"), 0o644)
	hookEvent(strings.NewReader(`{"hook_event_name":"SubagentStop","agent_id":"a1","agent_transcript_path":` + mustJSON(tr) + `}`))
	got, _ := os.ReadFile(filepath.Join(d, "models.tsv"))
	f := strings.Split(strings.TrimSpace(string(got)), "\t")
	fatalIf(t, len(f) != 7 || f[1] != "7" || f[2] != "author" || f[3] != "claude-sonnet-5-5" || f[4] != "113" || f[5] != "13" || f[6] != "a1", "models.tsv = %q", got)

	// The PM: PreCompact and SessionEnd of the main session add a cumulative row (role pm, no ticket) of the main
	// transcript, whose first prompt is a list of blocks, not a string; an agent's own PreCompact adds nothing.
	main := filepath.Join(d, "main.jsonl")
	os.WriteFile(main, []byte(`{"type":"user","message":{"role":"user","content":[{"type":"text","text":"ROLE: author TICKET: 9"}]}}`+"\n"+
		`{"type":"assistant","message":{"id":"p1","model":"claude-opus-5-5","usage":{"input_tokens":3,"cache_read_input_tokens":40,"output_tokens":7}}}`+"\n"), 0o644)
	os.Remove(filepath.Join(d, "models.tsv"))
	for _, ev := range []string{"PreCompact", "SessionEnd"} {
		hookEvent(strings.NewReader(`{"hook_event_name":"` + ev + `","session_id":"s1","transcript_path":` + mustJSON(main) + `}`))
	}
	hookEvent(strings.NewReader(`{"hook_event_name":"PreCompact","agent_id":"a1","session_id":"s1","transcript_path":` + mustJSON(main) + `}`))
	got, _ = os.ReadFile(filepath.Join(d, "models.tsv"))
	rows := strings.Split(strings.TrimSpace(string(got)), "\n")
	f = strings.Split(rows[len(rows)-1], "\t")
	fatalIf(t, len(rows) != 2 || f[1] != "-" || f[2] != "pm" || f[4] != "43" || f[5] != "7" || f[6] != "pm-s1", "pm rows = %q", got)
}

func mustJSON(s string) string {
	b, _ := json.Marshal(s)
	return string(b)
}

func TestHookNeverBlocks(t *testing.T) {
	t.Setenv("H7_STATE", t.TempDir())
	for _, in := range []string{"", "{", `{"hook_event_name":"SubagentStop","agent_transcript_path":"/nope"}`, "[1]"} {
		hookEvent(strings.NewReader(in))
	}
	var out, errw strings.Builder
	if realMain([]string{"hook"}, &out, &errw) != ExitPass || out.String()+errw.String() != "" {
		t.Fatalf("hook output %q %q", out.String(), errw.String())
	}
}
