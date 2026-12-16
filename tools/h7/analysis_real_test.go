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
	errIf(t, h["dup_a"] == "" || h["dup_a"] != h["dup_b"] || h["dup_a"] == h["dup_c"], "dup_a == dup_b != dup_c expected: %v", h)
	errIf(t, h["say_a"] == h["say_b"], "two strings must keep two functions apart: %v", h)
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
		errIf(t, !found, "edge %s missing in %v", w, got)
	}
	for _, f := range funcs {
		errIf(t, f.Name == "helper" && f.Global, "helper is static")
	}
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
	fatalIf(t, err == nil || !strings.Contains(err.Error(), "boom_752") || strings.Contains(err.Error(), "interrupted"), "want the compile error, got: %v", err)
}
