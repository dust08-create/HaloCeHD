//go:build real

package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"testing"
	"time"
)

// The real cross compiler (and, for the parity test, the Rust build binary): `go test -tags real -run RealAnalysis ./tools/h7/`.

// TestRealAnalysisObjects compiles a fixture the way the analysis objects are compiled and reads it back: equal bytes
// hash alike, a call of an extern and of a static function are edges, and a string constant keeps two functions apart.
func TestRealAnalysisObjects(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	src := `extern int foo(int);
extern int puts(const char *);
static int helper(int x) { return foo(x) * 3 + x; }
int dup_a(int x) { return helper(x + 1) ^ (x >> 3) ^ (x << 7) ^ 0x1234; }
int dup_b(int x) { return helper(x + 1) ^ (x >> 3) ^ (x << 7) ^ 0x1234; }
int dup_c(int x) { return helper(x + 1) ^ (x >> 3) ^ (x << 7) ^ 0x1235; }
int say_a(void) { return puts("alpha") + puts("alpha") + 1; }
int say_b(void) { return puts("bravo") + puts("bravo") + 1; }
`
	c, o := filepath.Join(dir, "t.c"), filepath.Join(dir, "t.o")
	if err := os.WriteFile(c, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	cc := toolCC(os.LookupEnv)
	args := append([]string{"-m32", "-march=pentium3", "-O2", "-ffreestanding", "-fno-pic", "-fno-pie", "-c", c, "-o", o}, analysisNoFold...)
	if out, err := exec.Command(cc, args...).CombinedOutput(); err != nil {
		t.Fatalf("%s: %v\n%s", cc, err, out)
	}
	b, err := os.ReadFile(o)
	if err != nil {
		t.Fatal(err)
	}
	obj, err := openElf(b)
	if err != nil {
		t.Fatal(err)
	}
	hs, err := obj.fnHashes()
	if err != nil {
		t.Fatal(err)
	}
	h := map[string]string{}
	for _, x := range hs {
		h[x[2]] = x[0]
	}
	if h["dup_a"] == "" || h["dup_a"] != h["dup_b"] || h["dup_a"] == h["dup_c"] {
		t.Errorf("dup_a == dup_b != dup_c expected: %v", h)
	}
	if h["say_a"] == h["say_b"] {
		t.Errorf("two strings must keep two functions apart: %v", h)
	}
	calls, funcs, err := obj.callsAndFuncs()
	if err != nil {
		t.Fatal(err)
	}
	var got []string
	for _, k := range calls {
		got = append(got, k.Caller+">"+k.Callee)
	}
	sort.Strings(got)
	for _, w := range []string{"dup_a>helper", "helper>foo", "say_a>puts"} {
		found := false
		for _, g := range got {
			found = found || g == w
		}
		if !found {
			t.Errorf("edge %s missing in %v", w, got)
		}
	}
	for _, f := range funcs {
		if f.Name == "helper" && f.Global {
			t.Error("helper is static")
		}
	}
}

// TestRealAnalysisOnThisTree runs the whole analysis link on this checkout and reports what it found.
func TestRealAnalysisOnThisTree(t *testing.T) {
	root := realRoot(t)
	t.Setenv("H7_CACHE", t.TempDir())
	t0 := time.Now()
	rs, err := analysisLink(context.Background(), root, true)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("analysis link of %d flavours took %s", len(rs), time.Since(t0).Round(time.Millisecond))
	for _, r := range rs {
		t.Logf("%s: %d discarded, %d compiled, %d hashed, %d calls, %d functions", r.Flavour, len(r.GC), len(r.Defs), len(r.Hash), len(r.Calls), len(r.Funcs))
		if len(r.Defs) == 0 || len(r.Hash) == 0 || len(r.Calls) == 0 {
			t.Errorf("%s: an empty list", r.Flavour)
		}
	}
}

// TestRealAnalysisParity: the lists of the Go link equal the ones of the Rust `h720-build --gc-analysis` (path in
// H7_RUST_BUILD), flavour by flavour (release; dev = --dev; playtest = --playtest): the discarded list and the compiled list
// byte for byte, the function hash lines by their groups of equal bytes (the hash values are not the same function).
func TestRealAnalysisParity(t *testing.T) {
	bin := os.Getenv("H7_RUST_BUILD")
	if bin == "" {
		t.Skip("H7_RUST_BUILD (the h720-build binary built from this tree's gate/) is not set")
	}
	root := realRoot(t)
	t.Setenv("H7_CACHE", t.TempDir())
	rs, err := analysisLink(context.Background(), root, true)
	if err != nil {
		t.Fatal(err)
	}
	groups := func(lines []string) string {
		by := map[string][]string{}
		for _, l := range lines {
			f := strings.Fields(l)
			if len(f) == 3 {
				by[f[0]+" "+f[1]] = append(by[f[0]+" "+f[1]], f[2])
			}
		}
		var out []string
		for k, v := range by {
			sort.Strings(v)
			out = append(out, k[strings.IndexByte(k, ' ')+1:]+" "+strings.Join(v, ","))
		}
		sort.Strings(out)
		return strings.Join(out, "\n")
	}
	for _, c := range []struct{ name, flag string }{{"release", ""}, {"dev", "--dev"}, {"playtest", "--playtest"}} {
		out := filepath.Join(t.TempDir(), c.name+".gc.txt")
		args := []string{"--root", root, "--gc-analysis", out}
		if c.flag != "" {
			args = append(args, c.flag)
		}
		if b, err := exec.Command(bin, args...).CombinedOutput(); err != nil {
			t.Fatalf("%s %v: %v\n%s", bin, args, err, b)
		}
		read := func(ext string) []string {
			b, err := os.ReadFile(strings.TrimSuffix(out, ".gc.txt") + "." + ext + ".txt")
			if err != nil {
				t.Fatal(err)
			}
			return strings.Fields(string(b))
		}
		gc, err := os.ReadFile(out)
		if err != nil {
			t.Fatal(err)
		}
		r := analysisByName(rs, c.name)
		if r == nil {
			t.Fatalf("no result for %s", c.name)
		}
		if strings.Join(r.GC, "\n") != strings.TrimSpace(strings.ReplaceAll(string(gc), "\r", "")) {
			t.Errorf("%s: the discarded lists differ", c.name)
		}
		if strings.Join(r.Defs, "\n") != strings.Join(read("defs"), "\n") {
			t.Errorf("%s: the compiled lists differ", c.name)
		}
		fn := func(ext string) []string {
			b, _ := os.ReadFile(strings.TrimSuffix(out, ".gc.txt") + "." + ext + ".txt")
			return strings.Split(strings.TrimSpace(strings.ReplaceAll(string(b), "\r", "")), "\n")
		}
		if groups(r.Hash) != groups(fn("fnhash")) {
			t.Errorf("%s: the groups of equal function bytes differ", c.name)
		}
		t.Logf("%s: %d discarded, %d compiled, %d hashed: equal to the Rust lists", c.name, len(r.GC), len(r.Defs), len(r.Hash))
	}
}

// TestRealAnalysisFaults clones this checkout, injects one fault per rule and runs the three checks: a dead function, a
// duplicated function, and a cross-module call that bypasses entries.toml. Each must produce its finding with a fix line,
// and the clean clone must produce none of them.
func TestRealAnalysisFaults(t *testing.T) {
	root := realRoot(t)
	t.Setenv("H7_CACHE", t.TempDir())
	ctx := context.Background()
	run := func(fault string) map[string][]Finding {
		dir := filepath.Join(t.TempDir(), "clone")
		if out, err := exec.Command("git", "clone", "-q", "--local", root, dir).CombinedOutput(); err != nil {
			t.Fatalf("clone: %v\n%s", err, out)
		}
		if fault != "" {
			f, err := os.OpenFile(filepath.Join(dir, "src", "shotfs.c"), os.O_APPEND|os.O_WRONLY, 0o644)
			if err != nil {
				t.Fatal(err)
			}
			if _, err := f.WriteString(fault); err != nil {
				t.Fatal(err)
			}
			f.Close()
		}
		e := &Env{Root: filepath.ToSlash(dir), Mode: ModeCheck}
		head, err := gitIn(ctx, dir, "rev-parse", "HEAD")
		if err != nil {
			t.Fatal(err)
		}
		e.MergeBase = strings.TrimSpace(string(head))
		got := map[string][]Finding{}
		for _, c := range []*Check{checkByID("dead"), checkByID("dupbin"), checkByID("own")} {
			fs, err := c.Run(ctx, e)
			if err != nil {
				t.Fatalf("%s: %v", c.ID, err)
			}
			got[c.ID] = fs
		}
		return got
	}
	has := func(fs []Finding, sub string) bool {
		for _, f := range fs {
			if strings.Contains(f.Msg, sub) {
				if f.Fix == "" {
					t.Errorf("%s has no fix line", f.Msg)
				}
				return true
			}
		}
		return false
	}
	clean := run("")
	for _, w := range []struct{ id, sub string }{{"dead", "zz_"}, {"dupbin", "zz_"}, {"own", "zz_"}, {"own", "gov_reset"}} {
		if has(clean[w.id], w.sub) {
			t.Errorf("clean clone: %s finds %s", w.id, w.sub)
		}
	}
	dead := run("\nu32 zz_dead_fn(u32 x) { return x * 7u + 3u; }\n")
	if !has(dead["dead"], "new key zz_dead_fn") {
		t.Errorf("a dead function is not found: %+v", dead["dead"])
	}
	dup := run("\nu32 zz_dup_a(u32 x) { return (x * 5u + 1u) ^ (x >> 3) ^ (x << 7) ^ 0x1234u; }\nu32 zz_dup_b(u32 x) { return (x * 5u + 1u) ^ (x >> 3) ^ (x << 7) ^ 0x1234u; }\n")
	if !has(dup["dupbin"], "new key dupbin zz_dup_a,zz_dup_b") {
		t.Errorf("a duplicated function is not found: %+v", dup["dupbin"])
	}
	cross := run("\nvoid gov_reset(void);\nvoid zz_cross(void) { gov_reset(); }\n")
	if !has(cross["own"], "new key call filesystem->governor:gov_reset") {
		t.Errorf("a call that bypasses entries.toml is not found: %+v", cross["own"])
	}
}

func checkByID(id string) *Check {
	for _, c := range checks {
		if c.ID == id {
			return c
		}
	}
	panic("no check " + id)
}

// TestRealAnalysisCompileErrorIsReported: a compile error in one flavour is the error reported, not "interrupted" (the
// failing flavour cancels its siblings, whose cancellation must not mask it).
func TestRealAnalysisCompileErrorIsReported(t *testing.T) {
	root := realRoot(t)
	t.Setenv("H7_CACHE", t.TempDir())
	dir := filepath.Join(t.TempDir(), "clone")
	if out, err := exec.Command("git", "clone", "-q", "--local", root, dir).CombinedOutput(); err != nil {
		t.Fatalf("clone: %v\n%s", err, out)
	}
	f, err := os.OpenFile(filepath.Join(dir, "src", "shotfs.c"), os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		t.Fatal(err)
	}
	f.WriteString("\n#ifdef PLAYTEST\n#error boom_752\n#endif\n")
	f.Close()
	_, err = analysisLink(context.Background(), filepath.ToSlash(dir), true)
	if err == nil || !strings.Contains(err.Error(), "boom_752") || strings.Contains(err.Error(), "interrupted") {
		t.Fatalf("want the compile error, got: %v", err)
	}
}
