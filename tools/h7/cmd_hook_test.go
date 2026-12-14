package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestHookFreezesFirstAuthorBudget(t *testing.T) {
	d := t.TempDir()
	t.Setenv("H7_STATE", d)
	ev := func(brief string) string {
		b := mustJSON(brief)
		return `{"hook_event_name":"PostToolUse","tool_name":"Agent","tool_input":{"prompt":` + b + `}}`
	}
	brief := "ROLE: author\nTICKET: #12 in o/r\nBUDGET: tools/code/h7=+150, xbe/release/pages=+2 (a ceiling, not a target)\nFRICTION: x\n"
	hookEvent(strings.NewReader(ev(brief)))
	hookEvent(strings.NewReader(ev(strings.Replace(brief, "+150", "+900", 1)))) // a relaunch must not change it
	hookEvent(strings.NewReader(ev("ROLE: review\nTICKET: 13\nBUDGET: a/b=+1\nFRICTION: x\n")))
	hookEvent(strings.NewReader(ev("ROLE: author\nTICKET: 14\nBUDGET: none\nFRICTION: x\n")))
	hookEvent(strings.NewReader(ev("ROLE: author\nTICKET: 14\nBUDGET: a/b=+5\nFRICTION: x\n")))
	sub := strings.Replace(ev("ROLE: author\nTICKET: 15\nBUDGET: a/b=+5\nFRICTION: x\n"), `{"hook_event_name"`, `{"agent_id":"a9","hook_event_name"`, 1)
	hookEvent(strings.NewReader(sub)) // from a subagent: ignored
	got, _ := os.ReadFile(filepath.Join(d, "grants.tsv"))
	rows := strings.Split(strings.TrimSpace(string(got)), "\n")
	if len(rows) != 2 || !strings.HasSuffix(rows[0], "\t12\ttools/code/h7\t150") || !strings.HasSuffix(rows[1], "\t12\txbe/release/pages\t2") {
		t.Fatalf("grants.tsv = %q", got)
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
	if len(f) != 7 || f[1] != "7" || f[2] != "author" || f[3] != "claude-sonnet-5-5" || f[4] != "113" || f[5] != "13" || f[6] != "a1" {
		t.Fatalf("models.tsv = %q", got)
	}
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
