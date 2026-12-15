//go:build real

package main

import (
	"context"
	"encoding/binary"
	"os"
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

// TestRealReldevFaults reads the release image, map, stock image and dev maps clean and with two faults (a dev symbol in the
// release map; a kernel import beyond stock): the faults must FAIL.
func TestRealReldevFaults(t *testing.T) {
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
