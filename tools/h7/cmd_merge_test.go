package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"halo720/tools/ratchet"
)

func TestPRReviewOK(t *testing.T) {
	t.Parallel()
	since := time.Date(2026, 12, 14, 12, 0, 0, 0, time.UTC)
	at := func(h int) time.Time { return time.Date(2026, 12, 14, h, 0, 0, 0, time.UTC) }
	errIf(t, !prReviewOK([]prReview{{State: "APPROVED", SubmittedAt: at(13)}}, nil, since), "an approved review at or after the head counts")
	errIf(t, prReviewOK([]prReview{{State: "APPROVED", SubmittedAt: at(11)}}, nil, since), "a review older than the head must not count")
	errIf(t, !prReviewOK(nil, []prComment{{Body: "looks good\r\n  review: ok  \r\n", CreatedAt: at(12)}}, since), "a standalone REVIEW: OK comment line at the head time counts")
	errIf(t, !prReviewOK(nil, []prComment{{Body: "\uFEFFREVIEW: OK\r\n", CreatedAt: at(13)}}, since), "a REVIEW: OK first line after a UTF-8 BOM (PowerShell 5.1 gh --body-file -) counts")
	errIf(t, prReviewOK(nil, []prComment{{Body: "not yet REVIEW: OK", CreatedAt: at(13)}}, since), "an inline REVIEW: OK substring must not count")
	errIf(t, !prReviewOK([]prReview{{State: "COMMENTED", Body: "REVIEW: OK", SubmittedAt: at(13)}}, nil, since), "a REVIEW: OK review counts")
	errIf(t, prReviewOK([]prReview{{State: "CHANGES_REQUESTED", Body: "REVIEW: OK", SubmittedAt: at(13)}}, nil, since), "CHANGES_REQUESTED must be ignored even with REVIEW: OK")
	errIf(t, prReviewOK([]prReview{{State: "DISMISSED", Body: "REVIEW: OK", SubmittedAt: at(13)}}, nil, since), "DISMISSED must be ignored even with REVIEW: OK")
	errIf(t, prReviewOK([]prReview{{State: "CHANGES_REQUESTED", Body: "no", SubmittedAt: at(13)}}, []prComment{{Body: "ok", CreatedAt: at(13)}}, since), "no approval and no REVIEW: OK must not count")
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
		errIf(t, stampWhy(&r, "g", "m", "b") == "", "%s: stamp accepted", name)
	}
}

// fakeMerge is a project folder (HaloCeHD, wt/875, a stamp) and a runner that answers git and gh from a table.
func fakeMerge(t *testing.T, prReviewJSON string) (*merger, *[]string, *bytes.Buffer) {
	t.Helper()
	root := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(root, "state"))
	W := filepath.Join(root, "wt", "875")
	for _, d := range []string{"HaloCeHD", W} {
		os.MkdirAll(d, 0o755)
	}
	st := Report{Verdict: VPass, Base: defaultBase, Merge: true, Head: "G1", BaseSHA: "M1", MergeBase: "B1",
		Ratchet: &ratchet.Report{Verdict: "PASS", States: map[string]int{"on": 2}}}
	os.MkdirAll(filepath.Dir(stampPath(W, "G1")), 0o755)
	os.WriteFile(stampPath(W, "G1"), st.JSON(), 0o644)
	var calls []string
	ans := map[string]string{
		"git rev-parse --abbrev-ref HEAD": "task/875-x", "git rev-parse origin/task/875-x": "G1", "git rev-parse HEAD": "G1",
		"git rev-parse origin/main": "M1", "git merge-base origin/main G1": "B1", "git ls-remote origin refs/heads/main": "M1\trefs/heads/main",
		"gh pr view task/875-x --json reviews,comments -R dust08-create/HaloCeHD": prReviewJSON,
		"gh pr view task/875-x --json state -q .state -R dust08-create/HaloCeHD":  "OPEN",
		"gh issue view 875 --json state -q .state -R dust08-create/HaloCeHD":      "OPEN",
		"gh issue view 875 --json body -q .body -R dust08-create/HaloCeHD":        "Parent: #866",
		"gh issue view 866 --json state -q .state -R dust08-create/HaloCeHD":      "OPEN",
		"gh issue view 866 --json body -q .body -R dust08-create/HaloCeHD":        "- [x] S3",
		"git log -1 --format=%cI G1":                                              "2026-12-14T12:00:00Z",
		"git rev-parse --short HEAD":                                              "abc1234",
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

const okReviewJSON = `{"reviews":[{"state":"APPROVED","body":"","submittedAt":"2026-12-14T23:59:00Z"}],"comments":[]}`

func TestMergeRefusesWithoutReview(t *testing.T) {
	m, calls, out := fakeMerge(t, `{"reviews":[],"comments":[{"body":"wip","createdAt":"2026-12-14T23:59:00Z"}]}`)
	if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "no independent review") {
		t.Fatalf("code %d calls %v out %q", code, *calls, out)
	}
}

func TestMergeFlow(t *testing.T) {
	m, calls, out := fakeMerge(t, okReviewJSON)
	os.MkdirAll(stateDir(), 0o755)
	os.WriteFile(filepath.Join(stateDir(), "values.tsv"), []byte("pm/code\t99\ncover/tools/h7\t550\n"), 0o644)
	if code := m.do(context.Background()); code != ExitPass {
		t.Fatalf("code %d: %s", code, out)
	}
	all := strings.Join(*calls, "\n")
	for _, want := range []string{"gh pr merge task/875-x --merge --match-head-commit G1 -R dust08-create/HaloCeHD", "git pull --ff-only -q",
		"git push -q origin --delete task/875-x", "Merged by h7 merge (main abc1234). ratchet PASS", "gh issue close 866"} {
		errIf(t, !strings.Contains(all, want), "missing %q in\n%s", want, all)
	}
	errIf(t, strings.Contains(all, "pr create"), "the PR was open: none to create")
	if v, _ := os.ReadFile(filepath.Join(stateDir(), "values.tsv")); string(v) != "cover/tools/h7\t550\n" {
		t.Errorf("values.tsv %q", v)
	}
}

func TestWriteValuesAdaptiveRatchet(t *testing.T) {
	root := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(root, "state"))
	// Backoff halves step (1 -> 0.5), band initializes best to min(base, head); unmeasured report band row never writes best=0.
	writeValues(&Report{Ratchet: &ratchet.Report{Rows: []ratchet.Result{
		{Key: "tools/code", Step: 1, DefaultStep: 1, Backoff: true, Verdict: "PASS", Measured: true},
		{Key: "xbe/bench/ms", Base: 100, Head: 102, HasBand: true, Verdict: "PASS", Measured: true},
		{Key: "tools/h7/bench", Base: 0, Head: 0, HasBand: true, Verdict: "REPORT", Measured: false},
	}}})
	_, hasBenchBest := readValues()[ratchet.Best+"tools/h7/bench"]
	errIf(t, readSteps()["tools/code"] != 0.5 || readValues()[ratchet.Best+"xbe/bench/ms"] != 100 || hasBenchBest, "steps=%v vals=%v", readSteps(), readValues())

	// Second backoff halves 0.5 -> 0.25; band head=95 lowers best; head=98 does not raise best.
	writeValues(&Report{Ratchet: &ratchet.Report{Rows: []ratchet.Result{
		{Key: "tools/code", Step: 0.5, DefaultStep: 1, Backoff: true, Verdict: "PASS", Measured: true},
		{Key: "xbe/bench/ms", Base: 100, Head: 95, HasBand: true, Verdict: "PASS", Measured: true},
	}}})
	errIf(t, readSteps()["tools/code"] != 0.25 || readValues()[ratchet.Best+"xbe/bench/ms"] != 95, "steps=%v vals=%v", readSteps(), readValues())

	// Grant resets step back to DefaultStep (1); band head=98 leaves best at 95.
	writeValues(&Report{Ratchet: &ratchet.Report{Rows: []ratchet.Result{
		{Key: "tools/code", Step: 0.25, DefaultStep: 1, Grant: 500, Verdict: "PASS", Measured: true},
		{Key: "xbe/bench/ms", Base: 95, Head: 98, HasBand: true, Verdict: "PASS", Measured: true},
	}}})
	errIf(t, readSteps()["tools/code"] != 1 || readValues()[ratchet.Best+"xbe/bench/ms"] != 95, "steps=%v vals=%v", readSteps(), readValues())
}

func TestMergeStopsWhenMainMoved(t *testing.T) {
	m, calls, out := fakeMerge(t, okReviewJSON)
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
	m, calls, _ := fakeMerge(t, okReviewJSON)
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

func writeReleaseStamp(t *testing.T, m *merger, changed bool) {
	t.Helper()
	W := filepath.Join(m.root, "wt", m.ticket)
	st := Report{Verdict: VPass, Base: defaultBase, Merge: true, Head: "G1", BaseSHA: "M1", MergeBase: "B1",
		ReleaseChanged: changed, Ratchet: &ratchet.Report{Verdict: "PASS", States: map[string]int{"on": 2}}}
	os.WriteFile(stampPath(W, "G1"), st.JSON(), 0o644)
}

func writeHWReceipt(t *testing.T, body string) {
	t.Helper()
	dir := filepath.Join(stateDir(), "receipts")
	os.MkdirAll(dir, 0o755)
	os.WriteFile(filepath.Join(dir, "G1.json"), []byte(body), 0o644)
}

func TestMergeHWReceiptGate(t *testing.T) {
	origGH := ghOwnerComments
	ghOwnerComments = func(context.Context, string, string) ([]ghComment, error) { return nil, nil }
	t.Cleanup(func() { ghOwnerComments = origGH })

	// 1. Byte-identical / pure-Go PR skips hardware receipt check and merges cleanly.
	t.Run("byte-identical exempt", func(t *testing.T) {
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, false)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	// 2. Release-changed PR with missing receipt -> REFUSED.
	t.Run("missing receipt", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "missing/unreadable hardware receipt") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	// 3. Release-changed PR with stale/wrong-SHA receipt -> REFUSED.
	t.Run("stale sha", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, `{"ok":true,"head_sha":"OLD1","peak_ram_mb":110.0}`)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "stale hardware receipt") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	// 4. Release-changed PR with peak_ram_mb > 118.0 -> REFUSED.
	t.Run("ram cap exceeded", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, `{"ok":true,"head_sha":"G1","head":{"peak_ram_mb":118.5,"scenes":[{"scene":"a30_sun","median_ms":16.0,"noise_ms":0.2,"peak_ram_mb":118.5}]}}`)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "118.0 MB") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	// 5. Release-changed PR with frame-time regression beyond noise band -> REFUSED.
	t.Run("frame time regression", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, `{"ok":true,"head_sha":"G1","mode":"ab","base":{"scenes":[{"scene":"a30_sun","median_ms":16.0,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":110.01,"scenes":[{"scene":"a30_sun","median_ms":16.8,"noise_ms":0.2,"peak_ram_mb":110.01}]}}`)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "frame time regressed") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	// 6. Release-changed PR with valid passing receipt -> proceeds to merge.
	t.Run("passing receipt", func(t *testing.T) {
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, `{"ok":true,"head_sha":"G1","mode":"ab","base":{"scenes":[{"scene":"a30_sun","median_ms":16.0,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":110.01,"scenes":[{"scene":"a30_sun","median_ms":16.3,"noise_ms":0.2,"peak_ram_mb":110.01}]}}`)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	// 6b. #993: CPU regression beyond the band refuses even when frame time is flat
	// (GPU-bound scene hiding CPU cost), naming cpu time.
	t.Run("cpu time regression", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, `{"ok":true,"head_sha":"G1","mode":"ab","base":{"cpu_ms":8.0,"scenes":[{"scene":"a30_sun","median_ms":16.0,"cpu_ms":8.0,"cpu_p95_ms":8.4,"cpu_noise_ms":0.2,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":110.01,"cpu_ms":9.2,"scenes":[{"scene":"a30_sun","median_ms":16.0,"cpu_ms":9.2,"cpu_p95_ms":9.6,"cpu_noise_ms":0.2,"noise_ms":0.2,"peak_ram_mb":110.01}]},"delta_cpu_ms":1.2}`)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "cpu time regressed") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	// 6c. CPU delta inside the noise band (max(2*noise, 0.5)) passes.
	t.Run("cpu within band", func(t *testing.T) {
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, `{"ok":true,"head_sha":"G1","mode":"ab","base":{"scenes":[{"scene":"a30_sun","median_ms":16.0,"cpu_ms":8.0,"cpu_noise_ms":0.2,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":110.01,"scenes":[{"scene":"a30_sun","median_ms":16.0,"cpu_ms":8.4,"cpu_noise_ms":0.2,"noise_ms":0.2,"peak_ram_mb":110.01}]}}`)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	// 6d. Older base receipt without cpu_ms: no CPU gate (both sides must report it).
	t.Run("cpu not reported by base", func(t *testing.T) {
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, `{"ok":true,"head_sha":"G1","mode":"ab","base":{"scenes":[{"scene":"a30_sun","median_ms":16.0,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":110.01,"scenes":[{"scene":"a30_sun","median_ms":16.0,"cpu_ms":12.0,"cpu_noise_ms":0.2,"noise_ms":0.2,"peak_ram_mb":110.01}]}}`)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	// 7. Release-changed PR with owner waiver -> proceeds to merge despite regression.
	t.Run("owner waiver", func(t *testing.T) {
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, `{"ok":true,"head_sha":"G1","mode":"ab","base":{"scenes":[{"scene":"a30_sun","median_ms":16.0,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":110.1,"scenes":[{"scene":"a30_sun","median_ms":16.8,"noise_ms":0.2,"peak_ram_mb":110.1}]}}`)
		os.WriteFile(filepath.Join(stateDir(), "owner.tsv"), []byte("hw-waive #875\n"), 0o644)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})
}

func TestParetoRatchetAndHWLowWater(t *testing.T) {
	const targets = "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\n" +
		"xbe/release/bytes\tbytes\tstep\t1\t-\tbudget\ton\trelease\n" +
		"xbe/playtest/extra\tbytes\tcap\t10485760\t-\tnone\ton\tcap\n"

	judge := func(headBytes int64, paid string, grants []byte) ratchet.Report {
		t.Helper()
		in := ratchet.Input{
			Head: []byte(targets), Base: []byte(targets),
			HeadVal: map[string]int64{"xbe/release/bytes": headBytes, "xbe/playtest/extra": 1000},
			BaseVal: map[string]int64{"xbe/release/bytes": 100000, "xbe/playtest/extra": 1000},
			Added:   map[string]int64{"xbe/release/bytes": 100000},
			Ticket:  "965", Grants: grants,
		}
		if paid != "" {
			in.Paid = map[string]string{"xbe/release/bytes": paid}
		}
		rep, err := ratchet.Judge(in)
		if err != nil {
			t.Fatal(err)
		}
		return rep
	}

	// Without Pareto win, 1% step requires <= 99000 bytes so flat 100000 fails.
	errIf(t, judge(100000, "", nil).Verdict != "FAIL", "unpaid flat release must fail 1%% step")

	// 1. Frame-time win relaxes xbe/release/bytes from step to lock (<= 0 B growth).
	frameWin := hwReceipt{
		OK: true, Mode: "ab", HeadSHA: "G1",
		Base: &hwBuild{Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.0, NoiseMS: 0.2, PeakRAMMB: 110.0}}},
		Head: &hwBuild{PeakRAMMB: 110.0 + 8.0/1024, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 14.8, NoiseMS: 0.2, PeakRAMMB: 110.0 + 8.0/1024}}},
	}
	why := hwParetoWin(&frameWin, "G1", nil)
	errIf(t, !strings.HasPrefix(why, "hw-frame("), "expected frame win, got %q", why)
	rep := judge(100000, why, nil)
	errIf(t, rep.Verdict != "PASS" || !strings.Contains(rep.Line(), "paid=hw-frame("), "frame win should pass flat release: %s", rep.Line())

	// 2. Peak RAM win (<= -0.5 MB) with no frame-time regression relaxes step to lock.
	ramWin := hwReceipt{
		OK: true, Mode: "ab", HeadSHA: "G1",
		Base: &hwBuild{Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.0, NoiseMS: 0.2, PeakRAMMB: 110.0}}},
		Head: &hwBuild{PeakRAMMB: 109.2, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.1, NoiseMS: 0.2, PeakRAMMB: 109.2}}},
	}
	why = hwParetoWin(&ramWin, "G1", nil)
	errIf(t, !strings.HasPrefix(why, "hw-ram("), "expected ram win, got %q", why)
	errIf(t, judge(100000, why, nil).Verdict != "PASS", "ram win should pass flat release")

	// 3. Static byte growth with a Pareto win still fails unless owner Trade #N: approves it.
	growRep := judge(100200, why, nil)
	errIf(t, growRep.Verdict != "FAIL" || !strings.Contains(growRep.Line(), "Trade #N: xbe/release/bytes +200"), "static growth without Trade must fail with hint: %s", growRep.Line())
	grants, _ := parseOwnerComments([]ghComment{{Login: repoOwner, Body: "Trade #965: xbe/release/bytes +200", CreatedAt: time.Now()}}, "965")
	errIf(t, judge(100200, why, grants).Verdict != "PASS", "owner Trade #965 should approve bounded static growth")

	// 4. Unwaived regression on another scene cancels Pareto win.
	mixed := hwReceipt{
		OK: true, Mode: "ab", HeadSHA: "G1",
		Base: &hwBuild{Scenes: []hwScene{
			{Scene: "a30_sun", MedianMS: 16.0, NoiseMS: 0.2, PeakRAMMB: 110.0},
			{Scene: "b30_beach", MedianMS: 14.0, NoiseMS: 0.2, PeakRAMMB: 110.0},
		}},
		Head: &hwBuild{PeakRAMMB: 110.0, Scenes: []hwScene{
			{Scene: "a30_sun", MedianMS: 14.5, NoiseMS: 0.2, PeakRAMMB: 110.0},
			{Scene: "b30_beach", MedianMS: 14.9, NoiseMS: 0.2, PeakRAMMB: 110.0},
		}},
	}
	errIf(t, hwParetoWin(&mixed, "G1", nil) != "", "regression on another scene must cancel Pareto win")

	// 4b. #993: a CPU regression cancels a frame-time Pareto win.
	cpuReg := hwReceipt{
		OK: true, Mode: "ab", HeadSHA: "G1",
		Base: &hwBuild{Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.0, CPUMS: 8.0, CPUNoiseMS: 0.2, NoiseMS: 0.2, PeakRAMMB: 110.0}}},
		Head: &hwBuild{PeakRAMMB: 110.0, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 14.5, CPUMS: 9.2, CPUNoiseMS: 0.2, NoiseMS: 0.2, PeakRAMMB: 110.0}}},
	}
	errIf(t, hwParetoWin(&cpuReg, "G1", nil) != "", "cpu regression must cancel Pareto win")

	// 4c. A CPU win on a GPU-bound scene (flat frame time, no RAM regression) is a Pareto win.
	cpuScene := func(frame, cpu, ram float64) hwScene {
		return hwScene{Scene: "a30_sun", MedianMS: frame, CPUMS: cpu, CPUNoiseMS: 0.2, NoiseMS: 0.2, PeakRAMMB: ram}
	}
	cpuWin := func(frame, ram float64) hwReceipt {
		return hwReceipt{OK: true, Mode: "ab", HeadSHA: "G1",
			Base: &hwBuild{Scenes: []hwScene{cpuScene(16.0, 9.0, 110.0)}},
			Head: &hwBuild{PeakRAMMB: ram, Scenes: []hwScene{cpuScene(frame, 7.5, ram)}}}
	}
	gpuBound := cpuWin(16.0, 110.0)
	why = hwParetoWin(&gpuBound, "G1", nil)
	errIf(t, why != "hw-cpu(-1.50ms)", "expected hw-cpu(-1.50ms), got %q", why)
	errIf(t, judge(100000, why, nil).Verdict != "PASS", "cpu win should pass flat release")
	small := cpuWin(16.0, 110.0)
	small.Head.Scenes[0].CPUMS = 8.7 // -0.3 ms is inside max(2*noise, 0.5 ms)
	errIf(t, hwParetoWin(&small, "G1", nil) != "", "cpu delta inside noise must not win")

	// 4d. A CPU win with a frame-time or RAM regression is no win.
	for _, bad := range []hwReceipt{cpuWin(16.8, 110.0), cpuWin(16.0, 111.0)} {
		errIf(t, hwParetoWin(&bad, "G1", nil) != "", "cpu win with a regression must not win: %+v", bad.Head.Scenes[0])
	}

	// 5. Hard 118 MB cap is never relaxed even with a large frame-time win or hw-waive.
	overCap := hwReceipt{
		OK: true, Mode: "ab", HeadSHA: "G1",
		Base: &hwBuild{Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.0, NoiseMS: 0.2, PeakRAMMB: 117.0}}},
		Head: &hwBuild{PeakRAMMB: 118.2, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 12.0, NoiseMS: 0.2, PeakRAMMB: 118.2}}},
	}
	errIf(t, hwParetoWin(&overCap, "G1", nil) != "", "118 MB cap violation must never earn Pareto win")

	// 6. writeValues persists best/hw/... low-water marks and only lowers them.
	root := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(root, "state"))
	writeHWReceipt(t, `{"ok":true,"mode":"ab","head_sha":"G1","head":{"peak_ram_mb":110.0,"scenes":[{"scene":"a30_sun","median_ms":15.25,"noise_ms":0.2,"peak_ram_mb":110.0}]}}`)
	writeValues(&Report{Head: "G1"})
	v := readValues()
	errIf(t, v[ratchet.Best+"hw/frame_us/a30_sun"] != 15250 || v[ratchet.Best+"hw/ram_kb/a30_sun"] != 112640, "initial best/hw wrong: %v", v)

	// Higher values must not raise low-water marks; lower values must lower them.
	writeHWReceipt(t, `{"ok":true,"mode":"ab","head_sha":"G1","head":{"peak_ram_mb":110.5,"scenes":[{"scene":"a30_sun","median_ms":14.5,"noise_ms":0.2,"peak_ram_mb":110.5}]}}`)
	writeValues(&Report{Head: "G1"})
	v = readValues()
	errIf(t, v[ratchet.Best+"hw/frame_us/a30_sun"] != 14500 || v[ratchet.Best+"hw/ram_kb/a30_sun"] != 112640, "updated best/hw wrong: %v", v)

	// 6b. RAM bank: verified savings credit hw/ram_kb/bank; no-ram-bank skips credit; perf win spends bank within 118 MB cap.
	writeHWReceipt(t, `{"ok":true,"mode":"ab","head_sha":"G1","base":{"scenes":[{"scene":"a30_sun","median_ms":14.5,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":108.5,"scenes":[{"scene":"a30_sun","median_ms":14.5,"noise_ms":0.2,"peak_ram_mb":108.5}]}}`)
	writeValues(&Report{Head: "G1", NoRAMBank: true})
	v = readValues()
	errIf(t, v[hwRAMBankKey] != 0 || v[ratchet.Best+"hw/ram_kb/a30_sun"] != 111104, "no-ram-bank should rebase best without banking: %v", v)

	writeHWReceipt(t, `{"ok":true,"mode":"ab","head_sha":"G1","base":{"scenes":[{"scene":"a30_sun","median_ms":14.5,"noise_ms":0.2,"peak_ram_mb":108.5}]},"head":{"peak_ram_mb":106.5,"scenes":[{"scene":"a30_sun","median_ms":14.5,"noise_ms":0.2,"peak_ram_mb":106.5}]}}`)
	writeValues(&Report{Head: "G1"})
	v = readValues()
	errIf(t, v[hwRAMBankKey] != 2048 || v[ratchet.Best+"hw/ram_kb/a30_sun"] != 109056, "RAM savings should credit bank (2048 KB): %v", v)

	// Perf win spending 1.25 MB (1280 KB) from bank passes when bank >= 1280 KB, fails when bank is empty, and never overrides 118 MB cap.
	ramTrade := hwReceipt{
		OK: true, Mode: "ab", HeadSHA: "G1",
		Base: &hwBuild{Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 14.5, NoiseMS: 0.2, PeakRAMMB: 106.5}}},
		Head: &hwBuild{PeakRAMMB: 107.75, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 13.0, NoiseMS: 0.2, PeakRAMMB: 107.75}}},
	}
	errIf(t, hwParetoWin(&ramTrade, "G1", nil) != "", "RAM growth without bank must fail")
	errIf(t, hwParetoWin(&ramTrade, "G1", v) != "hw-frame(-1.50ms)", "perf win spending RAM bank should pass, got %q", hwParetoWin(&ramTrade, "G1", v))
	noPerfGrow := ramTrade
	noPerfGrow.Head = &hwBuild{PeakRAMMB: 107.75, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 14.5, NoiseMS: 0.2, PeakRAMMB: 107.75}}}
	errIf(t, hwParetoWin(&noPerfGrow, "G1", v) != "", "RAM growth without perf win must fail even with bank")
	writeHWReceipt(t, `{"ok":true,"mode":"ab","head_sha":"G1","base":{"scenes":[{"scene":"a30_sun","median_ms":14.5,"noise_ms":0.2,"peak_ram_mb":106.5}]},"head":{"peak_ram_mb":107.75,"scenes":[{"scene":"a30_sun","median_ms":13.0,"noise_ms":0.2,"peak_ram_mb":107.75}]}}`)
	writeValues(&Report{Head: "G1"})
	v = readValues()
	errIf(t, v[hwRAMBankKey] != 768 || v[ratchet.Best+"hw/ram_kb/a30_sun"] != 110336, "spending RAM bank should debit 1280 KB and rebase best: %v", v)

	// Page-accurate 16 KB RAM band: +32 KB regression fails without bank; -32 KB saving credits bank.
	smallReg := hwReceipt{
		OK: true, Mode: "ab", HeadSHA: "G1",
		Base: &hwBuild{Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 14.5, NoiseMS: 0.2, PeakRAMMB: 107.75}}},
		Head: &hwBuild{PeakRAMMB: 107.75 + 32.0/1024, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 13.0, NoiseMS: 0.2, PeakRAMMB: 107.75 + 32.0/1024}}},
	}
	errIf(t, hwParetoWin(&smallReg, "G1", nil) != "", "+32 KB RAM regression without bank must fail 16 KB band")
	writeHWReceipt(t, `{"ok":true,"mode":"ab","head_sha":"G1","base":{"scenes":[{"scene":"a30_sun","median_ms":14.5,"noise_ms":0.2,"peak_ram_mb":107.75}]},"head":{"peak_ram_mb":107.71875,"scenes":[{"scene":"a30_sun","median_ms":14.5,"noise_ms":0.2,"peak_ram_mb":107.71875}]}}`)
	writeValues(&Report{Head: "G1"})
	v = readValues()
	errIf(t, v[hwRAMBankKey] != 800 || v[ratchet.Best+"hw/ram_kb/a30_sun"] != 110304, "32 KB saving should credit bank (768+32=800 KB): %v", v)

	// no-ram-bank parses from owner comment.
	_, appr := parseOwnerComments([]ghComment{{Login: repoOwner, Body: "no-ram-bank", CreatedAt: time.Now()}}, "1153")
	errIf(t, !strings.Contains(string(appr), "no-ram-bank"), "no-ram-bank should parse from owner comment: %q", string(appr))

	// 7. #1103: GPU time Pareto win & regression, plus tooling A/B receipt domain check.
	gpuWin := hwReceipt{
		OK: true, Mode: "ab", HeadSHA: "G1",
		Base: &hwBuild{Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.0, GPUMS: 12.0, GPUNoiseMS: 0.2, NoiseMS: 0.2, PeakRAMMB: 110.0}}},
		Head: &hwBuild{PeakRAMMB: 110.0, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.0, GPUMS: 10.5, GPUNoiseMS: 0.2, NoiseMS: 0.2, PeakRAMMB: 110.0}}},
	}
	errIf(t, hwParetoWin(&gpuWin, "G1", nil) != "hw-gpu(-1.50ms)", "expected hw-gpu(-1.50ms), got %q", hwParetoWin(&gpuWin, "G1", nil))
	gpuReg := gpuWin
	gpuReg.Head = &hwBuild{PeakRAMMB: 110.0, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 14.5, GPUMS: 13.0, GPUNoiseMS: 0.2, NoiseMS: 0.2, PeakRAMMB: 110.0}}}
	errIf(t, hwParetoWin(&gpuReg, "G1", nil) != "", "gpu regression must cancel Pareto win")
	gpuFrameReg := gpuWin
	gpuFrameReg.Head = &hwBuild{PeakRAMMB: 110.0, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.8, GPUMS: 10.5, GPUNoiseMS: 0.2, NoiseMS: 0.2, PeakRAMMB: 110.0}}}
	errIf(t, hwParetoWin(&gpuFrameReg, "G1", nil) != "", "frame regression must cancel GPU Pareto win")
	gpuMissingHead := gpuWin
	gpuMissingHead.Head = &hwBuild{PeakRAMMB: 110.0, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 14.5, GPUMS: 0, NoiseMS: 0.2, PeakRAMMB: 110.0}}}
	errIf(t, hwParetoWin(&gpuMissingHead, "G1", nil) != "", "one-sided missing gpu_ms must veto frame win")
	gpuHighNoiseReg := gpuWin
	gpuHighNoiseReg.Head = &hwBuild{PeakRAMMB: 110.0, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 14.5, GPUMS: 14.5, GPUNoiseMS: 5.0, NoiseMS: 0.2, PeakRAMMB: 110.0}}}
	errIf(t, hwParetoWin(&gpuHighNoiseReg, "G1", nil) != "", "huge gpu_noise_ms must not license +2.5ms GPU regression")
	gpuSubBar := gpuWin
	gpuSubBar.Head = &hwBuild{PeakRAMMB: 110.0, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.0, GPUMS: 11.505, GPUNoiseMS: 0.1, NoiseMS: 0.1, PeakRAMMB: 110.0}}}
	errIf(t, hwParetoWin(&gpuSubBar, "G1", nil) != "", "0.495ms GPU delta below 0.50ms bar must not win")
	gpuAtBar := gpuWin
	gpuAtBar.Head = &hwBuild{PeakRAMMB: 110.0, Scenes: []hwScene{{Scene: "a30_sun", MedianMS: 16.0, GPUMS: 11.50, GPUNoiseMS: 0.1, NoiseMS: 0.1, PeakRAMMB: 110.0}}}
	errIf(t, hwParetoWin(&gpuAtBar, "G1", nil) != "hw-gpu(-0.50ms)", "0.50ms GPU delta should win, got %q", hwParetoWin(&gpuAtBar, "G1", nil))

	wantH := toolArgvHash("h7_gate", "gate", "--merge")
	tr := toolReceipt{OK: true, Mode: "ab", Tool: "h7", BaseSHA: "B1", HeadSHA: "G1", Workload: "h7_gate", ArgvHash: wantH, ExitMatch: true, Samples: 5, BaseCPUMS: 100, HeadCPUMS: 87.5, BaseRSSKB: 8192, HeadRSSKB: 8192, DeltaCPUMS: -12.5, NoiseCPUMS: 2.0, DeltaRSSKB: 0, NoiseRSSKB: 100}
	errIf(t, toolParetoWin(&tr, "h7", "B1", "G1", "h7_gate", wantH) != "tool-cpu(-12.5ms)", "expected tool-cpu win, got %q", toolParetoWin(&tr, "h7", "B1", "G1", "h7_gate", wantH))
	trMem := tr
	trMem.HeadCPUMS, trMem.DeltaCPUMS = 100, 0
	trMem.HeadRSSKB, trMem.DeltaRSSKB = 7168, -1024
	errIf(t, toolParetoWin(&trMem, "h7", "B1", "G1", "h7_gate", wantH) != "tool-mem(-1024KB)", "expected tool-mem win, got %q", toolParetoWin(&trMem, "h7", "B1", "G1", "h7_gate", wantH))
	trBadExit := tr
	trBadExit.ExitMatch = false
	trWrongTool := tr
	trWrongTool.Tool = "xbx"
	trNoArgv := tr
	trNoArgv.ArgvHash = ""
	trWrongArgv := tr
	trWrongArgv.ArgvHash = "deadbeef"
	trNoWork := tr
	trNoWork.Workload = ""
	trWrongWork := tr
	trWrongWork.Workload = "trivial"
	trBadBase := tr
	trBadBase.BaseSHA = "OLD0"
	trStale := tr
	trStale.HeadSHA = "OLD1"
	trSmall := tr
	trSmall.DeltaCPUMS = -2.0
	trNonPareto := tr
	trNonPareto.DeltaRSSKB = 1
	trUnmeasuredRSS := tr
	trUnmeasuredRSS.BaseRSSKB, trUnmeasuredRSS.HeadRSSKB = 0, 0
	trUnmeasuredCPU := tr
	trUnmeasuredCPU.BaseCPUMS, trUnmeasuredCPU.HeadCPUMS = 0, 0
	for _, bad := range []toolReceipt{trBadExit, trWrongTool, trNoArgv, trWrongArgv, trNoWork, trWrongWork, trBadBase, trStale, trSmall, trNonPareto, trUnmeasuredRSS, trUnmeasuredCPU} {
		errIf(t, toolParetoWin(&bad, "h7", "B1", "G1", "h7_gate", wantH) != "", "invalid/non-Pareto tool receipt must be rejected: %+v", bad)
	}
}

func TestParseDiffCFuncs(t *testing.T) {
	t.Parallel()
	diff := strings.Join([]string{
		"diff --git a/src/asm/61_stats.asm b/src/asm/61_stats.asm",
		"+++ b/src/asm/61_stats.asm",
		"@@ -10,0 +11,2 @@ asm_label:",
		"+nop",
		"diff --git a/src/occ.c b/src/occ.c",
		"+++ b/src/occ.c",
		"@@ -40,2 +40,4 @@ static void render_pass(u32 flags)",
		"+    if (flags) draw_it();",
		"@@ -90,0 +92,4 @@ static void render_pass(u32 flags)",
		"+static u32 __attribute__((noinline)) new_helper(u32 x) {",
		"+    return x + 1;",
		"+}",
		"+extern void ignored_decl(void);",
	}, "\n")
	got := parseDiffCFuncs(diff)
	if strings.Join(got, ",") != "new_helper,render_pass" {
		t.Fatalf("parseDiffCFuncs = %v, want [new_helper render_pass]", got)
	}
}

func TestMergeHWCoverageGate(t *testing.T) {
	origGH, origCF := ghOwnerComments, changedCFuncs
	ghOwnerComments = func(context.Context, string, string) ([]ghComment, error) { return nil, nil }
	t.Cleanup(func() { ghOwnerComments, changedCFuncs = origGH, origCF })

	const basePass = `{"ok":true,"head_sha":"G1","mode":"ab","base":{"scenes":[{"scene":"a30_sun","median_ms":16.0,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":110.01,"scenes":[{"scene":"a30_sun","median_ms":16.0,"noise_ms":0.2,"peak_ram_mb":110.01}]}`

	// 1. All changed C funcs present in hit_funcs -> PASS.
	t.Run("all hit", func(t *testing.T) {
		changedCFuncs = func(context.Context, string, string, string) []string { return []string{"fn_a", "fn_b"} }
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, basePass+`,"hit_funcs":["fn_a","fn_b"]}`)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	// 2. Changed C func missing from hit_funcs -> REFUSED with actionable xbx bench --cover-funcs message.
	t.Run("missing changed func", func(t *testing.T) {
		changedCFuncs = func(context.Context, string, string, string) []string { return []string{"fn_a", "fn_b"} }
		m, calls, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, basePass+`,"hit_funcs":["fn_a"]}`)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") ||
			!strings.Contains(out.String(), "fn_b") || !strings.Contains(out.String(), "--cover-funcs fn_b") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	// 3. Receipt reports missed_funcs -> REFUSED with missed func name.
	t.Run("missed_funcs reported", func(t *testing.T) {
		changedCFuncs = func(context.Context, string, string, string) []string { return []string{"fn_a"} }
		m, calls, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, basePass+`,"hit_funcs":["fn_a"],"missed_funcs":["fn_cold"]}`)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") ||
			!strings.Contains(out.String(), "fn_cold") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	// 4. No changed C funcs (pure asm/recipe change) -> PASS even without hit_funcs.
	t.Run("no changed C funcs", func(t *testing.T) {
		changedCFuncs = func(context.Context, string, string, string) []string { return nil }
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, basePass+`}`)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	// 5. Owner hw-waive overrides missing coverage -> PASS.
	t.Run("hw-waive override", func(t *testing.T) {
		changedCFuncs = func(context.Context, string, string, string) []string { return []string{"fn_a"} }
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, basePass+`,"missed_funcs":["fn_a"]}`)
		os.WriteFile(filepath.Join(stateDir(), "owner.tsv"), []byte("hw-waive #875\n"), 0o644)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	// 6. Owner cover-waive overrides missing coverage -> PASS (but never waives 118 MB hard RAM cap).
	t.Run("cover-waive override", func(t *testing.T) {
		changedCFuncs = func(context.Context, string, string, string) []string { return []string{"fn_a"} }
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, true)
		writeHWReceipt(t, basePass+`,"missed_funcs":["fn_a"]}`)
		os.WriteFile(filepath.Join(stateDir(), "owner.tsv"), []byte("cover-waive #875\n"), 0o644)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	// 7. Stamp with empty ChangedFuncs (e.g. only H7BOOT or comments changed) -> PASS without hitting changedCFuncs.
	t.Run("empty stamp changed_funcs", func(t *testing.T) {
		changedCFuncs = func(context.Context, string, string, string) []string { return []string{"boot_main", "decision"} }
		m, _, out := fakeMerge(t, okReviewJSON)
		empty := []string{}
		b, _ := json.Marshal(&Report{Verdict: VPass, Base: defaultBase, Merge: true, Head: "G1", BaseSHA: "M1", MergeBase: "B1",
			ReleaseChanged: true, ChangedFuncs: &empty, Ratchet: &ratchet.Report{Verdict: "PASS", States: map[string]int{"on": 2}}})
		os.MkdirAll(filepath.Dir(stampPath(m.root+"/wt/875", "G1")), 0o755)
		os.WriteFile(stampPath(m.root+"/wt/875", "G1"), b, 0o644)
		writeHWReceipt(t, basePass+`}`)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})
}

func TestFilterCaveFuncs(t *testing.T) {
	nm := strings.Join([]string{
		"003d0010 T render_pass",
		"003d0100 t new_helper.isra.0",
		"003d0200 t clone_fn.constprop.1",
		"003d0300 t part_fn.part.2",
		"003d0400 T dv_hit_fire",
		"003d0500 D g_data",
		"003d0600 B g_bss",
		"00400000 T boot_main",
		"00400100 t uibake_font",
	}, "\n")
	in := []string{"boot_main", "clone_fn", "decision", "dv_hit_fire", "float", "g_bss", "g_data", "new_helper", "part_fn", "render_pass", "templates", "uibake_font"}
	a := &artifacts{Nm: []byte(nm), VA: 0x3d0000, CaveRS: 0x30000}
	got := filterCaveFuncs(in, a)
	if strings.Join(got, ",") != "clone_fn,new_helper,part_fn,render_pass" {
		t.Fatalf("filterCaveFuncs = %v, want [clone_fn new_helper part_fn render_pass]", got)
	}
	// Empty result is a non-nil slice so JSON marshals as [] rather than null.
	empty := filterCaveFuncs([]string{"boot_main", "decision", "float", "templates"}, a)
	if empty == nil || len(empty) != 0 {
		t.Fatalf("empty filterCaveFuncs = %#v, want non-nil empty slice", empty)
	}
}

func TestWriteValuesBank(t *testing.T) {
	root := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(root, "state"))
	os.MkdirAll(stateDir(), 0o755)
	os.WriteFile(filepath.Join(stateDir(), "values.tsv"),
		[]byte("xbe/release/bytes/bank\t1500\noxos/kernel/bytes/bank\t200\n"), 0o644)
	// Earn adds to the balance; spend deducts it, landing on a kept 0 row when spent exactly.
	writeValues(&Report{Ratchet: &ratchet.Report{Rows: []ratchet.Result{
		{Key: "xbe/release/bytes", Bank: 500, Verdict: "PASS", Measured: true},
		{Key: "oxos/kernel/bytes", Bank: -200, Verdict: "PASS", Measured: true},
		{Key: "tools/code", Bank: 0, Verdict: "PASS", Measured: true},
	}}})
	v := readValues()
	_, hasCodeBank := v["tools/code/bank"]
	errIf(t, v["xbe/release/bytes/bank"] != 2000 || v["oxos/kernel/bytes/bank"] != 0 || hasCodeBank,
		"bank balances wrong: %v", v)
}

func TestMergeKernelTSVReceiptGate(t *testing.T) {
	origGH, origK := ghOwnerComments, kernelTSVChanged
	ghOwnerComments = func(context.Context, string, string) ([]ghComment, error) { return nil, nil }
	kernelTSVChanged = func(context.Context, string, string, string) bool { return true }
	t.Cleanup(func() { ghOwnerComments, kernelTSVChanged = origGH, origK })

	// 1. kernel.tsv pin update with missing receipt -> REFUSED even when ReleaseChanged is false.
	t.Run("missing receipt", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, false)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "missing/unreadable hardware receipt") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	// 2. kernel.tsv pin update with passing receipt -> merges cleanly.
	t.Run("passing receipt", func(t *testing.T) {
		m, _, out := fakeMerge(t, okReviewJSON)
		writeReleaseStamp(t, m, false)
		writeHWReceipt(t, `{"ok":true,"head_sha":"G1","mode":"ab","base":{"scenes":[{"scene":"a30_sun","median_ms":16.0,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":110.01,"scenes":[{"scene":"a30_sun","median_ms":16.1,"noise_ms":0.2,"peak_ram_mb":110.01}]}}`)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})
}

func TestOxosSummary(t *testing.T) {
	t.Parallel()
	raw := strings.Join([]string{
		"compiled 42 kernel+module sources, 5 asm",
		"layout OK: kept 184320 bytes (45 pages)",
		"kernel linked",
		"oxoskrnl.flat.exe 212480 bytes sha256 deadbeef",
	}, "\n")
	got := oxosSummary(raw)
	for _, want := range []string{"kept 184320 bytes (45 pages)", "oxoskrnl.flat.exe 212480 bytes sha256 deadbeef"} {
		errIf(t, !strings.Contains(got, want), "oxosSummary missing %q in %q", want, got)
	}
	errIf(t, strings.Contains(got, "compiled 42"), "unexpected noise in %q", got)
}

func TestOxosKernelGate(t *testing.T) {
	origBuild := runOxosBuild
	t.Cleanup(func() { runOxosBuild = origBuild })
	ctx := context.Background()

	// Helper: create a tiny git repo with base and HEAD commits.
	makeRepo := func(t *testing.T, relPath string) string {
		t.Helper()
		dir := t.TempDir()
		run := func(args ...string) {
			if _, err := mergeRun(ctx, dir, "git", args...); err != nil {
				t.Fatalf("git %v: %v", args, err)
			}
		}
		run("init", "-q")
		run("config", "user.email", "t@local")
		run("config", "user.name", "t")
		os.MkdirAll(filepath.Join(dir, "docs"), 0o755)
		os.WriteFile(filepath.Join(dir, "docs", "a.md"), []byte("base\n"), 0o644)
		run("add", ".")
		run("commit", "-q", "-m", "base")
		run("branch", "-f", "base")
		full := filepath.Join(dir, relPath)
		os.MkdirAll(filepath.Dir(full), 0o755)
		os.WriteFile(full, []byte("change\n"), 0o644)
		run("add", ".")
		run("commit", "-q", "-m", "head")
		return dir
	}

	// 1. Non-oxos/kernel change skips runOxosBuild and passes.
	t.Run("non-kernel skipped", func(t *testing.T) {
		called := false
		runOxosBuild = func(context.Context, string) (string, error) { called = true; return "", nil }
		out := &bytes.Buffer{}
		code := oxosKernelGate(ctx, &Ctx{Out: out}, makeRepo(t, "docs/b.md"), "base", "HEAD")
		errIf(t, code != ExitPass || called, "code=%d called=%v", code, called)
	})

	// 2. oxos/kernel change runs build and prints flat size + kept pages.
	t.Run("kernel pass prints summary", func(t *testing.T) {
		runOxosBuild = func(context.Context, string) (string, error) {
			return "layout OK: kept 184320 bytes (45 pages)\noxoskrnl.flat.exe 212480 bytes sha256 abc\n", nil
		}
		out := &bytes.Buffer{}
		code := oxosKernelGate(ctx, &Ctx{Out: out}, makeRepo(t, "oxos/kernel/src/main.cpp"), "base", "HEAD")
		errIf(t, code != ExitPass || !strings.Contains(out.String(), "oxoskrnl.flat.exe 212480 bytes") || !strings.Contains(out.String(), "45 pages"), "code=%d out=%q", code, out)
	})

	// 3. oxos/kernel build/layout failure fails gate.
	t.Run("kernel failure fails gate", func(t *testing.T) {
		runOxosBuild = func(context.Context, string) (string, error) {
			return "resident .rdata leak", context.DeadlineExceeded
		}
		out := &bytes.Buffer{}
		code := oxosKernelGate(ctx, &Ctx{Out: out}, makeRepo(t, "oxos/kernel/src/main.cpp"), "base", "HEAD")
		errIf(t, code != ExitFail || !strings.Contains(out.String(), "FAIL oxos-kernel") || !strings.Contains(out.String(), "resident .rdata leak"), "code=%d out=%q", code, out)
	})
}

func TestMergeParentAutoCloseBlockedByUnsettledDebt(t *testing.T) {
	t.Run("blocked when unsettled debt exists", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		os.MkdirAll(stateDir(), 0o755)
		os.WriteFile(filepath.Join(stateDir(), "values.tsv"), []byte("issue/866/xbe/release/bytes\t416\n"), 0o644)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
		all := strings.Join(*calls, "\n")
		errIf(t, strings.Contains(all, "gh issue close 866"), "parent #866 must NOT auto-close with unsettled debt:\n%s", all)
		errIf(t, !strings.Contains(out.String(), "issue/866/xbe/release/bytes=+416") || !strings.Contains(out.String(), "Closes #866"),
			"expected unsettled debt message, got: %s", out.String())
	})

	t.Run("allowed when only zero or other issue debt exists", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		os.MkdirAll(stateDir(), 0o755)
		os.WriteFile(filepath.Join(stateDir(), "values.tsv"), []byte("issue/866/xbe/release/bytes\t0\nissue/999/xbe/release/bytes\t416\n"), 0o644)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
		errIf(t, !strings.Contains(strings.Join(*calls, "\n"), "gh issue close 866"), "parent #866 should auto-close when own debt is 0")
	})
}

func TestMergeToolReceiptsGate(t *testing.T) {
	origGH, origCT := ghOwnerComments, changedTools
	ghOwnerComments = func(context.Context, string, string) ([]ghComment, error) { return nil, nil }
	changedTools = func(context.Context, string, string, string) []string { return []string{"h7"} }
	t.Cleanup(func() { ghOwnerComments, changedTools = origGH, origCT })

	wantH := toolArgvHash("h7_gate", "gate", "--merge")
	writeToolRec := func(t *testing.T, tool string, r toolReceipt) {
		t.Helper()
		dir := filepath.Join(stateDir(), "receipts")
		os.MkdirAll(dir, 0o755)
		b, _ := json.Marshal(r)
		os.WriteFile(filepath.Join(dir, "tool_ab_"+tool+"_G1.json"), b, 0o644)
	}
	goodRec := func() toolReceipt {
		return toolReceipt{
			OK: true, Mode: "ab", Tool: "h7", BaseSHA: "B1", HeadSHA: "G1",
			Workload: "h7_gate", ArgvHash: wantH, ExitMatch: true, Samples: 3,
			BaseCPUMS: 100, HeadCPUMS: 102, DeltaCPUMS: 2, NoiseCPUMS: 1,
			BaseRSSKB: 8192, HeadRSSKB: 8300, DeltaRSSKB: 108, NoiseRSSKB: 100,
		}
	}

	t.Run("missing receipt rejected", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "missing/unreadable ab-tool receipt") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	t.Run("stale sha rejected", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		r := goodRec()
		r.HeadSHA = "OLD1"
		writeToolRec(t, "h7", r)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "stale tool receipt") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	t.Run("invalid receipt rejected", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		r := goodRec()
		r.ExitMatch = false
		writeToolRec(t, "h7", r)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "invalid tool receipt") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	t.Run("cpu regression rejected", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		r := goodRec()
		r.HeadCPUMS, r.DeltaCPUMS = 110, 10 // > max(2*1, 5, 4% of 100 = 4) = 5ms
		writeToolRec(t, "h7", r)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "CPU regressed") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	t.Run("rss regression rejected", func(t *testing.T) {
		m, calls, out := fakeMerge(t, okReviewJSON)
		r := goodRec()
		r.HeadRSSKB, r.DeltaRSSKB = 9000, 808 // > max(2*100, 512, 4% of 8192 = 327.68) = 512KB
		writeToolRec(t, "h7", r)
		if code := m.do(context.Background()); code != ExitRefused || strings.Contains(strings.Join(*calls, "\n"), "pr merge") || !strings.Contains(out.String(), "RSS regressed") {
			t.Fatalf("code %d out %q", code, out)
		}
	})

	t.Run("clean receipt accepted", func(t *testing.T) {
		m, _, out := fakeMerge(t, okReviewJSON)
		writeToolRec(t, "h7", goodRec())
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	t.Run("tool-waive honored", func(t *testing.T) {
		m, _, out := fakeMerge(t, okReviewJSON)
		r := goodRec()
		r.HeadCPUMS, r.DeltaCPUMS = 115, 15
		writeToolRec(t, "h7", r)
		os.WriteFile(filepath.Join(stateDir(), "owner.tsv"), []byte("tool-waive #875\n"), 0o644)
		if code := m.do(context.Background()); code != ExitPass {
			t.Fatalf("code %d: %s", code, out)
		}
	})

	t.Run("per-tool tool-waive scoped to named tool and ticket", func(t *testing.T) {
		orig := changedTools
		changedTools = func(context.Context, string, string, string) []string { return []string{"h7", "xbx"} }
		t.Cleanup(func() { changedTools = orig })
		m, _, out := fakeMerge(t, okReviewJSON)
		os.MkdirAll(stateDir(), 0o755)
		os.WriteFile(filepath.Join(stateDir(), "owner.tsv"), []byte("tool-waive h7\n"), 0o644)
		if code := m.do(context.Background()); code != ExitRefused || !strings.Contains(out.String(), "tool xbx changed") {
			t.Fatalf("expected xbx still refused when only h7 waived: code=%d out=%q", code, out)
		}
		errIf(t, toolWaived([]byte("tool-waive #999\n"), "875", "h7"), "wrong ticket #999 must not waive #875")
		errIf(t, !toolWaived([]byte("tool-waive #875\n"), "875", "h7"), "matching ticket #875 should waive")
	})

	t.Run("zero-delta slice writes _slice marker and settle clears it", func(t *testing.T) {
		t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
		writeValues(&Report{Ratchet: &ratchet.Report{ParentIssue: "1206", Rows: []ratchet.Result{{Key: "xbe/release/bytes", IssueDelta: 0}}}})
		v := readValues()
		if val, ok := v["issue/1206/_slice"]; !ok || val != 0 {
			t.Fatalf("expected issue/1206/_slice=0 marker, got %v", v)
		}
		writeValues(&Report{Ratchet: &ratchet.Report{ParentIssue: "1206", IssueSettle: true}})
		if _, ok := readValues()["issue/1206/_slice"]; ok {
			t.Fatalf("expected _slice cleared on settle, got %v", readValues())
		}
	})

	t.Run("per-tool bank and best cpu/mem persisted", func(t *testing.T) {
		t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
		writeValues(&Report{Ratchet: &ratchet.Report{Rows: []ratchet.Result{
			{Key: "tools/code/h7", Bank: 150, Verdict: "PASS", Measured: true},
			{Key: "tools/code/xbx", Bank: 80, Verdict: "PASS", Measured: true},
			{Key: "tools/cpu/h7", Base: 120, Head: 105, HasBand: true, Verdict: "PASS", Measured: true},
			{Key: "tools/mem/h7", Base: 8192, Head: 7900, HasBand: true, Verdict: "PASS", Measured: true},
		}}})
		v := readValues()
		errIf(t, v["tools/code/h7/bank"] != 150 || v["tools/code/xbx/bank"] != 80 ||
			v[ratchet.Best+"tools/cpu/h7"] != 105 || v[ratchet.Best+"tools/mem/h7"] != 7900,
			"per-tool values wrong: %v", v)
	})
}

func TestChangedToolsFilter(t *testing.T) {
	ctx, dir := context.Background(), t.TempDir()
	run := func(args ...string) {
		if _, err := mergeRun(ctx, dir, "git", args...); err != nil {
			t.Fatalf("git %v: %v", args, err)
		}
	}
	run("init", "-q")
	run("config", "user.email", "t@local")
	run("config", "user.name", "t")
	write(t, dir, "tools/h7/a.go", "package main\n")
	write(t, dir, "tools/h7/a_test.go", "package main\n")
	write(t, dir, "tools/xbx/scripts/s.xbx", "wait 1\n")
	run("add", ".")
	run("commit", "-q", "-m", "base")
	run("branch", "-f", "base")
	write(t, dir, "tools/h7/a_test.go", "package main\n// test only\n")
	write(t, dir, "tools/xbx/scripts/s.xbx", "wait 2\n")
	run("add", ".")
	run("commit", "-q", "-m", "test-and-script")
	errIf(t, len(changedTools(ctx, dir, "base", "HEAD")) != 0, "tests/scripts must not trigger tool receipts: %v", changedTools(ctx, dir, "base", "HEAD"))
	write(t, dir, "tools/h7/a.go", "package main\nvar x = 1\n")
	run("add", ".")
	run("commit", "-q", "-m", "h7-go")
	got := changedTools(ctx, dir, "base", "HEAD")
	errIf(t, len(got) != 1 || got[0] != "h7", "expected [h7], got %v", got)
	// Shared tools/ratchet maps to h7.
	run("reset", "--hard", "base")
	write(t, dir, "tools/ratchet/r.go", "package ratchet\nvar y = 1\n")
	run("add", ".")
	run("commit", "-q", "-m", "ratchet-go")
	got = changedTools(ctx, dir, "base", "HEAD")
	errIf(t, len(got) != 1 || got[0] != "h7", "expected ratchet -> [h7], got %v", got)
}

func TestPrPlaytestOK_TreeCarryForward(t *testing.T) {
	now := time.Now().UTC()
	old := now.Add(-time.Hour)
	trees := map[string]string{"aaa1111": "tree_match", "bbb2222": "tree_diff"}
	treeOf := func(sha string) string { return trees[sha] }
	if !prPlaytestOK([]ghComment{{Login: repoOwner, CreatedAt: now, Body: "playtest-ok"}}, now, "ccc3333", "tree_match", treeOf) {
		t.Fatal("expected pass for comment >= since")
	}
	if !prPlaytestOK([]ghComment{{Login: repoOwner, CreatedAt: old, Body: "playtest-ok ccc3333"}}, now, "ccc3333abcdef", "tree_match", treeOf) {
		t.Fatal("expected pass for headSHA prefix match")
	}
	if !prPlaytestOK([]ghComment{{Login: repoOwner, CreatedAt: old, Body: "playtest-ok aaa1111"}}, now, "ddd4444", "tree_match", treeOf) {
		t.Fatal("expected pass for matching ^{tree}")
	}
	if prPlaytestOK([]ghComment{{Login: repoOwner, CreatedAt: old, Body: "playtest-ok bbb2222"}}, now, "ddd4444", "tree_match", treeOf) {
		t.Fatal("expected fail-closed on tree mismatch")
	}
}
