package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"halo720/tools/ratchet"
)

func TestReviewed(t *testing.T) {
	t.Parallel()
	log := "2026-12-14T13:29\toutcome\t880\treview\tsonnet\tok\tapprove\n" +
		"2026-12-14T13:30\toutcome\t881\treview\tsonnet\tfail\tno\n" +
		"2026-12-14T13:31\toutcome\t882\tauthor\tsonnet\tok\tdone\n" +
		"2026-12-14T13:32\tlaunch\t883\treview\tsonnet\t\n" +
		"2026-12-14T13:33\toutcome\t884\treview\tsonnet\tok\ta\n2026-12-14T13:40\toutcome\t884\treview\tsonnet\tfail\tb\n" +
		"2026-12-14T13:33\toutcome\t885\treview\tsonnet\tfail\ta\n2026-12-14T13:40\toutcome\t885\treview\tsonnet\tok\tb\n"
	for tk, want := range map[string]bool{"880": true, "881": false, "882": false, "883": false, "88": false, "884": false, "885": true} {
		if reviewed(log, tk, "2026-12-14T13:00") != want {
			t.Errorf("reviewed(%s) = %v", tk, !want)
		}
	}
	if !reviewed(log, "880", "2026-12-14T13:29") || reviewed(log, "880", "2026-12-14T13:30") {
		t.Error("a review older than the head's commit minute must not count; the same minute does")
	}
}

func TestStampWhy(t *testing.T) {
	t.Parallel()
	ok := Report{Verdict: VPass, Base: defaultBase, Merge: true, Head: "g", BaseSHA: "m", MergeBase: "b"}
	if w := stampWhy(&ok, "g", "m", "b"); w != "" {
		t.Errorf("good stamp rejected: %s", w)
	}
	for name, mut := range map[string]func(*Report){
		"fail": func(r *Report) { r.Verdict = VFail }, "branch only": func(r *Report) { r.Merge = false },
		"other head": func(r *Report) { r.Head = "x" }, "main moved": func(r *Report) { r.BaseSHA = "x" },
		"other base": func(r *Report) { r.MergeBase = "x" }, "other ref": func(r *Report) { r.Base = "main" },
	} {
		r := ok
		mut(&r)
		if stampWhy(&r, "g", "m", "b") == "" {
			t.Errorf("%s: stamp accepted", name)
		}
	}
}

// fakeMerge is a project folder (HaloCeHD, wt/875, models.tsv, a stamp) and a runner that answers git and gh from a table.
func fakeMerge(t *testing.T, models string) (*merger, *[]string, *bytes.Buffer) {
	t.Helper()
	root := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(root, "state"))
	W := filepath.Join(root, "wt", "875")
	for _, d := range []string{"HaloCeHD", W, filepath.Join(root, ".claude", "pm"), filepath.Join(root, ".claude", "hooks")} {
		os.MkdirAll(d, 0o755)
	}
	os.WriteFile(filepath.Join(root, ".claude", "pm", "models.tsv"), []byte(models), 0o644)
	os.WriteFile(filepath.Join(root, ".claude", "hooks", "h.py"), []byte("a = 1\n\n# c\nb = 2\n"), 0o644)
	st := Report{Verdict: VPass, Base: defaultBase, Merge: true, Head: "G1", BaseSHA: "M1", MergeBase: "B1",
		Ratchet: &ratchet.Report{Verdict: "PASS", States: map[string]int{"on": 2}}}
	os.MkdirAll(filepath.Dir(stampPath(W, "G1")), 0o755)
	os.WriteFile(stampPath(W, "G1"), st.JSON(), 0o644)
	var calls []string
	ans := map[string]string{
		"git rev-parse --abbrev-ref HEAD": "task/875-x", "git rev-parse origin/task/875-x": "G1", "git rev-parse HEAD": "G1",
		"git rev-parse origin/main": "M1", "git merge-base origin/main G1": "B1", "git ls-remote origin refs/heads/main": "M1\trefs/heads/main",
		"gh pr view task/875-x --json state -q .state -R dust08-create/HaloCeHD": "OPEN",
		"gh issue view 875 --json state -q .state -R dust08-create/HaloCeHD":     "OPEN",
		"gh issue view 875 --json body -q .body -R dust08-create/HaloCeHD":       "Parent: #866",
		"gh issue view 866 --json state -q .state -R dust08-create/HaloCeHD":     "OPEN",
		"gh issue view 866 --json body -q .body -R dust08-create/HaloCeHD":       "- [x] S3",
		"git log -1 --format=%cd --date=format-local:%Y-%m-%dT%H:%M G1":          "2026-12-14T12:00",
		"git rev-parse --short HEAD":                                             "abc1234",
	}
	m := &merger{c: &Ctx{Out: &bytes.Buffer{}}, root: root, ticket: "875",
		run: func(_ context.Context, dir, name string, args ...string) (string, error) {
			k := name + " " + strings.Join(args, " ")
			calls = append(calls, k)
			return ans[k], nil
		},
		gate: func(context.Context, *Ctx, string, string) (int, error) { return ExitPass, nil }}
	return m, &calls, m.c.Out.(*bytes.Buffer)
}

func TestMergeRefusesWithoutReview(t *testing.T) {
	m, calls, out := fakeMerge(t, "2026-12-14T13:31\tlaunch\t875\tauthor\tsonnet\t\n")
	if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "no ok review row") {
		t.Fatalf("code %d calls %v out %q", code, *calls, out)
	}
}

func TestMergeFlow(t *testing.T) {
	m, calls, out := fakeMerge(t, "2026-12-14T13:29\toutcome\t875\treview\tsonnet\tok\tapprove\n")
	if code := m.do(context.Background()); code != ExitPass {
		t.Fatalf("code %d: %s", code, out)
	}
	all := strings.Join(*calls, "\n")
	for _, want := range []string{"gh pr merge task/875-x --merge --match-head-commit G1 -R dust08-create/HaloCeHD", "git pull --ff-only -q",
		"git push -q origin --delete task/875-x", "Merged by h7 merge (main abc1234). ratchet PASS", "gh issue close 866"} {
		if !strings.Contains(all, want) {
			t.Errorf("missing %q in\n%s", want, all)
		}
	}
	if strings.Contains(all, "pr create") {
		t.Error("the PR was open: none to create")
	}
	if v, _ := os.ReadFile(filepath.Join(stateDir(), "values.tsv")); string(v) != "pm/code\t2\n" {
		t.Errorf("values.tsv %q", v)
	}
}

func TestMergeStopsWhenMainMoved(t *testing.T) {
	m, calls, out := fakeMerge(t, "x\toutcome\t875\treview\tsonnet\tok\t\n")
	run := m.run
	m.run = func(ctx context.Context, d, n string, a ...string) (string, error) {
		if n == "git" && a[0] == "ls-remote" {
			*calls = append(*calls, "ls-remote")
			return "M2\trefs/heads/main", nil
		}
		return run(ctx, d, n, a...)
	}
	if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "main moved") {
		t.Fatalf("code %d out %s", code, out)
	}
}

func TestMergeGateFailKeepsBranch(t *testing.T) {
	m, calls, _ := fakeMerge(t, "x\toutcome\t875\treview\tsonnet\tok\t\n")
	m.gate = func(context.Context, *Ctx, string, string) (int, error) { return ExitFail, nil }
	if code := m.do(context.Background()); code != ExitFail || strings.Contains(strings.Join(*calls, "\n"), "pr merge") {
		t.Fatalf("code %d calls %v", code, *calls)
	}
}

// install builds a real tiny module and moves it over a file that is in use by name only: old aside, new in.
func TestInstallBuildThenRename(t *testing.T) {
	if testing.Short() {
		t.Skip("builds with go")
	}
	root := t.TempDir()
	tools, bin := filepath.Join(root, "HaloCeHD", "tools"), filepath.Join(root, "toolchain", "bin")
	os.MkdirAll(filepath.Join(tools, "h7"), 0o755)
	os.MkdirAll(bin, 0o755)
	os.WriteFile(filepath.Join(tools, "go.mod"), []byte("module x\ngo 1.21\n"), 0o644)
	os.WriteFile(filepath.Join(tools, "h7", "main.go"), []byte("package main\nfunc main() {}\n"), 0o644)
	os.WriteFile(filepath.Join(bin, "h7.exe"), []byte("old"), 0o755)
	m := &merger{root: root}
	if err := m.install(context.Background(), "h7"); err != nil {
		t.Fatal(err)
	}
	if o, _ := os.ReadFile(filepath.Join(bin, "h7.old.exe")); string(o) != "old" {
		t.Errorf("old file not kept aside: %q", o)
	}
	if n, _ := os.ReadFile(filepath.Join(bin, "h7.exe")); len(n) < 1000 {
		t.Errorf("new h7.exe is %d bytes", len(n))
	}
	if _, err := os.Stat(filepath.Join(bin, "h7.new.exe")); err == nil {
		t.Error("temp build left behind")
	}
	if err := (&merger{root: root}).install(context.Background(), "nope"); err == nil {
		t.Error("a failed build must be an error and leave h7.exe alone")
	}
}
