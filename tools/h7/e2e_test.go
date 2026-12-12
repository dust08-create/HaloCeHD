package main

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
)

// Fixture repositories: real git, the real commands (realMain with -C), one injected fault per check.

const okEmail = "agent@halo720.local"

func git(t *testing.T, dir, email string, args ...string) string {
	t.Helper()
	full := append([]string{"-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false"}, args...)
	cmd := exec.Command("git", full...)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(), "GIT_AUTHOR_NAME=t", "GIT_AUTHOR_EMAIL="+email, "GIT_COMMITTER_NAME=t", "GIT_COMMITTER_EMAIL="+email)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
	return string(out)
}

func write(t *testing.T, dir, rel, body string) {
	t.Helper()
	p := filepath.Join(dir, filepath.FromSlash(rel))
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

// addExec stages a file with git mode 100755 (the Windows file system has no mode of its own).
func addExec(t *testing.T, dir, rel string) {
	t.Helper()
	git(t, dir, okEmail, "add", rel)
	git(t, dir, okEmail, "update-index", "--chmod=+x", rel)
}

// The fixture repository is built once (about ten git processes) and copied for each test, which mutates its copy.
// The template is removed when the last test using it is done, and rebuilt if a later test needs it.
var tmpl struct {
	mu   sync.Mutex
	dir  string
	refs int
}

func copyTree(t *testing.T, from, to string) {
	t.Helper()
	err := filepath.WalkDir(from, func(p string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(from, p)
		if d.IsDir() {
			return os.MkdirAll(filepath.Join(to, rel), 0o755)
		}
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		return os.WriteFile(filepath.Join(to, rel), b, 0o644)
	})
	if err != nil {
		t.Fatal(err)
	}
}

// fixture is a repository with main (a clean tree: one script, the real hook) and a checked-out branch `work`.
func fixture(t *testing.T) string {
	t.Helper()
	tmpl.mu.Lock()
	if tmpl.dir == "" {
		d, err := os.MkdirTemp("", "h7-fixture-")
		if err != nil {
			tmpl.mu.Unlock()
			t.Fatal(err)
		}
		buildFixture(t, d)
		tmpl.dir = d
	}
	tmpl.refs++
	src := tmpl.dir
	tmpl.mu.Unlock()
	t.Cleanup(func() {
		tmpl.mu.Lock()
		defer tmpl.mu.Unlock()
		if tmpl.refs--; tmpl.refs == 0 {
			os.RemoveAll(tmpl.dir)
			tmpl.dir = ""
		}
	})
	dir := t.TempDir()
	copyTree(t, src, dir)
	return dir
}

func buildFixture(t *testing.T, dir string) {
	t.Helper()
	git(t, dir, okEmail, "init", "-q", "-b", "main")
	hook, err := os.ReadFile(filepath.Join("..", "hooks", "pre-push"))
	if err != nil {
		t.Fatal(err)
	}
	write(t, dir, "README.md", "fixture\n")
	write(t, dir, "tools/ok.sh", "#!/bin/sh\n")
	write(t, dir, "tools/hooks/pre-push", string(hook))
	git(t, dir, okEmail, "add", "README.md")
	addExec(t, dir, "tools/ok.sh")
	addExec(t, dir, "tools/hooks/pre-push")
	git(t, dir, okEmail, "commit", "-q", "-m", "base")
	git(t, dir, okEmail, "checkout", "-q", "-b", "work")
}

func commit(t *testing.T, dir, email, msg string) {
	t.Helper()
	git(t, dir, email, "commit", "-q", "-m", msg)
}

func h7(t *testing.T, args ...string) (int, Report, string) {
	t.Helper()
	var out, errb bytes.Buffer
	code := realMain(append(args, "--json"), &out, &errb)
	var rep Report
	if err := json.Unmarshal(out.Bytes(), &rep); err != nil {
		t.Fatalf("not JSON: %v\n%s\nstderr: %s", err, out.String(), errb.String())
	}
	// the text form of the same report (one run, not two: every run is a dozen git processes)
	return code, rep, rep.Text(slices.Contains(args, "-v"))
}

func finding(rep Report, id string) *CheckResult {
	for i := range rep.Checks {
		if rep.Checks[i].ID == id {
			return &rep.Checks[i]
		}
	}
	return nil
}

func TestGateCleanBranchPasses(t *testing.T) {
	t.Parallel()
	dir := fixture(t)
	write(t, dir, "docs/a.md", "fine\n")
	git(t, dir, okEmail, "add", "docs/a.md")
	commit(t, dir, okEmail, "docs")
	code, rep, txt := h7(t, "gate", "-C", dir, "--base", "main", "--allow-base")
	if code != ExitPass || rep.Verdict != VPass {
		t.Fatalf("exit %d: %s", code, txt)
	}
	if !strings.HasPrefix(txt, "h7 gate: PASS") || strings.Count(txt, "\n") != 1 {
		t.Errorf("a pass is one verdict line, got %q", txt)
	}
	if finding(rep, "emails").Verdict != VPass || finding(rep, "control_char").Verdict != VPass || finding(rep, "no-python").Verdict != VSkipped {
		t.Errorf("selection: %+v", rep.Checks)
	}
	if finding(rep, "no-python").SkippedBecause == "" || finding(rep, "emails").RanBecause == "" {
		t.Error("the JSON must say why each check ran or was skipped")
	}
	stamp, err := os.ReadFile(filepath.Join(dir, "builds", "gate", rep.Head+".json"))
	if err != nil || !strings.Contains(string(stamp), `"verdict": "PASS"`) {
		t.Errorf("no PASS stamp for head: %v %s", err, stamp)
	}
}

func TestGateFaultPerCheck(t *testing.T) {
	faults := []struct {
		name, check, fixHas string
		inject              func(t *testing.T, dir string) (email string)
	}{
		{"emails", "emails", "git config user.email", func(t *testing.T, dir string) string {
			write(t, dir, "docs/a.md", "x\n")
			git(t, dir, okEmail, "add", "docs/a.md")
			return "stranger@example.com"
		}},
		{"control_char", "control_char", "Edit or Write tool", func(t *testing.T, dir string) string {
			write(t, dir, "docs/a.md", "bad \x01 byte\n")
			git(t, dir, okEmail, "add", "docs/a.md")
			return okEmail
		}},
		{"exec-bit", "exec-bit", "git update-index --chmod=+x tools/new.sh", func(t *testing.T, dir string) string {
			write(t, dir, "tools/new.sh", "#!/bin/sh\n")
			git(t, dir, okEmail, "add", "tools/new.sh")
			return okEmail
		}},
		{"push-hook", "push-hook", "pull request", func(t *testing.T, dir string) string {
			write(t, dir, "tools/hooks/pre-push", "#!/bin/sh\nexit 0\n")
			addExec(t, dir, "tools/hooks/pre-push")
			return okEmail
		}},
		{"no-python", "no-python", "write the tool in Go", func(t *testing.T, dir string) string {
			write(t, dir, "tools/new.py", "print(1)\n")
			git(t, dir, okEmail, "add", "tools/new.py")
			return okEmail
		}},
	}
	for _, f := range faults {
		if !fullE2E && f.name != "emails" {
			continue
		}
		t.Run(f.name, func(t *testing.T) {
			t.Parallel()
			dir := fixture(t)
			email := f.inject(t, dir)
			commit(t, dir, email, "fault")
			code, rep, txt := h7(t, "gate", "-C", dir, "--base", "main", "--allow-base")
			if code != ExitFail || rep.Verdict != VFail {
				t.Fatalf("exit %d, want 1: %s", code, txt)
			}
			r := finding(rep, f.check)
			if r.Verdict != VFail || len(r.Findings) == 0 {
				t.Fatalf("%s did not fail: %+v", f.check, r)
			}
			for _, o := range rep.Checks {
				if o.ID != f.check && o.Verdict == VFail {
					t.Errorf("%s also failed: %+v", o.ID, o.Findings)
				}
			}
			var line string
			for _, l := range strings.Split(txt, "\n") {
				if strings.HasPrefix(l, "FAIL "+f.check+" ") {
					line = l
				}
			}
			if !strings.Contains(line, "fix: ") || !strings.Contains(line, f.fixHas) {
				t.Errorf("the failure line lacks its fix (%q): %q", f.fixHas, line)
			}
			if !strings.HasPrefix(txt, "h7 gate: FAIL") {
				t.Errorf("verdict line: %q", txt)
			}
		})
	}
}

func TestGateRefusals(t *testing.T) {
	fullOnly(t)
	t.Parallel()
	dir := fixture(t)
	if code, rep, txt := h7(t, "gate", "-C", dir, "--base", "nosuchref", "--allow-base"); code != ExitRefused || rep.Verdict != VRefused || !strings.Contains(txt, "does not resolve") {
		t.Errorf("bad base: %d %s", code, txt)
	}
	write(t, dir, "README.md", "dirty\n")
	code, _, txt := h7(t, "gate", "-C", dir, "--base", "main", "--allow-base")
	if code != ExitRefused || !strings.Contains(txt, "REFUSED") || !strings.Contains(txt, "commit or stash") {
		t.Errorf("dirty tree: %d %s", code, txt)
	}
	if code, _, _ := h7(t, "gate", "-C", t.TempDir(), "--base", "main", "--allow-base"); code != ExitRefused {
		t.Errorf("not a repository: %d", code)
	}
	if code, _, txt := h7(t, "gate", "-C", dir, "no-python"); code != ExitRefused || !strings.Contains(txt, "h7 check ID") {
		t.Errorf("gate with names: %d %s", code, txt)
	}
	if code, _, txt := h7(t, "check", "-C", dir, "--base", "main", "--allow-base", "nosuch"); code != ExitRefused || !strings.Contains(txt, "unknown check") {
		t.Errorf("unknown id: %d %s", code, txt)
	}
}

// h7 check judges the working tree: an uncommitted, even untracked, fault is found, and only the selected checks run.
func TestCheckSeesTheWorkingTree(t *testing.T) {
	fullOnly(t)
	t.Parallel()
	dir := fixture(t)
	code, rep, _ := h7(t, "check", "-C", dir, "--base", "main", "--allow-base")
	if code != ExitPass || finding(rep, "no-python").Verdict != VSkipped {
		t.Fatalf("clean tree: %d %+v", code, rep.Checks)
	}
	write(t, dir, "tools/untracked.py", "print(1)\n")
	write(t, dir, "notes.md", "ctl \x02\n")
	code, rep, txt := h7(t, "check", "-C", dir, "--base", "main", "--allow-base")
	if code != ExitFail || finding(rep, "no-python").Verdict != VFail || finding(rep, "control_char").Verdict != VFail {
		t.Fatalf("working tree faults: %d\n%s", code, txt)
	}
	code, rep, _ = h7(t, "check", "-C", dir, "--base", "main", "--allow-base", "no-python")
	if code != ExitFail || finding(rep, "control_char").Verdict != VSkipped || finding(rep, "control_char").SkippedBecause != "not named" {
		t.Errorf("named check: %d %+v", code, rep.Checks)
	}
}

func readStamp(t *testing.T, dir, head string) (Report, error) {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(dir, "builds", "gate", head+".json"))
	var r Report
	if err == nil {
		err = json.Unmarshal(b, &r)
	}
	return r, err
}

// The gate refuses a base other than origin/main unless --allow-base; `--base HEAD` (an empty diff) cannot
// pass or overwrite the head's stamp.
func TestGateBaseRule(t *testing.T) {
	fullOnly(t)
	t.Parallel()
	dir := fixture(t)
	write(t, dir, "tools/new.py", "print(1)\n")
	git(t, dir, okEmail, "add", "tools/new.py")
	commit(t, dir, okEmail, "fault")
	head := strings.TrimSpace(git(t, dir, okEmail, "rev-parse", "HEAD"))
	code, rep, _ := h7(t, "gate", "-C", dir, "--base", "main", "--allow-base")
	if code != ExitFail {
		t.Fatalf("exit %d", code)
	}
	st, err := readStamp(t, dir, head)
	if err != nil || st.Verdict != VFail || st.Base != "main" || st.BaseSHA == "" || st.MergeBase != rep.MergeBase || st.MergeBase == "" {
		t.Fatalf("stamp must carry verdict, base, base_sha and merge_base: %+v %v", st, err)
	}
	if code, _, txt := h7(t, "gate", "-C", dir, "--base", "HEAD"); code != ExitRefused || !strings.Contains(txt, "--allow-base") {
		t.Errorf("--base HEAD: %d %s", code, txt)
	}
	if st, err = readStamp(t, dir, head); err != nil || st.Verdict != VFail || st.Base != "main" {
		t.Errorf("the refused --base HEAD must not touch the stamp: %+v %v", st, err)
	}
}

func TestGateRemovesTheOldStampAndFailsWhenItCannotWrite(t *testing.T) {
	fullOnly(t)
	t.Parallel()
	dir := fixture(t)
	head := strings.TrimSpace(git(t, dir, okEmail, "rev-parse", "HEAD"))
	write(t, dir, "builds/gate/"+head+".json", `{"verdict":"PASS"}`)
	write(t, dir, "README.md", "dirty\n") // the run is refused, yet the old PASS must be gone
	if code, _, _ := h7(t, "gate", "-C", dir, "--base", "main", "--allow-base"); code != ExitRefused {
		t.Fatalf("exit %d", code)
	}
	if _, err := readStamp(t, dir, head); err == nil {
		t.Error("the old stamp survived a refused run")
	}
	git(t, dir, okEmail, "checkout", "--", "README.md")
	if err := os.RemoveAll(filepath.Join(dir, "builds")); err != nil {
		t.Fatal(err)
	}
	write(t, dir, "builds", "a file where the directory must go\n") // MkdirAll cannot succeed
	code, rep, txt := h7(t, "gate", "-C", dir, "--base", "main", "--allow-base")
	if code != ExitTool || rep.Verdict != VTool || !strings.Contains(txt, "stamp could not be written") {
		t.Errorf("stamp failure: %d %s", code, txt)
	}
}

func TestMissingGitIsATool(t *testing.T) {
	t.Setenv("PATH", "")
	var out, errb bytes.Buffer
	code := realMain([]string{"gate"}, &out, &errb)
	if code != ExitTool || !strings.Contains(out.String(), "TOOL") || !strings.Contains(out.String(), "git is not installed") {
		t.Errorf("exit %d: %q", code, out.String())
	}
}

// fullOnly skips a test that only the `-tags e2e` run needs.
func fullOnly(t *testing.T) {
	t.Helper()
	if !fullE2E {
		t.Skip("part of the full git matrix: go test -tags e2e ./tools/h7/")
	}
}
