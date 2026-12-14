package main

import (
	"bytes"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"testing"
)

func TestHelpListsTheWholeSurface(t *testing.T) {
	t.Parallel()
	var out, errb bytes.Buffer
	if code := realMain([]string{"help"}, &out, &errb); code != 0 {
		t.Fatal(code)
	}
	for _, n := range sortedNames() {
		if !strings.Contains(out.String(), "  "+n+" ") {
			t.Errorf("help omits command %s", n)
		}
	}
	for _, c := range checks {
		if !strings.Contains(out.String(), c.ID) {
			t.Errorf("help omits check %s", c.ID)
		}
	}
	for _, want := range []string{"h7 check", "h7 gate", "Exit: 0 PASS, 1 FAIL, 2 REFUSED", "4 TOOL"} {
		if !strings.Contains(out.String(), want) {
			t.Errorf("help lacks %q", want)
		}
	}
	if strings.Contains(exitHelp, "BUDGET") || strings.Contains(out.String(), "BUDGET") {
		t.Error("the exit help still names the retired BUDGET verdict")
	}
	for _, n := range sortedNames() {
		out.Reset()
		if code := realMain([]string{"help", n}, &out, &errb); code != 0 || !strings.Contains(out.String(), "h7 "+n) {
			t.Errorf("help %s: %d %q", n, code, out.String())
		}
		out.Reset()
		if code := realMain([]string{n, "--help"}, &out, &errb); code != 0 || !strings.Contains(out.String(), "Exit:") {
			t.Errorf("%s --help: %d", n, code)
		}
	}
	if code := realMain([]string{"nosuch"}, &out, &errb); code != ExitRefused {
		t.Errorf("unknown command exits %d", code)
	}
}

func TestChecksRegistry(t *testing.T) {
	t.Parallel()
	// the expected IDs come from the sources: every ID: "x" literal in a non-test source file must be registered
	re := regexp.MustCompile(`(?m)^\s+ID:\s+"([^"]+)"`)
	files, _ := filepath.Glob("*.go")
	var want []string
	for _, f := range files {
		if strings.HasSuffix(f, "_test.go") {
			continue
		}
		b, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		for _, m := range re.FindAllStringSubmatch(string(b), -1) {
			want = append(want, m[1])
		}
	}
	sort.Strings(want)
	var got []string
	for _, c := range checks {
		got = append(got, c.ID)
		if c.Rule == "" || c.Short == "" || c.Budget <= 0 {
			t.Errorf("check %s is incomplete", c.ID)
		}
	}
	if strings.Join(got, " ") != strings.Join(want, " ") {
		t.Errorf("registered %v, but the sources define %v: a check must call registerCheck from init() (nothing else to edit; this test needs no list)", got, want)
	}
	var out, errb bytes.Buffer
	if realMain([]string{"checks"}, &out, &errb) != 0 || !strings.Contains(out.String(), "expected 10s") {
		t.Errorf("h7 checks: %q", out.String())
	}
}

// The tests move time only through the injected clock: no source in this package may sleep.
func TestNoSleepsInThisPackage(t *testing.T) {
	t.Parallel()
	files, _ := filepath.Glob("*.go")
	for _, f := range files {
		if f == "help_test.go" {
			continue
		}
		b, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		if strings.Contains(string(b), "time.Sleep") {
			t.Errorf("%s calls time.Sleep: inject the clock instead", f)
		}
	}
}
