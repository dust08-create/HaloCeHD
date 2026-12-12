package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const (
	mpMods    = `{"alpha": ["src/a.c"], "beta": ["src/b.c", "src/asm/*.asm"]}`
	mpEntries = "alpha = [\"a_main\"]\nbeta = [\"b_entry\"]\n"
	mpDesc    = "id\tkind\towner_text\tagent_text\nmodule:alpha\tmodule\tThe alpha module.\tTech alpha.\nfunction:src/a.c:a_main\tfunction\tRuns alpha once per frame.\tagent a_main\n"
	mpA       = "int a_knob = 1; /* toggle */\n/* beta is called here */\nint a_main(void) { if (a_knob) { return b_entry() + b_inner(); } return 0; }\n"
	mpB       = "int b_entry(void) { return 1; }\nint b_inner(void) { return 2; }\n"
	mpAsm     = "; the asm part\nasm_hook:\n    call b_entry\n    ret\n"
	mpNm      = "003c9e80 T a_main\n003c9ec0 T b_entry\n003c9ee0 t b_inner\n003d0000 D a_knob\n"
	mpNasm    = "- NASM Map file ----\n\n-- Symbols ----\n\n---- No Section ----\n\nValue     Name\n00014E80  OCC_OFF\n\n---- Section .text ----\n\nReal              Virtual           Name\n          3B5000            3B5000  asm_hook\n          3B5006            3B5006  asm_hook.local\n"
	mpJSON    = `{"tag": "tmap1", "commit": "%s", "describe": "abc", "dirty": false, "flags": {"flavour": "dev", "opt": "O2"}, "built_utc": "2026-01-01T00:00:00Z", "cave_used": 10, "cave_size": 100}`
)

func mpRepo(t *testing.T) (root, commit string) {
	t.Helper()
	root = t.TempDir()
	git(t, root, okEmail, "init", "-q", "-b", "main")
	write(t, root, "docs/modules/modules.json", mpMods)
	write(t, root, "docs/modules/entries.toml", mpEntries)
	write(t, root, "docs/codemap/descriptions.tsv", mpDesc)
	write(t, root, "src/a.c", mpA)
	write(t, root, "src/b.c", mpB)
	write(t, root, "src/asm/x.asm", mpAsm)
	git(t, root, okEmail, "add", "-A")
	commit = strings.TrimSpace(git(t, root, okEmail, "commit", "-q", "-m", "base"))
	commit = strings.TrimSpace(git(t, root, okEmail, "rev-parse", "HEAD"))
	return
}

func TestMapFromTheBuildsCommit(t *testing.T) {
	t.Parallel()
	root, commit := mpRepo(t)
	write(t, root, "builds/tmap1.nm", mpNm)
	write(t, root, "builds/tmap1.map", mpNasm)
	write(t, root, "builds/tmap1.json", strings.Replace(mpJSON, "%s", commit, 1))
	// the working tree moves on: the map must still describe the commit the build came from
	write(t, root, "src/a.c", mpA+"int a_later(void) { return 9; }\n")
	rq, err := mapFindArtifacts(root, "tmap1")
	if err != nil {
		t.Fatal(err)
	}
	res, err := generateMap(context.Background(), rq)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasSuffix(res.Entry, "/builds/codemap/tmap1/index.md") {
		t.Fatal(res.Entry)
	}
	read := func(rel string) string {
		b, err := os.ReadFile(filepath.Join(root, "builds", "codemap", "tmap1", filepath.FromSlash(rel)))
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	idx := read("index.md")
	for _, w := range []string{"Code map of build tmap1", "[alpha](modules/alpha.md)", "[beta](modules/beta.md)", "commit " + commit[:12]} {
		if !strings.Contains(idx, w) {
			t.Errorf("index.md lacks %q:\n%s", w, idx)
		}
	}
	syms := read("SYMBOLS.tsv")
	if strings.Contains(syms, "a_later") {
		t.Error("the map read the working tree, not the build's commit")
	}
	for _, w := range []string{"a_main\tfunc\talpha\tsrc/a.c\t3\t0x003c9e80\t64\ttrue\tRuns alpha once per frame.", "b_inner\tfunc\tbeta\tsrc/b.c\t2\t0x003c9ee0", "asm_hook\tasm\tbeta\tsrc/asm/x.asm\t2\t0x003b5000", "a_knob\tdata\talpha\tsrc/a.c\t1\t0x003d0000"} {
		if !strings.Contains(syms, w) {
			t.Errorf("SYMBOLS.tsv lacks %q:\n%s", w, syms)
		}
	}
	calls := read("CALLS.tsv")
	if !strings.Contains(calls, "a_main\tb_entry\talpha\tbeta") || !strings.Contains(calls, "asm_hook\tb_entry\tbeta\tbeta") {
		t.Errorf("CALLS.tsv:\n%s", calls)
	}
	a := read("modules/alpha.md")
	if !strings.Contains(a, "The alpha module.") || !strings.Contains(a, "1 of them into a symbol that is not an entry point") || !strings.Contains(a, "`a_knob`") {
		t.Errorf("alpha.md:\n%s", a)
	}
	// a missing description is a draft row, never an error
	d := read("DRAFT_DESCRIPTIONS.tsv")
	if !strings.Contains(d, "function:src/b.c:b_entry\tfunction") || !strings.Contains(d, "module:beta\tmodule") || strings.Contains(d, "function:src/a.c:a_main") {
		t.Errorf("drafts:\n%s", d)
	}
	if res.Missing == 0 || !strings.Contains(read("map.json"), `"tag": "tmap1"`) {
		t.Error(res.Missing)
	}
}

func TestMapFindsTheOwnersFTPBuild(t *testing.T) {
	t.Parallel()
	root, commit := mpRepo(t)
	// the checkout sits inside a project folder that holds agent/ftp/default.*
	proj := t.TempDir()
	co := filepath.Join(proj, "HaloCeHD")
	if err := os.Rename(root, co); err != nil {
		t.Skip("cannot move the repo: ", err)
	}
	write(t, proj, "agent/ftp/default.nm", mpNm)
	write(t, proj, "agent/ftp/default.map", mpNasm)
	write(t, proj, "agent/ftp/default.json", strings.Replace(mpJSON, "%s", commit, 1))
	if _, err := mapFindArtifacts(co, "other"); err == nil {
		t.Fatal("a tag the FTP build is not must not match")
	}
	if got := mapFTPTag(co); got != "tmap1" {
		t.Fatal(got)
	}
	var out, errb bytes.Buffer
	code := realMain([]string{"map", "tmap1", "--root", co}, &out, &errb)
	if code != ExitPass || !strings.Contains(out.String(), "agent/ftp/default.*") || !strings.Contains(out.String(), "entry: ") || !strings.Contains(out.String(), "builds/codemap/tmap1/index.md") {
		t.Fatalf("%d\n%s\n%s", code, out.String(), errb.String())
	}
	// no tag: the tag of the FTP build
	out.Reset()
	if code := realMain([]string{"map", "--root", co}, &out, &errb); code != ExitPass {
		t.Fatalf("%d %s", code, errb.String())
	}
	if code := realMain([]string{"map", "../x", "--root", co}, &out, &errb); code != ExitRefused {
		t.Errorf("a path as a tag: %d", code)
	}
}

func TestMapNotesAWorkingTreeSource(t *testing.T) {
	t.Parallel()
	root, _ := mpRepo(t)
	write(t, root, "builds/tmap2.nm", mpNm)
	write(t, root, "builds/tmap2.json", strings.Replace(strings.Replace(mpJSON, "%s", "0000000000000000000000000000000000000000", 1), "tmap1", "tmap2", 1))
	rq, err := mapFindArtifacts(root, "tmap2")
	if err != nil {
		t.Fatal(err)
	}
	res, err := generateMap(context.Background(), rq)
	if err != nil {
		t.Fatal(err)
	}
	if len(res.Notes) == 0 || !strings.Contains(res.Notes[0], "not in this repository") {
		t.Errorf("a commit that is not here must say so: %v", res.Notes)
	}
}

func TestMapRefusesAManifestOfAnotherTag(t *testing.T) {
	t.Parallel()
	root, commit := mpRepo(t)
	write(t, root, "builds/tother.nm", mpNm)
	write(t, root, "builds/tother.json", strings.Replace(mpJSON, "%s", commit, 1)) // names tmap1
	rq, err := mapFindArtifacts(root, "tother")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := generateMap(context.Background(), rq); err == nil || !strings.Contains(err.Error(), "not \"tother\"") {
		t.Fatalf("%v", err)
	}
}
