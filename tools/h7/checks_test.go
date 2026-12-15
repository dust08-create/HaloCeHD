package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestEmailAllowlist(t *testing.T) {
	t.Parallel()
	a := parseAllow("# header\n\n  AB12  # who \n")
	fatalIf(t, len(a) != 1 || !a["ab12"], "%v", a)
	errIf(t, emailDigest("Agent@Halo720.local") != emailDigest("agent@halo720.local"), "case is not an identity")
	if got := len(parseAllow(emailAllow)); got != 6 {
		t.Errorf("shipped allowlist has %d identities, want 6", got)
	}
	for _, e := range []string{"agent@halo720.local", "pm@halo720.local", "noreply@anthropic.com", "noreply@github.com",
		"244081431+dust08-create@users.noreply.github.com"} {
		errIf(t, !parseAllow(emailAllow)[emailDigest(e)], "%s missing from the shipped allowlist", e)
	}
}

func TestJudgeEmails(t *testing.T) {
	t.Parallel()
	log := "aaaaaaaaaaaa1111\tagent@halo720.local\tnoreply@github.com\n" +
		"bbbbbbbbbbbb2222\tsomeone@halo720.local\tagent@halo720.local\n" + // a shared domain is not enough
		"cccccccccccc3333\tagent@halo720.local\ta@b\n"
	fs, err := judgeEmails(log, emailAllow)
	fatalIf(t, err != nil || len(fs) != 2, "%+v", fs)
	errIf(t, !strings.Contains(fs[0].Msg, "bbbbbbbb author email \"someone@halo720.local\"") || !strings.Contains(fs[1].Msg, "cccccccc committer email \"a@b\""), "%+v", fs)
	errIf(t, fs[0].Fix == "", "no fix line")
	if fs, err := judgeEmails("", emailAllow); err != nil || len(fs) != 0 {
		t.Error("an empty range passes")
	}
}

func TestControlChars(t *testing.T) {
	t.Parallel()
	line, col, val := controlChars([]byte("ok\tline\r\nsecond\x01x\nthird\x00\x1f\n\x0b"))
	errIf(t, len(val) != 4 || line[0] != 2 || col[0] != 7 || val[0] != 1 || line[1] != 3 || line[3] != 4, "%v %v %v", line, col, val)
	if _, _, v := controlChars([]byte("tabs\tand\r\nCRLF and \x7f are fine\n")); len(v) != 0 {
		t.Errorf("tab, CR, LF and DEL pass: %v", v)
	}
	for p, want := range map[string]bool{"a.md": true, "x/y.go": true, "a.xbe": false, "a.png": false, "Makefile": false} {
		errIf(t, isTextFile(p) != want, "isTextFile(%s) != %v", p, want)
	}
}

func TestJudgeModes(t *testing.T) {
	t.Parallel()
	recs := "100755 blob aaa\ttools/ok.sh\x00" +
		"100644 blob bbb\ttools/pm/bad.sh\x00" +
		"100644 blob ccc\ttools/hooks/pre-push\x00" +
		"100644 blob ddd\ttools/notes.txt\x00" + // not a script
		"100644 blob eee\ttests/run.sh\x00" + // outside tools/
		"120000 blob fff\ttools/link.sh\x00" // a symlink has no exec bit
	fs := judgeModes(recs)
	fatalIf(t, len(fs) != 2 || fs[0].File != "tools/pm/bad.sh" || fs[1].File != "tools/hooks/pre-push", "%+v", fs)
	if fs[0].Fix != "git update-index --chmod=+x tools/pm/bad.sh" {
		t.Errorf("fix %q", fs[0].Fix)
	}
	// the index format has the sha and a stage number before the tab
	errIf(t, len(judgeModes("100644 abc123 0\ttools/x.sh\x00")) != 1, "ls-files -s records are read too")
}

func TestJudgeNoPython(t *testing.T) {
	t.Parallel()
	ch := []Change{
		{'A', "tools/new.py", ""}, {'M', "tools/old.py", ""}, {'D', "tools/gone.py", ""},
		{'R', "tools/moved.py", "tools/was.py"}, {'C', "tools/copy.py", "tools/old.py"}, {'A', "tools/new.go", ""},
		{'A', "tools/UP.PY", ""}, {'A', "tools/w.pyw", ""}, {'A', "tools/t.pyi", ""}, {'A', "tools/Mixed.Py", ""},
		{'R', "tools/was_text.py", "tools/notes.txt"}, // a rename to .py from a non-Python file is an addition
		{'R', "tools/to_go.go", "tools/was.py"},       // leaving Python is fine
		{'R', "tools/moved.PYW", "tools/was.py"},      // Python to Python stays allowed
	}
	var got []string
	for _, f := range judgeNoPython(ch) {
		got = append(got, f.File)
	}
	want := "tools/new.py tools/copy.py tools/UP.PY tools/w.pyw tools/t.pyi tools/Mixed.Py tools/was_text.py"
	fatalIf(t, strings.Join(got, " ") != want, "got %v", got)
	for _, p := range []string{"a.PY", "a.pyw", "a.pyi", "dir/a.Pyi"} {
		errIf(t, !matchGlob("**/*.[pP][yY]", p) && !matchGlob("**/*.[pP][yY][wWiI]", p), "the check's inputs do not select %s", p)
	}
}

func TestEmailsMalformedLogLineIsAToolError(t *testing.T) {
	t.Parallel()
	if _, err := judgeEmails("abc\tonly-two-fields\n", emailAllow); err == nil {
		t.Fatal("a log line without 3 fields must be an error")
	}
	if fs, err := judgeEmails("\n", emailAllow); err != nil || len(fs) != 0 {
		t.Fatalf("a blank line is ignored: %v %v", fs, err)
	}
}

// The hook cases run the repository's real pre-push hook, not a stand-in.
func TestPushHookCasesAgainstTheRealHook(t *testing.T) {
	t.Parallel()
	sh, err := findShell()
	if err != nil {
		t.Skip(err)
	}
	dir := t.TempDir()
	body, err := os.ReadFile(filepath.Join("..", "hooks", "pre-push"))
	if err != nil {
		t.Fatal(err)
	}
	hook := filepath.Join(dir, "pre-push")
	if err := os.WriteFile(hook, body, 0o755); err != nil {
		t.Fatal(err)
	}
	if fs := runHookCases(context.Background(), sh, dir, filepath.ToSlash(hook)); len(fs) != 0 {
		t.Fatalf("the real hook fails its own check: %+v", fs)
	}
	// a hook that lets everything through fails: the push-to-main and delete cases
	if err := os.WriteFile(hook, []byte("#!/bin/sh\nexit 0\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	fs := runHookCases(context.Background(), sh, dir, filepath.ToSlash(hook))
	fatalIf(t, len(fs) != 3, "want main, v1 and delete-main to fail, got %+v", fs)
	// a hook that refuses everything fails the two allowed pushes
	if err := os.WriteFile(hook, []byte("#!/bin/sh\necho pull request >&2\nexit 1\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if fs = runHookCases(context.Background(), sh, dir, filepath.ToSlash(hook)); len(fs) != 2 {
		t.Fatalf("want the two allowed pushes to fail, got %+v", fs)
	}
}

func TestParseBatch(t *testing.T) {
	t.Parallel()
	got, err := parseBatch([]byte("abc blob 5\nhel\nl\nabd blob 0\n\n"), []string{"a", "b"})
	fatalIf(t, err != nil || string(got[0]) != "hel\nl" || len(got[1]) != 0, "%q %v", got, err)
	for _, bad := range []string{"", "x missing\n", "abc blob 9\nshort\n", "abc tree 1\nx\n", "abc blob zz\n"} {
		if _, err := parseBatch([]byte(bad), []string{"a"}); err == nil {
			t.Errorf("%q must be an error", bad)
		}
	}
}

// The source checks run on this checkout as `h7 check` runs them: the finding sets equal their baselines, no key new or stale.
func TestSourceChecksPassOnThisTree(t *testing.T) {
	t.Parallel()
	var o, e bytes.Buffer
	code := realMain([]string{"check", "-C", "../..", "-base", "HEAD", "-v", "reuse", "reuse_asm", "lever", "owners", "control_char", "oxos-import", "refcheck", "asm"}, &o, &e)
	fatalIf(t, code != ExitPass || !strings.Contains(o.String(), "8 ran"), "exit %d\n%s\n%s", code, &o, &e)
}

func TestLocalPathHits(t *testing.T) {
	t.Parallel()
	deny := "# c\n" + emailDigest("zork") + "\n"
	body := "ok C:/Users/USER/x and C:\\Users\\me\\y and /c/Users/Public/z\nbad C:\\Users\\" + "Zork\\a\nname Zork here\nfine /home/runner/w\n/mnt/c/Users/" + "bob/q\nbin\nescaped C:\\\\Users\\\\" + "Zork\\\\a"
	lines, kinds := localPathHits([]byte(body), deny)
	fatalIf(t, len(lines) != 4 || lines[0] != 2 || lines[1] != 3 || lines[2] != 5 || lines[3] != 7, "%v %v", lines, kinds)
	if l, _ := localPathHits([]byte("a\x00C:/Users/bob/x"), deny); len(l) != 0 {
		t.Error("binary skipped")
	}
	if got := len(parseAllow(userNameDeny)); got != 1 {
		t.Errorf("shipped deny list has %d hashes, want 1", got)
	}
}
