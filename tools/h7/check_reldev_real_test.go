//go:build real

package main

import (
	"context"
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"testing"
	"time"
)

// The real compiler, nasm and the stock xbe (base/, local only): `go test -tags real -run Reldev ./tools/h7/`.
// reldev on this checkout, as committed or dirty (a dirty tree builds uncached).

func realEnv(t *testing.T) *Env {
	t.Helper()
	root := realRoot(t)
	mode := ModeGate
	if out, err := gitIn(context.Background(), root, "status", "--porcelain", "--untracked-files=no"); err != nil || len(out) > 0 {
		mode = ModeCheck
	}
	return &Env{Root: root, Mode: mode}
}

func TestRealReldevOnThisTree(t *testing.T) {
	t.Parallel()
	e := realEnv(t)
	t0 := time.Now()
	o, err := reldevRun(context.Background(), e)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("reldev took %s", time.Since(t0).Round(time.Millisecond))
	for _, l := range o.info {
		t.Log(l)
	}
	for _, f := range o.findings {
		t.Errorf("%s:%d %s", f.File, f.Line, f.Msg)
	}
	if os.Getenv("H7_REL_PRINT") != "" {
		t.Log("printed")
	}
}

// TestRealReldevParity is the parity table of #750: the Go rule and git:archive/gate-pre-h7:gate/crates/checks/src/reldev.rs (built from main,
// path in H7_RUST_GATE) read the same release image, map, stock image and dev maps, clean and with two faults (a dev
// symbol in the release map; a kernel import beyond stock). The finding sets of the two rules must be equal. The Rust
// check's calibration findings (floors of the five-flavour old gate, the residue pin) are not part of the rule and
// are listed, not compared. The Go side also runs without the Rust binary: the faults must FAIL.
func TestRealReldevParity(t *testing.T) {
	e := realEnv(t)
	ctx := context.Background()
	t.Setenv("H7_CACHE", os.Getenv("H7_CACHE"))
	set, err := func() (*reldevSet, error) {
		tr, err := treeOf(ctx, e)
		if err != nil {
			return nil, err
		}
		return reldevDerive(ctx, tr, e.Root, toolCC(os.LookupEnv))
	}()
	if err != nil {
		t.Fatal(err)
	}
	built, err := reldevBuild(ctx, e)
	if err != nil {
		t.Fatal(err)
	}
	stock, err := os.ReadFile(stockXBEPath(e.Root))
	if err != nil {
		t.Fatal(err)
	}
	base := reldevIn{set: set, stock: stock, minC: reldevMinSeenC, minAsm: reldevMinSeenAsm}
	for _, b := range built {
		if b.dev {
			base.devMaps = append(base.devMaps, b.m)
		} else {
			base.relMap, base.xbe = b.m, b.xbe
		}
	}
	// a dev name the dev maps hold: the leak to inject
	var leak string
	for n := range set.C {
		if reldevMapNames(base.devMaps[len(base.devMaps)-1])[n] && (leak == "" || n < leak) {
			leak = n
		}
	}
	if leak == "" {
		t.Fatal("no derived dev name in the dev map")
	}
	// a kernel import beyond stock: the first thunk word becomes an ordinal that stock lacks
	patched := append([]byte(nil), base.xbe...)
	stockImp, _ := reldevImports(stock)
	var extra uint32
	for extra = 1; stockImp[extra]; extra++ {
	}
	off := reldevThunkOffset(t, patched)
	binary.LittleEndian.PutUint32(patched[off:], 0x80000000|extra)
	cases := []struct {
		name         string
		relMap       string
		xbe          []byte
		wantLeak     []string
		wantImports  []string
		wantFindings int
	}{
		{"main", base.relMap, base.xbe, nil, nil, 0},
		{"leak", base.relMap + "00401000  " + leak + "\n", base.xbe, []string{leak}, nil, 1},
		{"import", base.relMap, patched, nil, []string{"ordinal " + strconv.Itoa(int(extra))}, 1},
	}
	rust := os.Getenv("H7_RUST_GATE")
	dir := t.TempDir()
	for _, c := range cases {
		in := base
		in.relMap, in.xbe = c.relMap, c.xbe
		o := reldevJudge(in)
		var goLeak, goImp []string
		for _, f := range o.findings {
			switch {
			case strings.HasPrefix(f.Msg, "dev symbol "):
				goLeak = append(goLeak, strings.Fields(f.Msg)[2])
			case strings.HasPrefix(f.Msg, "kernel import ordinal "):
				goImp = append(goImp, "ordinal "+strings.Fields(f.Msg)[3])
			case strings.HasPrefix(f.Msg, "ordinal "):
				goImp = append(goImp, "stale "+strings.Fields(f.Msg)[1])
			default:
				t.Errorf("%s: unexpected Go finding %q", c.name, f.Msg)
			}
		}
		sort.Strings(goLeak)
		sort.Strings(goImp)
		if len(o.findings) != c.wantFindings || strings.Join(goLeak, " ") != strings.Join(c.wantLeak, " ") || strings.Join(goImp, " ") != strings.Join(c.wantImports, " ") {
			t.Errorf("%s: Go leaks %v imports %v findings %d", c.name, goLeak, goImp, len(o.findings))
		}
		line := fmt.Sprintf("parity %-7s Go: %d finding(s) leaks=%v imports=%v", c.name, len(o.findings), goLeak, goImp)
		if rust == "" {
			t.Log(line + " (no H7_RUST_GATE: Rust side not run)")
			continue
		}
		x, m, s := filepath.Join(dir, c.name+".xbe"), filepath.Join(dir, c.name+".map"), filepath.Join(dir, "stock.xbe")
		os.WriteFile(x, c.xbe, 0o644)
		os.WriteFile(m, []byte(c.relMap), 0o644)
		os.WriteFile(s, stock, 0o644)
		args := []string{"check", "reldev", "--xbe", x, "--stock", s, "--map", m, "--root", e.Root}
		for i, dm := range base.devMaps {
			p := filepath.Join(dir, fmt.Sprintf("dev%d.map", i))
			os.WriteFile(p, []byte(dm), 0o644)
			args = append(args, "--dev-map", p)
		}
		so, _, _ := runCmd(ctx, e.Root, nil, rust, args...)
		var rLeak, rImp, other []string
		for _, l := range strings.Split(string(so), "\n") {
			l = strings.TrimSpace(l)
			switch {
			case strings.HasPrefix(l, "dev symbol "):
				rLeak = append(rLeak, strings.Fields(l)[2])
			case strings.HasPrefix(l, "kernel import ordinal "):
				rImp = append(rImp, "ordinal "+strings.Fields(l)[3])
			case strings.HasPrefix(l, "tests/rel_kernel_allow.txt: ordinal "):
				rImp = append(rImp, "stale "+strings.Fields(l)[2])
			case l != "" && !strings.HasPrefix(l, "reldev:") && !strings.HasPrefix(l, "info:"):
				other = append(other, l[:min(len(l), 90)])
			}
		}
		sort.Strings(rLeak)
		sort.Strings(rImp)
		t.Logf("%s | Rust: leaks=%v imports=%v; calibration findings not compared: %d", line, rLeak, rImp, len(other))
		if strings.Join(rLeak, " ") != strings.Join(goLeak, " ") || strings.Join(rImp, " ") != strings.Join(goImp, " ") {
			t.Errorf("%s: finding sets differ: Go %v %v, Rust %v %v\n%s", c.name, goLeak, goImp, rLeak, rImp, so)
		}
	}
}

// reldevThunkOffset is the file offset of the first word of the kernel thunk table of an XBE.
func reldevThunkOffset(t *testing.T, d []byte) int {
	t.Helper()
	u := func(o int) uint32 { return binary.LittleEndian.Uint32(d[o:]) }
	base, nsec, shdr, thunk := u(0x104), int(u(0x11C)), u(0x120), u(0x158)
	sh := int(shdr - base)
	for _, key := range []uint32{0x5B6D40B6, 0xEFB1F152} {
		va := thunk ^ key
		for i := 0; i < nsec; i++ {
			sva, vs, raw := u(sh+56*i+4), u(sh+56*i+8), u(sh+56*i+12)
			if va >= sva && va-sva < vs {
				return int(raw) + int(va-sva)
			}
		}
	}
	t.Fatal("thunk table not found")
	return 0
}

// TestRealReldevDerivedSet compares the derived C dev set with the Rust scanner's (`gate check reldev --dump FILE` over
// every C file of src, combined the way dev_symbols does): what only one side finds is listed. Needs H7_RUST_GATE.
func TestRealReldevDerivedSet(t *testing.T) {
	t.Parallel()
	rust := os.Getenv("H7_RUST_GATE")
	if rust == "" {
		t.Skip("no H7_RUST_GATE")
	}
	e := realEnv(t)
	ctx := context.Background()
	tr, err := treeOf(ctx, e)
	if err != nil {
		t.Fatal(err)
	}
	set, err := reldevDerive(ctx, tr, e.Root, toolCC(os.LookupEnv))
	if err != nil {
		t.Fatal(err)
	}
	dev, live := map[string]bool{}, map[string]bool{}
	for _, p := range tr.Under("src", ".c", ".h") {
		if strings.HasPrefix(p, "src/gen/") {
			continue
		}
		so, _, _ := runCmd(ctx, e.Root, nil, rust, "check", "reldev", "--dump", p)
		for _, l := range strings.Split(string(so), "\n") {
			f := strings.Fields(l)
			if len(f) != 2 || !strings.HasPrefix(f[1], "OCC_") {
				continue
			}
			if f[0] == "dev" || f[0] == "both" {
				dev[f[1]] = true
			}
			if f[0] == "live" || f[0] == "both" {
				live[f[1]] = true
			}
		}
	}
	var onlyRust, onlyGo []string
	nr := 0
	for n := range dev {
		if live[n] {
			continue
		}
		nr++
		if _, ok := set.C[n]; !ok {
			onlyRust = append(onlyRust, n)
		}
	}
	for n := range set.C {
		if !dev[n] || live[n] {
			onlyGo = append(onlyGo, n)
		}
	}
	sort.Strings(onlyRust)
	sort.Strings(onlyGo)
	t.Logf("derived C dev set: Rust %d, Go %d; only Rust %d: %v; only Go %d: %.40v", nr, len(set.C), len(onlyRust), onlyRust[:min(len(onlyRust), 40)], len(onlyGo), onlyGo)
}

// The views over a fixture tree with the real gcc -E: a dev-only definition behind TELEM, one made by a macro (which the
// Rust scanner could not see), a name defined in a dev region and in a live one, and a dev folder's file.
func TestRealReldevDeriveFixture(t *testing.T) {
	t.Parallel()
	cc := allocCC(t)
	tr, root := allocFixture(t, func(f map[string]string) {
		f["src/occ.c"] = "typedef unsigned int u32;\n#define MK(n) u32 n(void) { return 1u; }\nu32 live_g;\nvoid shared(void) { }\n" +
			"#ifdef TELEM\nu32 dev_var;\nMK(dev_macro)\nvoid twice(void) { }\n#else\nvoid twice(void) { }\n#endif\n" +
			"#ifdef PLAYTEST\nstatic u32 pt_static;\n#endif\n#include \"dev/dv_mem.c\"\n"
	})
	set, err := reldevDerive(context.Background(), tr, root, cc)
	if err != nil {
		t.Fatal(err)
	}
	for _, n := range []string{"OCC_dev_var", "OCC_dev_macro", "OCC_pt_static", "OCC_dv_pool_alloc"} {
		if _, ok := set.C[n]; !ok {
			t.Errorf("%s not derived dev-only: %v", n, set.C)
		}
	}
	for _, n := range []string{"OCC_live_g", "OCC_shared", "OCC_twice"} {
		if _, ok := set.C[n]; ok {
			t.Errorf("%s wrongly dev-only", n)
		}
	}
	if s := set.C["OCC_dev_var"]; s.File != "src/occ.c" || s.Line != 6 {
		t.Errorf("site of dev_var: %+v", s)
	}
	if _, ok := set.Asm["telem_glue"]; !ok {
		t.Errorf("telem_glue (an asm label of src/dev) is not dev-only: %v", set.Asm)
	}
	if _, ok := set.Asm["shared_asm"]; ok {
		t.Errorf("shared_asm wrongly dev-only")
	}
	if strings.Join(set.Both, " ") != "OCC_twice" {
		t.Errorf("both %v", set.Both)
	}
}
