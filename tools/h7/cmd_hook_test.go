package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestPMGuardDecisions(t *testing.T) {
	t.Parallel()
	longLines := strings.Repeat("line\n", 31)
	exact30Lines := strings.Repeat("line\n", 30)
	longChars := strings.Repeat("a", 3001)
	okBody := strings.Repeat("line\n", 10)
	bodyDir := t.TempDir()
	bodyFile := filepath.Join(bodyDir, "board.md")
	os.WriteFile(bodyFile, []byte(longLines), 0o644)

	cases := []struct {
		name     string
		input    string
		wantDeny bool
		wantSub  string
	}{
		{
			name:     "allow gemini normal edit in worktree",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"edit_file","args":{"Path":"c:\\proj\\Halo720Project\\wt\\931\\tools\\h7\\cmd_hook.go"}}}`,
			wantDeny: false,
		},
		{
			name:     "allow edit of PM.md in HaloCeHD root",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"write_file","args":{"Path":"c:\\proj\\Halo720Project\\HaloCeHD\\PM.md"}}}`,
			wantDeny: false,
		},
		{
			name:     "deny claude modelName",
			input:    `{"modelName":"Claude-Sonnet-4-5","toolCall":{"name":"run_command","args":{"CommandLine":"git status"}}}`,
			wantDeny: true,
			wantSub:  "Claude/Anthropic",
		},
		{
			name:     "deny anthropic modelName",
			input:    `{"modelName":"anthropic/opus","toolCall":{"name":"run_command","args":{"CommandLine":"git status"}}}`,
			wantDeny: true,
			wantSub:  "Claude/Anthropic",
		},
		{
			name:     "deny invoke_subagent targeting claude",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"invoke_subagent","args":{"Model":"claude-opus","Prompt":"hi"}}}`,
			wantDeny: true,
			wantSub:  "Claude/Anthropic",
		},
		{
			name:     "deny swarm targeting anthropic",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"swarm","args":{"action":"add","model":"anthropic-sonnet"}}}`,
			wantDeny: true,
			wantSub:  "Claude/Anthropic",
		},
		{
			name:     "deny edit_file in HaloCeHD/src",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"edit_file","args":{"Path":"c:\\proj\\HaloCeHD\\src\\main.c"}}}`,
			wantDeny: true,
			wantSub:  "wt/<ticket>",
		},
		{
			name:     "deny write_file in HaloCeHD/oxos",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"write_file","args":{"Path":"HaloCeHD/oxos/kernel.c"}}}`,
			wantDeny: true,
			wantSub:  "wt/<ticket>",
		},
		{
			name:     "deny write_file in HaloCeHD/loader",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"write_file","args":{"Path":"/proj/HaloCeHD/loader/boot.c"}}}`,
			wantDeny: true,
			wantSub:  "wt/<ticket>",
		},
		{
			name:     "deny edit_file in HaloCeHD/tools",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"edit_file","args":{"Path":"c:/proj/HaloCeHD/tools/h7/main.go"}}}`,
			wantDeny: true,
			wantSub:  "wt/<ticket>",
		},
		{
			name:     "deny path traversal into HaloCeHD/src",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"edit_file","args":{"Path":"c:/proj/HaloCeHD/docs/../src/main.c"}}}`,
			wantDeny: true,
			wantSub:  "wt/<ticket>",
		},
		{
			name:     "deny xbx writes",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"run_command","args":{"CommandLine":"xbx.exe writes on"}}}`,
			wantDeny: true,
			wantSub:  "xbx writes",
		},
		{
			name:     "deny eeprom write",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"run_command","args":{"CommandLine":"xbx eeprom write dump.bin"}}}`,
			wantDeny: true,
			wantSub:  "EEPROM",
		},
		{
			name:     "deny drive C write",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"run_command","args":{"CommandLine":"xbx write drive C foo.bin"}}}`,
			wantDeny: true,
			wantSub:  "drive C",
		},
		{
			name:     "allow normal windows path on C drive",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"run_command","args":{"CommandLine":"Set-Location 'c:\\proj\\wt\\931'; go test ./..."}}}`,
			wantDeny: false,
		},
		{
			name:     "allow gh issue edit 58 within limits",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"run_command","args":{"CommandLine":` + mustJSON(`gh issue edit 58 --body "`+strings.ReplaceAll(okBody, "\n", `\n`)+`"`) + `}}}`,
			wantDeny: false,
		},
		{
			name:     "allow gh issue edit 58 with exact 30 lines and trailing newline",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"run_command","args":{"CommandLine":` + mustJSON(`gh issue edit 58 --body "`+strings.ReplaceAll(exact30Lines, "\n", `\n`)+`"`) + `}}}`,
			wantDeny: false,
		},
		{
			name:     "deny gh issue edit 58 over 30 lines",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"run_command","args":{"CommandLine":` + mustJSON(`gh issue edit 58 --body "`+strings.ReplaceAll(longLines, "\n", `\n`)+`"`) + `}}}`,
			wantDeny: true,
			wantSub:  "board #58",
		},
		{
			name:     "deny gh issue edit 58 over 3000 chars",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"run_command","args":{"CommandLine":` + mustJSON(`gh issue edit 58 -b "`+longChars+`"`) + `}}}`,
			wantDeny: true,
			wantSub:  "board #58",
		},
		{
			name:     "deny gh issue edit 58 via body-file over 30 lines",
			input:    `{"modelName":"gemini-4-neon","toolCall":{"name":"run_command","args":{"CommandLine":` + mustJSON(`gh issue edit 58 --body-file "`+bodyFile+`"`) + `}}}`,
			wantDeny: true,
			wantSub:  "board #58",
		},
		{
			name:     "deny gh issue edit 58 via relative body-file resolved against cwd",
			input:    `{"modelName":"gemini-4-neon","cwd":` + mustJSON(bodyDir) + `,"toolCall":{"name":"run_command","args":{"CommandLine":"gh issue edit 58 --body-file board.md"}}}`,
			wantDeny: true,
			wantSub:  "board #58",
		},
		{
			name:     "malformed json defaults to allow",
			input:    `{not json`,
			wantDeny: false,
		},
	}

	for _, tc := range cases {
		dec := evalPMGuard(strings.NewReader(tc.input))
		if tc.wantDeny {
			errIf(t, dec.Decision != "deny" || !strings.Contains(dec.Reason, tc.wantSub), "%s: got %+v, want deny containing %q", tc.name, dec, tc.wantSub)
		} else {
			errIf(t, dec.Decision != "allow", "%s: got %+v, want allow", tc.name, dec)
		}
	}
}

func mustJSON(s string) string {
	b, _ := json.Marshal(s)
	return string(b)
}
