package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func mkfile(t *testing.T, p, body string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

// A project folder with the owner's FTP build in agent/ftp and no builds/ at all (#753, the symbols gap of #737).
func ftpProject(t *testing.T) string {
	proj := t.TempDir()
	mkfile(t, filepath.Join(proj, "agent", "config.json"), "{}")
	mkfile(t, filepath.Join(proj, "HaloCeHD", "go.mod"), "module halo720\n")
	mkfile(t, filepath.Join(proj, "agent", "ftp", "default.json"), `{"tag": "t746dev4"}`)
	mkfile(t, filepath.Join(proj, "agent", "ftp", "default.nm"), "003c9e80 t slw_nop\n003c9e81 T pf_tsc\n")
	mkfile(t, filepath.Join(proj, "agent", "ftp", "default.map"), "-- Symbols ---\n\n---- No Section ----\n\nValue     Name\n00014E80  OCC_OFF\n\n---- Section .text ----\n\nReal              Virtual           Name\n          3B5000            3B5000  kernel_init\n          3B5006            3B5006  kernel_init.local\n")
	t.Setenv("XBX_ROOT", proj)
	t.Setenv("XBX_AGENT", filepath.Join(proj, "agent"))
	t.Setenv("XBX_BUILDS", filepath.Join(proj, "no-builds"))
	return proj
}

func TestSymbolsOfTheOwnersFTPBuild(t *testing.T) {
	ftpProject(t)
	tab, err := loadSymTab("t746dev4")
	if err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(tab.Sources, ","); !strings.Contains(got, "agent/ftp/default.nm") || !strings.Contains(got, "agent/ftp/default.map") {
		t.Errorf("sources: %s", got)
	}
	if s := tab.Lookup("kernel_init", true); len(s) != 1 || s[0].Addr != 0x3b5000 {
		t.Errorf("an asm label of the section rows: %+v", s)
	}
	if s := tab.Lookup("kernel_init.local", true); len(s) != 0 {
		t.Errorf("a local label is not a symbol: %+v", s)
	}
	if s := tab.Lookup("pf_tsc", true); len(s) != 1 || s[0].Addr != 0x3c9e81 {
		t.Errorf("%+v", s)
	}
	if _, err := loadSymTab("t999"); err == nil || !strings.Contains(err.Error(), "agent/ftp/default.json is not that tag") {
		t.Errorf("another tag must not read the FTP build: %v", err)
	}
	// no tag: the FTP build when builds/ has nothing
	if tab, err := loadSymTab(""); err != nil || tab.Tag != "t746dev4" {
		t.Errorf("%v %v", tab, err)
	}
	// a build under builds/ wins over the FTP copy
	b := filepath.Join(t.TempDir(), "builds")
	t.Setenv("XBX_BUILDS", b)
	mkfile(t, filepath.Join(b, "t746dev4.nm"), "003c9e80 t only_here\n")
	tab, err = loadSymTab("t746dev4")
	if err != nil || len(tab.Lookup("only_here", true)) != 1 || len(tab.Lookup("pf_tsc", true)) != 0 || len(tab.Lookup("kernel_init", true)) != 0 {
		t.Errorf("builds/ first: %v %+v", err, tab)
	}
}

func TestCodemapFindsTheMapOfATag(t *testing.T) {
	proj := ftpProject(t)
	mkfile(t, filepath.Join(proj, "HaloCeHD", "builds", "codemap", "t746dev4", "index.md"), "# Code map of build t746dev4\n")
	mkfile(t, filepath.Join(proj, "HaloCeHD", "builds", "codemap", "t746dev4", "modules", "memory.md"), "# Module memory\n")
	mkfile(t, filepath.Join(proj, "wt", "9", "builds", "codemap", "tw9", "index.md"), "# Code map of build tw9\n")
	var out, errb bytes.Buffer
	code := realMain([]string{"codemap", "--tag", "t746dev4", "--print"}, &out, &errb)
	if code != ExitOK || !strings.Contains(out.String(), "builds/codemap/t746dev4/index.md") || !strings.Contains(out.String(), "# Code map of build t746dev4") {
		t.Fatalf("%d\n%s\n%s", code, out.String(), errb.String())
	}
	out.Reset()
	code = realMain([]string{"codemap", "memory", "--tag", "t746dev4", "--json"}, &out, &errb)
	if code != ExitOK || !strings.Contains(out.String(), `"page"`) || !strings.Contains(out.String(), "modules/memory.md") || !strings.Contains(out.String(), `"entry"`) {
		t.Fatalf("%d\n%s", code, out.String())
	}
	// a build made in a worktree keeps its map there
	out.Reset()
	if code := realMain([]string{"codemap", "--tag", "tw9"}, &out, &errb); code != ExitOK || !strings.Contains(out.String(), "wt/9/builds/codemap/tw9/index.md") {
		t.Fatalf("%d\n%s", code, out.String())
	}
	out.Reset()
	if code := realMain([]string{"codemap", "nosuch", "--tag", "t746dev4"}, &out, &errb); code != ExitRefused {
		t.Errorf("a module that has no page: %d", code)
	}
	if code := realMain([]string{"codemap", "--tag", "t746dev4x", "--no-make"}, &out, &errb); code != ExitRefused {
		t.Errorf("no map and --no-make: %d", code)
	}
	if code := realMain([]string{"codemap", "../x", "--tag", "t746dev4"}, &out, &errb); code != ExitRefused {
		t.Errorf("a path as a module: %d", code)
	}
	if code := realMain([]string{"codemap", "--tag", "../x"}, &out, &errb); code != ExitRefused {
		t.Errorf("a path as a tag: %d", code)
	}
}

func TestCodemapMustMatchTheRunningCommit(t *testing.T) {
	proj := ftpProject(t)
	mkfile(t, filepath.Join(proj, "agent", "ftp", "default.json"), `{"tag": "t746dev4", "commit": "abc123"}`)
	d := filepath.Join(proj, "HaloCeHD", "builds", "codemap", "t746dev4")
	mkfile(t, filepath.Join(d, "index.md"), "x")
	mkfile(t, filepath.Join(d, "map.json"), `{"commit": "old999", "source": "commit old999"}`)
	if got := findCodemapDir("t746dev4"); got != "" {
		t.Fatalf("a map of another commit must not be taken: %s", got)
	}
	w := filepath.Join(proj, "wt", "5", "builds", "codemap", "t746dev4")
	mkfile(t, filepath.Join(w, "index.md"), "x")
	mkfile(t, filepath.Join(w, "map.json"), `{"commit": "abc123", "source": "commit abc123"}`)
	if got := findCodemapDir("t746dev4"); got != w {
		t.Fatalf("the map of the running commit: %s", got)
	}
	if n := mapNote(w); n != "commit abc123, source commit abc123" {
		t.Error(n)
	}
	// a tag that is not the FTP build: the newest map wins
	o, n := filepath.Join(proj, "HaloCeHD", "builds", "codemap", "tx"), filepath.Join(proj, "wt", "5", "builds", "codemap", "tx")
	mkfile(t, filepath.Join(o, "index.md"), "x")
	mkfile(t, filepath.Join(n, "index.md"), "x")
	past := time.Now().Add(-time.Hour)
	os.Chtimes(filepath.Join(o, "index.md"), past, past)
	if got := findCodemapDir("tx"); got != n {
		t.Errorf("newest: %s", got)
	}
}
