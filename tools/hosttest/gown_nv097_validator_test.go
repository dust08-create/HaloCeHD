package hosttest

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"testing"
)

// #1493 Slice 2: the dev-only (TELEM CHECK mode) NV097 value validator in src/gpu_own.c gown_meth.
// The REAL gown_meth text (between the GOWN_METH_BEGIN / GOWN_METH_END markers) and the REAL GOK_* defines are
// extracted from the source and compiled with -DTELEM; only its three collaborators (gown_who, gown_inpage,
// gown_ckf) are stubbed, gown_ckf recording every fault it is handed.

type gownFault struct {
	kind, region, m, v, x uint32
}

const gokMthd = 18 // GOK_MTHD (asserted against the source below)

// buildGownMeth compiles the extracted production gown_meth into a stdin-driven recorder and returns its path.
func buildGownMeth(t *testing.T) string {
	t.Helper()
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not on PATH")
	}
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_own.c"))
	if err != nil {
		t.Fatal(err)
	}
	s := string(raw)
	i0 := strings.Index(s, "/* GOWN_METH_BEGIN */")
	i1 := strings.Index(s, "/* GOWN_METH_END */")
	if i0 < 0 || i1 < i0 {
		t.Fatal("GOWN_METH markers not found in src/gpu_own.c")
	}
	meth := s[i0:i1]
	var defs strings.Builder
	for _, mm := range regexp.MustCompile(`(?m)^#define (GOK_\w+)\s+(\d+)u`).FindAllStringSubmatch(s, -1) {
		fmt.Fprintf(&defs, "#define %s %su\n", mm[1], mm[2])
	}
	if !strings.Contains(defs.String(), fmt.Sprintf("#define GOK_MTHD %du", gokMthd)) {
		t.Fatalf("GOK_MTHD != %d in src/gpu_own.c", gokMthd)
	}
	statics := regexp.MustCompile(`(?m)^static u32 gs_open[^\n]*;`).FindString(s)
	if statics == "" {
		t.Fatal("gs_* statics not found in src/gpu_own.c")
	}
	if !strings.Contains(s, "#ifdef TELEM\n/* ---------------------------------------------------------------- CHECK mode (dev)") {
		t.Fatal("gown_meth is no longer inside the TELEM CHECK block (release must stay 0 B)")
	}
	driver := `#include <stdint.h>
#include <stdio.h>
typedef uint32_t u32;
#define GO_GR
#define GOR_FRAME 15u
` + defs.String() + statics + `
static u32 gown_who(u32 a) { (void)a; return 99u; }
static u32 gown_inpage(u32 off) { (void)off; return 1u; }
static void gown_ckf(u32 kind, u32 region, u32 m, u32 v, u32 x, u32 a)
{ (void)a; printf("F %u %u %x %x %u\n", kind, region, m, v, x); }
` + meth + `
int main(void)
{
    char op[8];
    unsigned m, v;
    while (scanf("%7s", op) == 1) {
        if (op[0] == 'M' && scanf("%x %x", &m, &v) == 2) gown_meth(1u, m, v, 0u);
        puts(".");
    }
    return 0;
}
`
	dir := t.TempDir()
	cPath, bin := filepath.Join(dir, "gm.c"), filepath.Join(dir, "gm")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if err := os.WriteFile(cPath, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command(gcc, "-std=gnu99", "-O1", "-Wall", "-Wextra", "-Werror", "-DTELEM", cPath, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("gcc: %v\n%s", err, out)
	}
	return bin
}

// runGownMeth feeds "M <hexm> <hexv>" lines to the recorder; result[i] = the faults raised by line i.
func runGownMeth(t *testing.T, bin string, script []string) [][]gownFault {
	t.Helper()
	cmd := exec.Command(bin)
	cmd.Stdin = strings.NewReader(strings.Join(script, "\n") + "\n")
	out, err := cmd.Output()
	if err != nil {
		t.Fatalf("run: %v", err)
	}
	res := make([][]gownFault, 0, len(script))
	cur := []gownFault{}
	for _, ln := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		ln = strings.TrimSpace(ln)
		if ln == "." {
			res = append(res, cur)
			cur = []gownFault{}
			continue
		}
		f := strings.Fields(ln)
		if len(f) != 6 || f[0] != "F" {
			t.Fatalf("bad recorder line %q", ln)
		}
		p := func(i, base int) uint32 {
			n, e := strconv.ParseUint(f[i], base, 32)
			if e != nil {
				t.Fatal(e)
			}
			return uint32(n)
		}
		cur = append(cur, gownFault{p(1, 10), p(2, 10), p(3, 16), p(4, 16), p(5, 10)})
	}
	if len(res) != len(script) {
		t.Fatalf("recorder answered %d of %d lines", len(res), len(script))
	}
	return res
}

func meth(m, v uint32) string { return fmt.Sprintf("M %x %x", m, v) }

// a legal 1280x720 surface + full-screen clear rect, as D3D / the mod's epilogue leave it
func surfacePrefix() []string {
	return []string{
		meth(0x200, 1280<<16), meth(0x204, 720<<16), meth(0x214, 0x03F00000),
		meth(0x1D98, 1279<<16), meth(0x1D9C, 719<<16),
	}
}

var nv097Bools = []uint32{0x02A4, 0x0300, 0x0304, 0x0308, 0x030C, 0x0310, 0x032C, 0x0330, 0x035C}

func TestGownNV097ValidatorAcceptsLegalWords(t *testing.T) {
	bin := buildGownMeth(t)
	var script []string
	script = append(script, surfacePrefix()...)
	for f := uint32(0x200); f <= 0x207; f++ {
		script = append(script, meth(0x0354, f))
	}
	for _, m := range nv097Bools {
		script = append(script, meth(m, 0), meth(m, 1))
	}
	for _, v := range []uint32{0x404, 0x405, 0x408} {
		script = append(script, meth(0x039C, v))
	}
	for _, v := range []uint32{0x900, 0x901} {
		script = append(script, meth(0x03A0, v))
	}
	// every legal CLEAR_SURFACE mask (colour 0xF0 sub-masks, Z 1, stencil 2) with ZETA < 64 MiB
	for _, mask := range []uint32{0x01, 0x02, 0x03, 0x10, 0x20, 0x40, 0x80, 0xF0, 0xF1, 0xF2, 0xF3} {
		script = append(script, meth(0x1D94, mask))
	}
	// colour-only clear never touches ZETA: a >= 64 MiB offset is not a fault then
	script = append(script, meth(0x0214, 0x05000000), meth(0x1D94, 0xF0))
	// methods outside the validated set carry any value (0x02A8 is FOG_COLOR, 0x0358 COLOR_MASK)
	for _, m := range []uint32{0x02A8, 0x0358, 0x0328, 0x0340, 0x1E70} {
		script = append(script, meth(m, 0xFFFFFFFF))
	}
	for v := uint32(0x200); v <= 0x207; v++ {
		script = append(script, meth(0x033C, v))
	}
	for i, f := range runGownMeth(t, bin, script) {
		if len(f) != 0 {
			t.Errorf("legal word %q faulted: %+v", script[i], f)
		}
	}
}

func TestGownNV097ValidatorRejectsIllegalWords(t *testing.T) {
	bin := buildGownMeth(t)
	type tc struct {
		name   string
		pre    []string
		bad    string
		wantM  uint32
		wantX  uint32
		wantV  uint32
		onlyOK bool // the faulted word must raise exactly one GOK_MTHD
	}
	var cases []tc
	add := func(name string, pre []string, m, v, x uint32) {
		cases = append(cases, tc{name: name, pre: pre, bad: meth(m, v), wantM: m, wantX: x, wantV: v})
	}
	// #1484 regression + the rest of the DEPTH_FUNC & ALPHA_FUNC domain
	for _, v := range []uint32{0, 0x1FF, 0x208, 0x200 | 0x10, 0xFFFFFFFF} {
		add(fmt.Sprintf("zfunc_%x", v), nil, 0x0354, v, 0)
		add(fmt.Sprintf("afunc_%x", v), nil, 0x033C, v, 0)
	}
	add("afunc_1", nil, 0x033C, 1, 0)
	for _, m := range nv097Bools {
		for _, v := range []uint32{2, 0x200, 0xFFFFFFFF} {
			add(fmt.Sprintf("bool_%04x_%x", m, v), nil, m, v, 0)
		}
	}
	for _, v := range []uint32{0, 0x403, 0x406, 0x407, 0x409} {
		add(fmt.Sprintf("cull_%x", v), nil, 0x039C, v, 0)
	}
	for _, v := range []uint32{0, 0x8FF, 0x902, 0x1} {
		add(fmt.Sprintf("front_%x", v), nil, 0x03A0, v, 0)
	}
	pre := surfacePrefix()
	for _, v := range []uint32{0x00, 0x04, 0x08, 0x0C, 0x100, 0xF4, 0xFFFFFFFF} {
		add(fmt.Sprintf("mask_%x", v), pre, 0x1D94, v, 1)
	}
	// inverted rects: x_min 640 > x_max 639 / y_min 360 > y_max 359 (the other axis stays legal)
	inv := func(h, v uint32) []string {
		return []string{meth(0x200, 1280<<16), meth(0x204, 720<<16), meth(0x214, 0x03F00000), meth(0x1D98, h), meth(0x1D9C, v)}
	}
	cases = append(cases,
		tc{name: "rect_h_inverted", pre: inv(639<<16|640, 719<<16), bad: meth(0x1D94, 0xF3), wantM: 0x1D94, wantX: 2, wantV: 639<<16 | 640},
		tc{name: "rect_v_inverted", pre: inv(1279<<16, 359<<16|360), bad: meth(0x1D94, 0xF3), wantM: 0x1D94, wantX: 2, wantV: 359<<16 | 360},
	)
	// #1492: ZETA offset >= 128 MiB (0x08000000) under any Z / stencil clear (Halo 720p Z lives at ~0x077EC000 on 128 MB Xbox)
	for _, z := range []uint32{0x08000000, 0x08000004, 0x0A000000, 0xFFFFFFFC} {
		for _, mask := range []uint32{0x01, 0x02, 0x03, 0xF3} {
			zz := []string{meth(0x200, 1280<<16), meth(0x204, 720<<16), meth(0x214, z), meth(0x1D98, 1279<<16), meth(0x1D9C, 719<<16)}
			cases = append(cases, tc{name: fmt.Sprintf("zeta_%x_mask_%x", z, mask), pre: zz, bad: meth(0x1D94, mask), wantM: 0x1D94, wantX: 3, wantV: z})
		}
	}
	for _, c := range cases {
		script := append(append([]string{}, c.pre...), c.bad)
		res := runGownMeth(t, bin, script)
		for i := range c.pre {
			if len(res[i]) != 0 {
				t.Fatalf("%s: setup word %q faulted: %+v", c.name, c.pre[i], res[i])
			}
		}
		got := res[len(res)-1]
		if len(got) != 1 {
			t.Errorf("%s: %q raised %d faults, want exactly 1 GOK_MTHD: %+v", c.name, c.bad, len(got), got)
			continue
		}
		f := got[0]
		if f.kind != gokMthd || f.m != c.wantM || f.x != c.wantX || f.v != c.wantV {
			t.Errorf("%s: fault %+v, want kind %d m %#x x %d v %#x", c.name, f, gokMthd, c.wantM, c.wantX, c.wantV)
		}
	}
}

// the pre-existing rules keep their own kinds: a CLEAR_SURFACE inside BEGIN is GOK_INBEGIN (2), not GOK_MTHD
func TestGownNV097ValidatorKeepsExistingRules(t *testing.T) {
	bin := buildGownMeth(t)
	script := append(surfacePrefix(), meth(0x17FC, 5), meth(0x1D94, 0xF3), meth(0x17FC, 0))
	res := runGownMeth(t, bin, script)
	n := len(surfacePrefix())
	if len(res[n+1]) != 1 || res[n+1][0].kind != 2 {
		t.Fatalf("CLEAR inside BEGIN: %+v, want one GOK_INBEGIN", res[n+1])
	}
	// out-of-surface rect keeps GOK_CLEAR (6): x_max 1280 >= clip x + w
	script = []string{meth(0x200, 1280<<16), meth(0x204, 720<<16), meth(0x214, 0), meth(0x1D98, 1280<<16), meth(0x1D9C, 719<<16), meth(0x1D94, 0xF3)}
	res = runGownMeth(t, bin, script)
	if len(res[5]) != 1 || res[5][0].kind != 6 {
		t.Fatalf("clear rect past the surface: %+v, want one GOK_CLEAR", res[5])
	}
}

// release must carry none of it: every GOK_MTHD / validator token sits inside the TELEM CHECK block
func TestGownNV097ValidatorIsDevOnly(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_own.c"))
	if err != nil {
		t.Fatal(err)
	}
	s := string(raw)
	chk := strings.Index(s, "#ifdef TELEM\n/* ---------------------------------------------------------------- CHECK mode (dev)")
	if chk < 0 {
		t.Fatal("TELEM CHECK block not found")
	}
	end := strings.Index(s[chk:], "\n#endif")
	if end < 0 {
		t.Fatal("TELEM CHECK block is not closed")
	}
	body := s[chk : chk+end]
	if !strings.Contains(body, "GOWN_METH_BEGIN") || !strings.Contains(body, "GOWN_METH_END") {
		t.Fatal("gown_meth left the TELEM CHECK block")
	}
	// outside the block, GOK_MTHD may only appear as the (code-free) counter #define / comments
	rest := s[:chk] + s[chk+end:]
	for _, ln := range strings.Split(rest, "\n") {
		if strings.Contains(ln, "GOK_MTHD") && !strings.HasPrefix(strings.TrimSpace(ln), "#define GOK_MTHD") {
			t.Errorf("GOK_MTHD used outside the TELEM block (release code): %q", ln)
		}
	}
}
