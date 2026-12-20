package main

import (
	"os"
	"strings"
	"testing"
)

func TestTopDocsStale(t *testing.T) {
	for _, tc := range []struct {
		name, file, text string
		want             int
	}{
		{"clean_agents", "AGENTS.md", "# Agents\nUse GitHub PR reviews.\n", 0},
		{"clean_pm", "PM.md", "# PM\nShort guide.\n", 0},
		{"models_tsv", "AGENTS.md", "check models.tsv before merge\n", 1},
		{"own_kernel", "PM.md", "tool refuses while our own kernel runs\n", 1},
		{"launch_restart", "AGENTS.md", "launch will restart the whole Xbox\n", 1},
		{"reboot_restart", "PM.md", "reboot may restart the whole Xbox\n", 1},
		{"shared_kernel", "AGENTS.md", "One kernel for dev, playtest and release\n", 1},
		{"pm_too_long", "PM.md", strings.Repeat("line\n", 51), 1},
	} {
		got := judgeTopDocStale(tc.file, tc.text)
		if len(got) != tc.want {
			t.Errorf("%s: got %d findings (%+v), want %d", tc.name, len(got), got, tc.want)
		}
	}
}

func TestTopDocsCoupled(t *testing.T) {
	for _, tc := range []struct {
		name  string
		paths []string
		want  int
	}{
		{"empty", nil, 0},
		{"unrelated", []string{"src/foo.c"}, 0},
		{"kernel_without_doc", []string{"src/recipe/kernel.tsv"}, 1},
		{"merge_with_agents", []string{"tools/h7/cmd_merge.go", "AGENTS.md"}, 0},
		{"launch_with_pm", []string{"tools/xbx/cmd_launch.go", "PM.md"}, 0},
		{"two_coupled_no_doc", []string{"tools/xbx/cmd_reboot.go", "tools/xbx/cmd_install.go"}, 2},
	} {
		var ch []Change
		for _, p := range tc.paths {
			ch = append(ch, Change{Path: p})
		}
		got := judgeTopDocCoupled(ch)
		if len(got) != tc.want {
			t.Errorf("%s: got %d findings (%+v), want %d", tc.name, len(got), got, tc.want)
		}
	}
}

func TestTopDocsCurrentFiles(t *testing.T) {
	for _, f := range []string{"AGENTS.md", "PM.md"} {
		b, err := os.ReadFile("../../" + f)
		if err != nil {
			t.Skipf("%s not present in test root", f)
		}
		if got := judgeTopDocStale(f, string(b)); len(got) != 0 {
			t.Errorf("%s failed stale check: %+v", f, got)
		}
	}
}
