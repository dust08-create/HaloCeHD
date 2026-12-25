package main

import (
	"bytes"
	"context"
	"encoding/json"
	"flag"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestParseIntermixedStopsAtDoubleDash(t *testing.T) {
	fs := flag.NewFlagSet("ab-tool", flag.ContinueOnError)
	tool := fs.String("tool", "", "")
	pos, err := parseIntermixed(fs, []string{"--tool", "h7", "--", "gate", "--merge"})
	if err != nil {
		t.Fatalf("parseIntermixed failed: %v", err)
	}
	if *tool != "h7" || len(pos) != 2 || pos[0] != "gate" || pos[1] != "--merge" {
		t.Fatalf("got tool=%q pos=%v", *tool, pos)
	}
}

func TestToolABStatsAndInterleaving(t *testing.T) {
	var order []string
	run := func(_ context.Context, bin string, _ []string) (abSample, error) {
		order = append(order, bin)
		if bin == "A" {
			return abSample{exit: 0, cpuMS: 100, rssKB: 8192}, nil
		}
		return abSample{exit: 0, cpuMS: 80, rssKB: 7168}, nil
	}
	r, err := runToolAB(context.Background(), "h7", "A", "B", "h7_gate", "aaaa1111", "bbbb2222", 3, []string{"gate", "--merge"}, run)
	if err != nil {
		t.Fatalf("runToolAB: %v", err)
	}
	wantOrder := []string{"A", "B", "B", "A", "A", "B"}
	if len(order) != len(wantOrder) {
		t.Fatalf("order len=%d want %d", len(order), len(wantOrder))
	}
	for i := range wantOrder {
		if order[i] != wantOrder[i] {
			t.Fatalf("order[%d]=%q want %q (full=%v)", i, order[i], wantOrder[i], order)
		}
	}
	if !r.OK || !r.ExitMatch || r.Tool != "h7" || r.DeltaCPUMS != -20 || r.DeltaRSSKB != -1024 || r.ArgvHash == "" {
		t.Fatalf("unexpected receipt: %+v", r)
	}
}

func TestToolABExitMismatchFails(t *testing.T) {
	run := func(_ context.Context, bin string, _ []string) (abSample, error) {
		if bin == "A" {
			return abSample{exit: 0, cpuMS: 50, rssKB: 4096}, nil
		}
		return abSample{exit: 1, cpuMS: 40, rssKB: 3072}, nil
	}
	var out, errw bytes.Buffer
	tmp := filepath.Join(t.TempDir(), "r.json")
	code := runABToolCmd(&Ctx{Out: &out, Err: &errw}, "h7", "A", "B", "w", "aaaa1111", "bbbb2222", tmp, 3, nil, run)
	if code != ExitFail {
		t.Fatalf("exit=%d want %d (err=%s)", code, ExitFail, errw.String())
	}
	b, err := os.ReadFile(tmp)
	if err != nil {
		t.Fatalf("read receipt: %v", err)
	}
	var r toolReceipt
	if err := json.Unmarshal(b, &r); err != nil || r.OK || r.ExitMatch {
		t.Fatalf("expected failed exit_match receipt, got %+v err=%v", r, err)
	}
}

func TestToolABUnmeasuredRSSFailsClosed(t *testing.T) {
	run := func(_ context.Context, bin string, _ []string) (abSample, error) {
		if bin == "A" {
			return abSample{exit: 0, cpuMS: 100, rssKB: 0}, nil
		}
		return abSample{exit: 0, cpuMS: 60, rssKB: 0}, nil
	}
	var out, errw bytes.Buffer
	tmp := filepath.Join(t.TempDir(), "r.json")
	code := runABToolCmd(&Ctx{Out: &out, Err: &errw}, "h7", "A", "B", "h7_gate", "aaaa1111", "bbbb2222", tmp, 3, []string{"gate", "--merge"}, run)
	if code != ExitFail || !strings.Contains(out.String(), "rss=UNMEASURED") {
		t.Fatalf("expected ExitFail with rss=UNMEASURED, got code=%d out=%q err=%q", code, out.String(), errw.String())
	}
}

func TestToolABUnmeasuredCPUFailsClosed(t *testing.T) {
	run := func(_ context.Context, bin string, _ []string) (abSample, error) {
		if bin == "A" {
			return abSample{exit: 0, cpuMS: 20, rssKB: 8192}, nil
		}
		return abSample{exit: 0, cpuMS: 0, rssKB: 8192}, nil
	}
	var out, errw bytes.Buffer
	tmp := filepath.Join(t.TempDir(), "r.json")
	code := runABToolCmd(&Ctx{Out: &out, Err: &errw}, "h7", "A", "B", "h7_gate", "aaaa1111", "bbbb2222", tmp, 3, []string{"gate", "--merge"}, run)
	if code != ExitFail || !strings.Contains(out.String(), "cpu=UNMEASURED") {
		t.Fatalf("expected ExitFail with cpu=UNMEASURED, got code=%d out=%q err=%q", code, out.String(), errw.String())
	}
}

func TestToolABRefusesNonCanonicalDefaultReceipt(t *testing.T) {
	var out, errw bytes.Buffer
	run := func(_ context.Context, _ string, _ []string) (abSample, error) {
		return abSample{cpuMS: 10, rssKB: 4096}, nil
	}
	code := runABToolCmd(&Ctx{Out: &out, Err: &errw}, "h7", "A", "B", "trivial", "aaaa1111", "bbbb2222", "", 3, []string{"help"}, run)
	if code != ExitRefused || !strings.Contains(errw.String(), "non-canonical") {
		t.Fatalf("expected ExitRefused on non-canonical default receipt, got code=%d err=%q", code, errw.String())
	}
}

func TestMeasureToolABPerExecutableIsolation(t *testing.T) {
	tmp := t.TempDir()
	t.Setenv("H7_STATE", tmp)
	dir := filepath.Join(tmp, "receipts")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	wantH := toolArgvHash("h7_gate", "gate", "--merge")
	rec := toolReceipt{
		OK: true, Mode: "ab", Tool: "h7", BaseSHA: "aaaa1111", HeadSHA: "bbbb2222",
		Workload: "h7_gate", ArgvHash: wantH, ExitMatch: true, Samples: 3,
		BaseCPUMS: 120.4, HeadCPUMS: 95.6, DeltaCPUMS: -24.8,
		BaseRSSKB: 10240, HeadRSSKB: 9000, DeltaRSSKB: -1240,
	}
	b, _ := json.Marshal(rec)
	if err := os.WriteFile(filepath.Join(dir, "tool_ab_h7_bbbb2222.json"), b, 0o644); err != nil {
		t.Fatal(err)
	}
	// A receipt whose internal tool field mismatches its filename must be ignored.
	bad := rec
	bad.Tool = "h7"
	b2, _ := json.Marshal(bad)
	if err := os.WriteFile(filepath.Join(dir, "tool_ab_xbx_bbbb2222.json"), b2, 0o644); err != nil {
		t.Fatal(err)
	}
	// A receipt with a non-canonical workload/argv_hash must be ignored (fail closed).
	wrongWL := rec
	wrongWL.Tool = "xbepack"
	wrongWL.Workload = "trivial"
	wrongWL.ArgvHash = "deadbeef"
	b3, _ := json.Marshal(wrongWL)
	if err := os.WriteFile(filepath.Join(dir, "tool_ab_xbepack_bbbb2222.json"), b3, 0o644); err != nil {
		t.Fatal(err)
	}
	// A receipt with zero RSS must populate neither tools/cpu/<tool> nor tools/mem/<tool>.
	zeroRSS := rec
	zeroRSS.Tool = "oxosbuild"
	zeroRSS.Workload = "oxosbuild_clib"
	zeroRSS.ArgvHash = toolArgvHash("oxosbuild_clib", "clib", "-src", ".")
	zeroRSS.BaseRSSKB, zeroRSS.HeadRSSKB, zeroRSS.DeltaRSSKB = 0, 0, 0
	b4, _ := json.Marshal(zeroRSS)
	if err := os.WriteFile(filepath.Join(dir, "tool_ab_oxosbuild_bbbb2222.json"), b4, 0o644); err != nil {
		t.Fatal(err)
	}

	m := &vals{
		head:  map[string]int64{"tools/code/h7": 100, "tools/code/xbx": 100, "tools/code/xbepack": 100, "tools/code/oxosbuild": 100},
		base:  map[string]int64{"tools/code/h7": 100, "tools/code/xbx": 100, "tools/code/xbepack": 100, "tools/code/oxosbuild": 100},
		added: map[string]int64{},
	}
	if err := measureToolAB(context.Background(), &Env{MergeBase: "aaaa1111", Head: "bbbb2222"}, m); err != nil {
		t.Fatal(err)
	}
	if m.base["tools/cpu/h7"] != 120 || m.head["tools/cpu/h7"] != 96 || m.base["tools/mem/h7"] != 10240 || m.head["tools/mem/h7"] != 9000 {
		t.Fatalf("unexpected h7 vals: base=%v head=%v", m.base, m.head)
	}
	if _, ok := m.head["tools/cpu/xbx"]; ok {
		t.Fatalf("mismatched tool field must not populate tools/cpu/xbx")
	}
	if _, ok := m.head["tools/cpu/xbepack"]; ok {
		t.Fatalf("non-canonical workload/argv receipt must not populate tools/cpu/xbepack")
	}
	if _, ok := m.head["tools/cpu/oxosbuild"]; ok {
		t.Fatalf("zero-RSS receipt must not populate tools/cpu/oxosbuild")
	}
	if _, ok := m.head["xbe/release/bytes"]; ok {
		t.Fatalf("tooling receipt must never touch console rows")
	}

	// Mismatched base SHA must be ignored (fail closed).
	m2 := &vals{head: map[string]int64{"tools/code/h7": 100}, base: map[string]int64{"tools/code/h7": 100}, added: map[string]int64{}}
	if err := measureToolAB(context.Background(), &Env{MergeBase: "cccc3333", Head: "bbbb2222"}, m2); err != nil {
		t.Fatal(err)
	}
	if _, ok := m2.head["tools/cpu/h7"]; ok {
		t.Fatalf("mismatched base_sha should be ignored, got head=%v", m2.head)
	}
}
