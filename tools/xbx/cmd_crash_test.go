package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCrashSyms(t *testing.T) {
	if len(crashSyms) != 9 || crashSyms[0] != "rl_stk_in" || crashSyms[8] != "rl_err" {
		t.Fatalf("crashSyms %v", crashSyms)
	}
}

func TestCrashStatusRegistered(t *testing.T) {
	cmd, ok := registry["crash status"]
	if !ok || cmd.Removed || cmd.Run == nil {
		t.Fatalf("crash status not registered live: %+v", cmd)
	}
}

func TestCrashDumpRegistered(t *testing.T) {
	cmd, ok := registry["crash dump"]
	if !ok || cmd.Removed || cmd.Run == nil {
		t.Fatalf("crash dump not registered live: %+v", cmd)
	}
	if cmd.Usage != "xbx crash dump FILE" || !strings.Contains(cmd.Short, "offline") {
		t.Fatalf("crash dump usage/short: %q / %q", cmd.Usage, cmd.Short)
	}
}

func TestCrashDumpRun(t *testing.T) {
	cmd := registry["crash dump"]
	path := filepath.Join(t.TempDir(), "crash.bin")
	if err := os.WriteFile(path, crashRecord(), 0o644); err != nil {
		t.Fatal(err)
	}
	var out, errb bytes.Buffer
	c := &Ctx{Out: &out, Err: &errb, JSON: true}
	if code := cmd.Run(c, xss{path}); code != ExitOK {
		t.Fatalf("valid dump exit %d, err %q", code, errb.String())
	}
	if !strings.Contains(out.String(), `"build_tag"`) || !strings.Contains(out.String(), "gate-140") || !strings.Contains(c.Detail, "trigger=7") {
		t.Fatalf("json/detail: %q / %q", out.String(), c.Detail)
	}
	out.Reset()
	c.JSON = false
	if code := cmd.Run(c, xss{path}); code != ExitOK || !strings.Contains(out.String(), "H7CR crash record: trigger 7") {
		t.Fatalf("text dump exit %d out %q", code, out.String())
	}
	if code := cmd.Run(c, nil); code != ExitRefused {
		t.Fatalf("no args exit %d, want refused", code)
	}
	if code := cmd.Run(c, xss{path, path}); code != ExitRefused {
		t.Fatalf("two args exit %d, want refused", code)
	}
	if code := cmd.Run(c, xss{filepath.Join(t.TempDir(), "missing.bin")}); code != ExitFailed {
		t.Fatalf("missing file exit %d, want failed", code)
	}
	if err := os.WriteFile(path, []byte("not a crash record"), 0o644); err != nil {
		t.Fatal(err)
	}
	if code := cmd.Run(c, xss{path}); code != ExitFailed {
		t.Fatalf("invalid record exit %d, want failed", code)
	}
	// crash status refuses arguments before needing a seat or console.
	if code := registry["crash status"].Run(c, xss{"x"}); code != ExitRefused {
		t.Fatalf("crash status args exit %d, want refused", code)
	}
}
