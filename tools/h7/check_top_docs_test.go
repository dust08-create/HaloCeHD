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
		{"clean_card", topDocFile, "# Contract Card\nShort guide.\n", 0},
		{"models_tsv", topDocFile, "check models.tsv before merge\n", 1},
		{"own_kernel", topDocFile, "tool refuses while our own kernel runs\n", 1},
		{"launch_restart", topDocFile, "launch will restart the whole Xbox\n", 1},
		{"reboot_restart", topDocFile, "reboot may restart the whole Xbox\n", 1},
		{"shared_kernel", topDocFile, "One kernel for dev, playtest and release\n", 1},
		{"card_too_long", topDocFile, strings.Repeat("line\n", 51), 1},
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
		{"merge_with_card", []string{"tools/h7/cmd_merge.go", topDocFile}, 0},
		{"launch_with_card", []string{"tools/xbx/cmd_launch.go", topDocFile}, 0},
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
	b, err := os.ReadFile("../../" + topDocFile)
	if err != nil {
		t.Skipf("%s not present in test root", topDocFile)
	}
	if got := judgeTopDocStale(topDocFile, string(b)); len(got) != 0 {
		t.Errorf("%s failed stale check: %+v", topDocFile, got)
	}
}
