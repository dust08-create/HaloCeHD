package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"halo720/tools/ratchet"
)

// #1222 wiring tests: Parent slices on main, hw/bank settlement, per-tool banks, multi-receipt union, dead-PID gate.lock.

func hwRcpt(head string, base, headSc []hwScene) hwReceipt {
	return hwReceipt{OK: true, Mode: "ab", HeadSHA: head, Base: &hwBuild{Scenes: base}, Head: &hwBuild{Scenes: headSc}}
}

func hwOne(name string, frame, cpu, ram float64) hwScene {
	return hwScene{Scene: name, MedianMS: frame, CPUMS: cpu, PeakRAMMB: ram}
}

func TestParentSliceWhy(t *testing.T) {
	for _, c := range []struct {
		msg  string
		bad  bool
		want string
	}{
		{"feat: s1\n\nParent: #1222", true, "task/1222-*"},
		{"feat: s1\n\nPart of: #77", true, "Parent: #77"},
		{"close\n\nParent: #1222\nCloses #1222", false, ""},
		{"close\n\nParent: #1222\nFixes #1222", false, ""},
		{"close\n\nPart of: #1222\nResolves #1222", false, ""},
		{"close\n\nParent: #1222\nCloses #5", true, "#1222"}, // closing another issue does not settle this parent
		{"fix\n\nCloses #1222", false, ""},
		{"no issue at all", false, ""},
	} {
		got := parentSliceWhy(c.msg)
		if (got != "") != c.bad || !strings.Contains(got, c.want) {
			t.Errorf("%q: got %q", c.msg, got)
		}
		if c.bad && !strings.Contains(got, "must target the issue integration branch") || c.bad && !strings.Contains(got, "only settled Closes #N PRs merge into main") {
			t.Errorf("%q: message %q", c.msg, got)
		}
	}
	for _, b := range []string{"origin/main", "main", "refs/heads/main"} {
		errIf(t, !isMainBase(b), "%s is main", b)
	}
	errIf(t, isMainBase("origin/task/1222-integration"), "an integration branch is not main")
}

// h7 merge refuses an intermediate slice before it gates or merges anything (exit 2), and still merges a settling PR.
func TestMergeRefusesParentSliceOnMain(t *testing.T) {
	m, calls, out := fakeMerge(t, okReviewJSON)
	run := m.run
	msg := "slice\n\nParent: #1222"
	m.run = func(ctx context.Context, d, n string, a ...string) (string, error) {
		if n == "git" && len(a) > 1 && a[0] == "log" && a[1] == "--format=%B" {
			return msg, nil
		}
		return run(ctx, d, n, a...)
	}
	code := m.do(context.Background())
	all := strings.Join(*calls, "\n")
	errIf(t, code != ExitRefused || strings.Contains(all, "pr merge") || !strings.Contains(out.String(), "must target the issue integration branch (task/1222-*), not main"),
		"code %d out %q", code, out)

	m, calls, out = fakeMerge(t, okReviewJSON)
	run = m.run
	msg = "settle\n\nParent: #1222\nCloses #1222"
	m.run = func(ctx context.Context, d, n string, a ...string) (string, error) {
		if n == "git" && len(a) > 1 && a[0] == "log" && a[1] == "--format=%B" {
			return msg, nil
		}
		return run(ctx, d, n, a...)
	}
	if code := m.do(context.Background()); code != ExitPass {
		t.Fatalf("a settling Closes #N PR must merge: code %d %s", code, out)
	}
}

// bankRepo is a repository with a base commit, a `work` branch and one commit of docs, with a state dir; targets keeps the ratchet quiet.
func bankRepo(t *testing.T, msg string, base, work map[string]string) *Env {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(dir, "state"))
	gitFx(t, dir, "init", "-q", "-b", "main")
	write(t, dir, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntargets/rows\trows\tcap\t20\t-\tnone\treport\tx\n")
	write(t, dir, termsFile, "halo\n")
	for p, s := range base {
		write(t, dir, p, s)
	}
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	write(t, dir, "docs/note.md", "work\n")
	for p, s := range work {
		write(t, dir, p, s)
	}
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", msg)
	e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if err != nil {
		t.Fatal(err)
	}
	return e
}

func writeStateFile(t *testing.T, rel, body string) {
	t.Helper()
	p := filepath.Join(stateDir(), rel)
	os.MkdirAll(filepath.Dir(p), 0o755)
	if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

func jsonOf(t *testing.T, v any) string {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

func TestHWBankSettlement(t *testing.T) {
	r := func(cpuB, cpuH, ramB, ramH float64) []hwReceipt {
		return []hwReceipt{hwRcpt("H", []hwScene{hwOne("a", 16, cpuB, ramB)}, []hwScene{hwOne("a", 16, cpuH, ramH)})}
	}
	for _, c := range []struct {
		name         string
		rs           []hwReceipt
		bank         int64
		bug, waived  bool
		verdict      string
		newBank, sht int64
	}{
		{"cpu win earns", r(10, 8, 100, 100), 0, false, false, "PASS", 500, 0},
		{"ram exchanges for cpu", r(10, 10.5, 100, 99), 0, false, false, "PASS", 50, 0},
		{"shortfall draws the bank down", r(10, 11, 100, 100), 600, false, false, "PASS", 200, 0},
		{"shortfall without bank fails closed", r(10, 11, 100, 100), 0, false, false, "FAIL", 0, 400},
		{"bug fix owes no fee", r(10, 10, 100, 100), 0, true, false, "PASS", 0, 0},
		{"bug fix cannot grow", r(10, 11, 100, 100), 0, true, false, "FAIL", 0, 300},
		{"waiver passes a shortfall without drawing", r(10, 11, 100, 100), 0, false, true, "PASS", 0, 0},
		{"inside the jitter band earns nothing and still owes the fee", r(10, 10.05, 100, 100), 0, false, false, "FAIL", 0, 100},
		{"118 MB is allowed", r(10, 10, 118, 118), 0, true, false, "PASS", 0, 0},
		{"over 118 MB fails whatever the win", r(10, 5, 100, 119), 0, false, false, "FAIL", 0, 0},
		{"over 118 MB is never waived", r(10, 5, 100, 119), 600, false, true, "FAIL", 600, 0},
		{"the bank is capped at two steps", r(10, 2, 100, 100), 600, false, false, "PASS", 600, 0},
	} {
		got := judgeHWBank(c.rs, c.bank, c.bug, c.waived)
		if got.Result.Verdict != c.verdict || got.Result.NewBank != c.newBank || got.Result.ShortfallPts != c.sht {
			t.Errorf("%s: %s (want %s bank=%d shortfall=%d)", c.name, got.Result.Line(), c.verdict, c.newBank, c.sht)
		}
	}
	// A stall (frame time up past the guard band) fails even when CPU wins, unless the owner waived.
	stall := []hwReceipt{hwRcpt("H", []hwScene{hwOne("a", 16, 10, 100)}, []hwScene{hwOne("a", 17, 5, 100)})}
	errIf(t, judgeHWBank(stall, 0, false, false).Result.Verdict != "FAIL", "stall must fail")
	errIf(t, judgeHWBank(stall, 0, false, true).Result.Verdict != "PASS", "stall is waivable")
	// No A/B scenes at all: fail closed.
	errIf(t, judgeHWBank(nil, 0, false, false).Result.Verdict != "FAIL", "no scenes must fail closed")
}

func TestHWBankMemPressureWinner(t *testing.T) {
	mk := func(cpuB, cpuH, ramB, ramH float64, press bool) []hwReceipt {
		rc := hwRcpt("H", []hwScene{hwOne("a", 16, cpuB, ramB)}, []hwScene{hwOne("a", 16, cpuH, ramH)})
		rc.RAMOK = true
		rc.MemPressure = press
		return []hwReceipt{rc}
	}
	// 1. Normal only -> exact normNetPts, Source empty
	g1 := judgeHWBankWithPressure(mk(10, 10, 100, 100, false), nil, 0, false, false)
	errIf(t, g1.Source != "" || g1.Result.NetPts != 0, "norm only: %+v", g1)
	// 2. Pressure elastic RAM win (+2 MB = +600) beats perf cost (-0.5 ms = -150 -> +450 net > 0)
	g2 := judgeHWBankWithPressure(mk(10, 10, 100, 100, false), mk(10, 10.5, 100, 98, true), 0, false, false)
	errIf(t, g2.Source != "mem_pressure" || g2.Result.Verdict != "PASS" || g2.Result.NetPts != 450 || len(g2.Scenes) != 1, "press win: %+v", g2)
	// 3. Self-balancing: perf hit (-2 ms = -600) outweighs RAM win (+1 MB = +300 -> -300 < 0) -> picks normal
	g3 := judgeHWBankWithPressure(mk(10, 10, 100, 100, false), mk(10, 12, 100, 99, true), 100, false, false)
	errIf(t, g3.Source != "" || g3.Result.NetPts != 0, "self-balance: %+v", g3)
	// 4. Stalled normal cannot be rescued by pressure
	stallNorm := []hwReceipt{hwRcpt("H", []hwScene{hwOne("a", 16, 10, 100)}, []hwScene{hwOne("a", 17, 10, 100)})}
	g4 := judgeHWBankWithPressure(stallNorm, mk(10, 10, 100, 95, true), 0, false, false)
	errIf(t, g4.Result.Verdict != "FAIL" || g4.Source != "", "stalled normal must fail: %+v", g4)
	// 5. Missing normal cannot be rescued by pressure
	g5 := judgeHWBankWithPressure(nil, mk(10, 10, 100, 95, true), 0, false, false)
	errIf(t, g5.Result.Verdict != "FAIL" || g5.Source != "", "nil normal must fail: %+v", g5)
	// 6. Stalled pressure is ignored even if NetPts higher
	stallPress := []hwReceipt{hwRcpt("H", []hwScene{hwOne("a", 16, 10, 100)}, []hwScene{hwOne("a", 17, 10, 95)})}
	stallPress[0].MemPressure = true
	g6 := judgeHWBankWithPressure(mk(10, 10, 100, 100, false), stallPress, 100, false, false)
	errIf(t, g6.Source != "" || g6.Result.NetPts != 0, "stalled pressure ignored: %+v", g6)
}

func TestHWBankScenesUnionAcrossReceipts(t *testing.T) {
	r1 := hwRcpt("H", []hwScene{hwOne("a", 16, 10, 100), hwOne("only_base", 16, 10, 100)}, []hwScene{hwOne("a", 16, 8, 100)})
	r2 := hwRcpt("H",
		[]hwScene{hwOne("a", 16, 10, 100), hwOne("b", 20, 12, 90), {Scene: "c", MedianMS: 10, GPUMS: 5, PeakRAMMB: 80}},
		[]hwScene{hwOne("a", 16, 1, 100), hwOne("b", 20, 11, 90), {Scene: "c", MedianMS: 10, GPUMS: 0, PeakRAMMB: 80}})
	got := hwBankScenes([]hwReceipt{r1, r2, {OK: true}}) // a receipt without scenes contributes none
	if len(got) != 3 || got[0].Scene != "a" || got[1].Scene != "b" || got[2].Scene != "c" {
		t.Fatalf("union: %+v", got)
	}
	errIf(t, got[0].HeadCPUUs != 8000 || got[0].BaseCPUUs != 10000, "first receipt wins a scene both name: %+v", got[0])
	errIf(t, got[1].BaseCPUUs != 12000 || got[1].HeadCPUUs != 11000 || got[1].BaseRAMKB != 90*1024, "scene b from the second receipt: %+v", got[1])
	errIf(t, got[2].BaseGPUUs != 0 || got[2].HeadGPUUs != 0 || got[2].HeadRAMKB != 80*1024, "a metric one side lacks is zero on both: %+v", got[2])
}

// The gate path: receipts of the head, the bank in values.tsv, the waiver in owner.tsv, and the findings that come out.
func TestBudgetHWBankGate(t *testing.T) {
	cpu := func(b, h, ram float64) hwReceipt {
		return hwRcpt("", []hwScene{hwOne("a30_sun", 16, b, 100)}, []hwScene{hwOne("a30_sun", 16, h, ram)})
	}
	eFeat := bankRepo(t, "feat: x\n\nCloses #1222", nil, nil)
	eBug := bankRepo(t, "fix: x\n\nKind: bug\nCloses #1222", nil, nil)
	for _, c := range []struct {
		name    string
		r       hwReceipt
		bank    string
		owner   string
		bug     string
		verdict string
		newBank int64
	}{
		{"win earns", cpu(10, 8, 100), "", "", "feat: x\n\nCloses #1222", VPass, 500},
		{"shortfall with bank", cpu(10, 11, 100), "hw/bank\t600\n", "", "feat: x\n\nCloses #1222", VPass, 200},
		{"shortfall without bank", cpu(10, 11, 100), "", "", "feat: x\n\nCloses #1222", VFail, 0},
		{"owner hw-waive", cpu(10, 11, 100), "", "hw-waive\n", "feat: x\n\nCloses #1222", VPass, 0},
		{"bug fix pays no fee", cpu(10, 10, 100), "", "", "fix: x\n\nKind: bug\nCloses #1222", VPass, 0},
		{"118 MB cap is not waivable", cpu(10, 5, 119), "hw/bank\t600\n", "hw-waive\n", "feat: x\n\nCloses #1222", VFail, 600},
	} {
		t.Run(c.name, func(t *testing.T) {
			t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
			e := eFeat
			if strings.Contains(c.bug, "Kind: bug") {
				e = eBug
			}
			c.r.HeadSHA = e.Head
			writeStateFile(t, "receipts/"+short(e.Head)+".json", jsonOf(t, c.r))
			if c.bank != "" {
				writeStateFile(t, "values.tsv", c.bank)
			}
			if c.owner != "" {
				writeStateFile(t, "owner.tsv", c.owner)
			}
			rep := &Report{ReleaseChanged: true}
			addBudget(context.Background(), e, rep)
			if rep.HWBank == nil || len(rep.Checks) == 0 {
				t.Fatalf("no hw/bank judgement: %+v", rep.Checks)
			}
			row := rep.Checks[0]
			if row.Verdict != c.verdict || rep.HWBank.Result.NewBank != c.newBank || hasRule(row.Findings, "budget/hw-bank") != (c.verdict == VFail) {
				t.Errorf("verdict %s bank %d: %s / %+v", row.Verdict, rep.HWBank.Result.NewBank, rep.HWBank.Result.Line(), row.Findings)
			}
			line := strings.Join(row.Info, "\n") + row.Findings0Msg()
			errIf(t, !strings.Contains(line, "hw/bank "+rep.HWBank.Result.Verdict), "the bank line is reported: %q", line)
		})
	}

	t.Run("receipt missing is only pending before merge", func(t *testing.T) {
		t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
		rep := &Report{ReleaseChanged: true, Merge: true}
		addBudget(context.Background(), eFeat, rep)
		errIf(t, rep.HWBank != nil || !strings.Contains(strings.Join(rep.Checks[0].Info, "\n"), "hw/bank pending"), "%+v", rep.Checks)
	})
	t.Run("release unchanged: not judged", func(t *testing.T) {
		t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
		rep := &Report{}
		addBudget(context.Background(), eFeat, rep)
		errIf(t, rep.HWBank != nil, "no console change, no console bank")
	})
	t.Run("stale or head-only receipts count for nothing", func(t *testing.T) {
		t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
		stale := cpu(10, 8, 100)
		stale.HeadSHA = "deadbeef"
		writeStateFile(t, "receipts/"+short(eFeat.Head)+".json", jsonOf(t, stale))
		rep := &Report{ReleaseChanged: true}
		addBudget(context.Background(), eFeat, rep)
		errIf(t, rep.HWBank != nil, "a stale receipt must not settle a bank")
	})
}

// Findings0Msg is the first finding's message, for a report line that is in a failure rather than in Info.
func (c CheckResult) Findings0Msg() string {
	if len(c.Findings) > 0 {
		return c.Findings[0].Msg
	}
	return ""
}

// Several HW-Receipt: trailers: scenes unite; a receipt committed with the head may name the commit it measured when only receipts changed since.
func TestHWBankReceiptTrailersUnionScenes(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(dir, "state"))
	gitFx(t, dir, "init", "-q", "-b", "main")
	write(t, dir, "src/x.c", "int x;\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	write(t, dir, "src/x.c", "int x = 1;\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "code")
	measured, _ := mergeRun(ctx, dir, "git", "rev-parse", "HEAD")
	r2 := hwRcpt(measured, []hwScene{hwOne("b", 20, 12, 90)}, []hwScene{hwOne("b", 20, 11, 90)})
	r3 := hwRcpt(measured, []hwScene{hwOne("c", 20, 12, 90)}, []hwScene{hwOne("c", 20, 11, 90)})
	write(t, dir, "receipts/r2.json", jsonOf(t, r2))
	write(t, dir, "receipts/r3.json", jsonOf(t, r3))
	msg := "receipts\n\nCloses #1222\nHW-Receipt: receipts/r2.json\nHW-Receipt: receipts/r3.json\nHW-Receipt: receipts/r2.json\nHW-Receipt: ../escape.json"
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", msg)
	e, _, err := prepare(ctx, dir, "main", ModeGate, realClock{})
	if err != nil {
		t.Fatal(err)
	}
	r1 := hwRcpt(e.Head, []hwScene{hwOne("a", 16, 10, 100)}, []hwScene{hwOne("a", 16, 8, 100)})
	writeStateFile(t, "receipts/"+short(e.Head)+".json", jsonOf(t, r1))
	rs := hwBankReceipts(ctx, e, e.Head, msg)
	if sc := hwBankScenes(rs); len(rs) != 3 || len(sc) != 3 || sc[0].Scene != "a" || sc[1].Scene != "b" || sc[2].Scene != "c" {
		t.Fatalf("receipts %d scenes %+v", len(rs), sc)
	}

	// Code changes after the measured commit: the committed receipts are stale; the head's own receipt still counts.
	write(t, dir, "src/x.c", "int x = 2;\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "later code")
	e2, _, err := prepare(ctx, dir, "main", ModeGate, realClock{})
	if err != nil {
		t.Fatal(err)
	}
	rs = hwBankReceipts(ctx, e2, e2.Head, msg)
	errIf(t, len(rs) != 0, "stale trailer receipts must not count: %d", len(rs))
	errIf(t, hwReceiptOnlyAfter(ctx, e2, "nothex!", e2.Head, nil) || hwReceiptOnlyAfter(ctx, e2, "", e2.Head, nil), "a bad sha is never an ancestor")
}

func TestWriteValuesPersistsBanks(t *testing.T) {
	t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
	sc := []ratchet.HWSceneSample{{Scene: "a30_sun", BaseCPUUs: 10000, HeadCPUUs: 8000, BaseGPUUs: 6000, HeadGPUUs: 5000, BaseRAMKB: 102400, HeadRAMKB: 101376, BaseFrameUs: 16000, HeadFrameUs: 15500}}
	writeStateFile(t, "values.tsv", "best/hw/cpu_us/a30_sun\t7000\nhw/ram_kb/bank\t50\n")
	writeValues(&Report{Head: "G1",
		HWBank:    &HWBankStamp{Scenes: sc, Result: ratchet.JudgeHWBank(ratchet.HWBankInput{Scenes: sc})},
		ToolBanks: []ratchet.ToolBankResult{{Tool: "xbx", Key: "tools/bank/xbx", Verdict: "PASS", NewBank: 150}, {Tool: "h7", Key: "tools/bank/h7", Verdict: "FAIL", NewBank: 999}}})
	v := readValues()
	want := map[string]int64{
		"tools/bank/xbx":         150,
		"best/hw/cpu_us/a30_sun": 7000, // a lower mark already there is never raised
		"best/hw/gpu_us/a30_sun": 5000, "best/hw/ram_kb/a30_sun": 101376, "best/hw/frame_us/a30_sun": 15500,
		"hw/ram_kb/bank": 50, // the retired RAM bank is left alone when the unified bank settles
	}
	for k, n := range want {
		if got, ok := v[k]; !ok || got != n {
			t.Errorf("%s = %d (%v), want %d", k, got, ok, n)
		}
	}
	if hb := v[ratchet.HWBankKey]; hb <= 0 || hb != ratchet.JudgeHWBank(ratchet.HWBankInput{Scenes: sc}).NewBank {
		t.Errorf("hw/bank = %d", hb)
	}
	if _, ok := v["tools/bank/h7"]; ok {
		t.Error("a bank that did not PASS must never land")
	}

	// A failed console bank leaves hw/bank alone.
	writeValues(&Report{Head: "G1", HWBank: &HWBankStamp{Scenes: sc, Result: ratchet.HWBankResult{Verdict: "FAIL", NewBank: 0}}})
	errIf(t, readValues()[ratchet.HWBankKey] != v[ratchet.HWBankKey], "FAIL must not write hw/bank")
}

func TestToolBankIsolationPerExecutable(t *testing.T) {
	t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
	base := map[string]int64{"tools/code/h7": 10000, "tools/code/ratchet": 2000, "tools/code/xbx": 10000, "tools/code/re": 1000,
		"tools/bank/h7": 600, "tools/bank/xbx": 0}
	head := map[string]int64{"tools/code/h7": 10000, "tools/code/ratchet": 1800, "tools/code/xbx": 10300, "tools/code/re": 1000}
	h := toolArgvHash("h7_gate", "gate", "--merge")
	writeStateFile(t, "receipts/tool_ab_h7_H1.json", `{"ok":true,"mode":"ab","tool":"h7","base_sha":"B1","head_sha":"H1","workload":"h7_gate","argv_hash":"`+h+
		`","exit_match":true,"samples":3,"base_cpu_ms":1000,"head_cpu_ms":900,"base_rss_kb":10000,"head_rss_kb":10000,"delta_cpu_ms":-100,"noise_cpu_ms":1,"delta_rss_kb":0,"noise_rss_kb":10}`)

	res := judgeToolBanks([]string{"ratchet", "h7", "xbx", "re", "hooks"}, head, base, nil, "B1", "H1", false)
	by := map[string]ratchet.ToolBankResult{}
	for _, r := range res {
		by[r.Tool] = r
	}
	if len(res) != 3 || by["h7"].Key != "tools/bank/h7" || by["xbx"].Key == "" || by["re"].Key == "" {
		t.Fatalf("one result per touched executable (ratchet is h7's, hooks has no bank): %+v", res)
	}
	// ratchet shrank by 1% of (h7+ratchet), CPU is 10% down (past the band): h7 earns.
	errIf(t, by["h7"].Verdict != "PASS" || by["h7"].CodePts <= 0 || by["h7"].CPUPts != 1000 || by["h7"].RSSPts != 0, "h7: %s", by["h7"].Line())
	// xbx grew 3% with an empty bank of its own: it fails, h7's 600 is not borrowed.
	errIf(t, by["xbx"].Verdict != "FAIL" || by["xbx"].ShortfallPts <= 0 || by["xbx"].NewBank != 0, "xbx: %s", by["xbx"].Line())
	errIf(t, by["re"].Verdict == "FAIL" && by["re"].CodePts != 0, "re: %s", by["re"].Line())

	// Waiving xbx passes only xbx, and only by name: a bare or foreign waiver is no waiver.
	for _, appr := range []string{"tool-waive\n", "tool-waive h7\n", "tool-waive #1222\n"} {
		errIf(t, toolWaivedStrict([]byte(appr), "xbx"), "%q must not waive xbx", appr)
	}
	errIf(t, !toolWaivedStrict([]byte("hw-waive\nTool-Waive XBX\n"), "xbx"), "tool-waive xbx waives xbx")
	res = judgeToolBanks([]string{"xbx"}, head, base, []byte("tool-waive xbx\n"), "B1", "H1", false)
	errIf(t, len(res) != 1 || res[0].Verdict != "PASS" || res[0].Fee != 0, "waived xbx: %+v", res)

	// A bug fix owes no fee but may not grow either; a stale receipt (other head) leaves CPU/RSS out of the judgement.
	res = judgeToolBanks([]string{"h7"}, head, base, nil, "B1", "OTHER", true)
	errIf(t, len(res) != 1 || res[0].CPUPts != 0 || res[0].Fee != 0, "no valid receipt: code only, no fee for a bug: %+v", res)
}

// The same through addBudget: tools/bank/<tool> findings, with the receipt and the owner's strict waiver.
func TestBudgetToolBanksGate(t *testing.T) {
	pad := "var pad = []int{" + strings.Repeat("0,", 250) + "}\n"
	base := map[string]string{"tools/h7/a.go": "package h7\n" + pad, "tools/xbx/b.go": "package xbx\n" + pad}
	work := map[string]string{"tools/h7/a.go": "package h7\n" + pad + "var h7grew = 1\n", "tools/xbx/b.go": "package xbx\n" + pad + "var xbxgrew = 1\n"}
	h := toolArgvHash("h7_gate", "gate", "--merge")
	e := bankRepo(t, "feat: x\n\nCloses #1222", base, work)
	for _, c := range []struct {
		name, owner string
		xbxVerdict  string
	}{{"xbx grew, no waiver", "", "FAIL"}, {"bare tool-waive does not help", "tool-waive\n", "FAIL"}, {"tool-waive xbx", "tool-waive xbx\n", "PASS"}} {
		t.Run(c.name, func(t *testing.T) {
			t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
			writeStateFile(t, "receipts/tool_ab_h7_"+short(e.Head)+".json", `{"ok":true,"mode":"ab","tool":"h7","base_sha":"`+e.MergeBase+`","head_sha":"`+e.Head+`","workload":"h7_gate","argv_hash":"`+h+
				`","exit_match":true,"samples":3,"base_cpu_ms":1000,"head_cpu_ms":800,"base_rss_kb":10000,"head_rss_kb":10000,"delta_cpu_ms":-200,"noise_cpu_ms":1,"delta_rss_kb":0,"noise_rss_kb":10}`)
			if c.owner != "" {
				writeStateFile(t, "owner.tsv", c.owner)
			}
			rep := &Report{}
			addBudget(context.Background(), e, rep)
			by := map[string]ratchet.ToolBankResult{}
			for _, r := range rep.ToolBanks {
				by[r.Tool] = r
			}
			if by["h7"].Verdict != "PASS" || by["xbx"].Verdict != c.xbxVerdict {
				t.Fatalf("h7 %s | xbx %s", by["h7"].Line(), by["xbx"].Line())
			}
			row := rep.Checks[0]
			errIf(t, hasRule(row.Findings, "budget/tool-bank") != (c.xbxVerdict == "FAIL") || row.Verdict != map[string]string{"FAIL": VFail, "PASS": VPass}[c.xbxVerdict],
				"findings %+v verdict %s", row.Findings, row.Verdict)
			errIf(t, !strings.Contains(strings.Join(row.Info, "\n"), "tools/bank/h7"), "the h7 bank line is reported: %v", row.Info)
		})
	}
}

// Legacy issue/<N>/* ledgers still settle when the closing PR arrives (#1206/#1053/#1171 rows stay valid).
func TestLegacyIssueLedgerStillSettles(t *testing.T) {
	t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
	writeStateFile(t, "values.tsv", "issue/1206/tools/code/x\t-7\nissue/1206/_slice\t0\ntools/code/x/bank\t0\n")
	writeValues(&Report{Head: "G1", Ratchet: &ratchet.Report{ParentIssue: "1206", IssueSettle: true}})
	for k := range readValues() {
		errIf(t, strings.HasPrefix(k, "issue/1206/"), "settled ledger row %s must clear", k)
	}
	// A slice on an integration branch (not main) still accumulates.
	writeValues(&Report{Head: "G2", Ratchet: &ratchet.Report{ParentIssue: "1207", Rows: []ratchet.Result{{Key: "tools/code/x", IssueDelta: -3}}}})
	errIf(t, readValues()["issue/1207/tools/code/x"] != -3, "slice ledger: %v", readValues())
}

func TestGateLockReclaimsDeadPID(t *testing.T) {
	lock := filepath.Join(t.TempDir(), "gate.lock")
	t.Setenv("H7_GATE_LOCK", lock)
	t.Setenv("H7_GATE_LOCKED", "")
	orig := pidAlive
	t.Cleanup(func() { pidAlive = orig })

	os.MkdirAll(lock, 0o755)
	os.WriteFile(filepath.Join(lock, "owner"), []byte("h7 check, pid 4242424, worktree wt/1222, since 21:00:00\n"), 0o644)
	pidAlive = func(pid int) bool { return pid != 4242424 }
	var errw bytes.Buffer
	done := make(chan func(), 1)
	go func() { done <- acquireGateLock(&errw, "gate") }()
	var rel func()
	select {
	case rel = <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("a lock of a dead pid must be reclaimed, not waited for")
	}
	who, _ := os.ReadFile(filepath.Join(lock, "owner"))
	errIf(t, !strings.Contains(errw.String(), "pid 4242424) is gone; reclaiming") || !strings.Contains(string(who), "h7 gate, pid "+strconv.Itoa(os.Getpid())),
		"message %q owner %q", errw.String(), who)
	rel()
	_, err := os.Stat(lock)
	errIf(t, err == nil, "release removes the lock")
}

func TestGateLockKeepsLivePID(t *testing.T) {
	lock := filepath.Join(t.TempDir(), "gate.lock")
	t.Setenv("H7_GATE_LOCK", lock)
	t.Setenv("H7_GATE_LOCKED", "")
	orig := pidAlive
	t.Cleanup(func() { pidAlive = orig })
	os.MkdirAll(lock, 0o755)
	os.WriteFile(filepath.Join(lock, "owner"), []byte("h7 check, pid 4242424, worktree wt/1222, since 21:00:00\n"), 0o644)
	pidAlive = func(int) bool { return true }
	var errw bytes.Buffer
	got := make(chan func(), 1)
	go func() { got <- acquireGateLock(&errw, "gate") }()
	select {
	case <-got:
		t.Fatal("a live holder's lock must not be taken")
	case <-time.After(400 * time.Millisecond):
	}
	os.RemoveAll(lock) // the holder finishes: the waiter gets in
	(<-got)()

	// An owner file that is not written yet (or has no pid) is never taken for dead.
	os.MkdirAll(lock, 0o755)
	errIf(t, lockHolderPID(lock) != 0, "no owner file: pid 0")
	os.WriteFile(filepath.Join(lock, "owner"), []byte("who knows\n"), 0o644)
	errIf(t, lockHolderPID(lock) != 0, "no pid: 0")
}

func TestPidAliveReal(t *testing.T) {
	errIf(t, !pidAliveOS(os.Getpid()), "this process is alive")
	cmd := exec.Command("cmd", "/c", "exit", "0")
	if err := cmd.Run(); err != nil {
		t.Skip(err)
	}
	errIf(t, pidAliveOS(cmd.Process.Pid), "a finished child is gone")
}
