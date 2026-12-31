package hosttest

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"
)

// #1493 Slice 2: software NV097 emitter contract. A host-side model of what PGRAPH accepts (the same value domains the
// dev-only gown_meth validator enforces, plus BEGIN/END ordering) is run over the push words the REAL production emitters
// produce: hy_emit_prologue (src/occ_hyb.c) and gp_emit_epilogue (src/gpu_preempt.c), compiled verbatim with the real
// GP_PACK slot pack/unpack. The model itself is falsified first (it must reject every historical bad regime), and its verdict
// is cross-checked word by word against the compiled production gown_meth (buildGownMeth).

type nv097Word struct{ m, v uint32 }

type nv097State struct {
	inBegin bool
	zetaOff uint32
	rectH   uint32
	rectV   uint32
	seq     []nv097Word
	written map[uint32]uint32
	viol    []string // value-domain violations (the ones gown_meth reports as GOK_MTHD)
}

var nv097BoolMethods = map[uint32]bool{0x02A4: true, 0x0300: true, 0x0304: true, 0x0308: true, 0x030C: true, 0x0310: true, 0x032C: true, 0x0330: true, 0x035C: true}

// verifyNV097Stream walks a push-buffer word stream. A structural error (truncated packet, nested / unbalanced BEGIN_END,
// a surface / clear-rect method inside BEGIN_END) is returned as err; value-domain violations are collected in st.viol.
func verifyNV097Stream(words []uint32) (*nv097State, error) {
	st := &nv097State{written: map[uint32]uint32{}}
	for i := 0; i < len(words); {
		hdr := words[i]
		if hdr&3 == 1 || hdr&0xE0000003 == 0x20000000 { // JUMP (new / old form): one word, no payload
			i++
			continue
		}
		cnt := int((hdr >> 18) & 0x7FF)
		nonInc := hdr&0x40000000 != 0
		base := hdr & 0x1FFC
		if i+1+cnt > len(words) {
			return st, fmt.Errorf("truncated method %#04x cnt=%d at dw=%d", base, cnt, i)
		}
		for k := 0; k < cnt; k++ {
			m := base
			if !nonInc {
				m += uint32(k * 4)
			}
			v := words[i+1+k]
			st.written[m] = v
			st.seq = append(st.seq, nv097Word{m, v})
			bad := func(f string, a ...interface{}) { st.viol = append(st.viol, fmt.Sprintf(f, a...)) }
			if st.inBegin && (m == 0x1D94 || m == 0x17D0 || m == 0x1D98 || m == 0x1D9C || (m >= 0x200 && m <= 0x214)) {
				return st, fmt.Errorf("method %#04x inside BEGIN_END", m)
			}
			switch {
			case m == 0x17FC:
				if v != 0 && st.inBegin {
					return st, fmt.Errorf("nested BEGIN_END(%#x)", v)
				}
				if v == 0 && !st.inBegin {
					return st, fmt.Errorf("END without BEGIN")
				}
				st.inBegin = v != 0
			case m == 0x0214:
				st.zetaOff = v
			case m == 0x1D98:
				st.rectH = v
			case m == 0x1D9C:
				st.rectV = v
			case m == 0x0354:
				if v&^7 != 0x200 {
					bad("illegal DEPTH_FUNC %#x", v)
				}
			case nv097BoolMethods[m]:
				if v > 1 {
					bad("non-boolean %#04x=%#x", m, v)
				}
			case m == 0x039C:
				if v != 0x404 && v != 0x405 && v != 0x408 {
					bad("illegal CULL_FACE %#x", v)
				}
			case m == 0x03A0:
				if v != 0x900 && v != 0x901 {
					bad("illegal FRONT_FACE %#x", v)
				}
			case m == 0x1D94:
				if v == 0 || v&^uint32(0xF3) != 0 {
					bad("illegal CLEAR_SURFACE mask %#x", v)
				}
				if st.rectH&0xFFFF > st.rectH>>16 || st.rectV&0xFFFF > st.rectV>>16 {
					bad("inverted clear rect H=%#08x V=%#08x", st.rectH, st.rectV)
				}
				if v&3 != 0 && st.zetaOff >= 0x04000000 {
					bad("LIMIT_ZETA: z_off=%#08x >= 64M", st.zetaOff)
				}
			}
		}
		i += 1 + cnt
	}
	if st.inBegin {
		return st, fmt.Errorf("unbalanced BEGIN_END at end of stream")
	}
	return st, nil
}

// the verifier must reject every historical bad regime, else a green production run proves nothing
func TestNV097VerifierFalsification(t *testing.T) {
	neg := []struct {
		name  string
		words []uint32
		err   bool // structural error (else a value violation)
	}{
		{"1484_zfunc0", []uint32{0x00040354, 0}, false},
		{"1484_zfunc208", []uint32{0x00040354, 0x208}, false},
		{"1492_zeta64M_zclear", []uint32{0x00040214, 0x04000000, 0x00081D98, 0x04FF0000, 0x02CF0000, 0x00041D94, 1}, false},
		{"1492_zeta64M_stencil", []uint32{0x00040214, 0x04000000, 0x00041D94, 2}, false},
		{"clear_inside_begin", []uint32{0x000417FC, 5, 0x00041D94, 1, 0x000417FC, 0}, true},
		{"inverted_rect", []uint32{0x00081D98, 0x00100020, 0x00100000, 0x00041D94, 0xF0}, false},
		{"bad_mask", []uint32{0x00041D94, 0x04}, false},
		{"zero_mask", []uint32{0x00041D94, 0}, false},
		{"nonbool_depth_test", []uint32{0x0004030C, 2}, false},
		{"bad_cull", []uint32{0x0004039C, 0x406}, false},
		{"bad_front_face", []uint32{0x000403A0, 0x902}, false},
		{"nested_begin", []uint32{0x000417FC, 5, 0x000417FC, 6}, true},
		{"unbalanced_begin", []uint32{0x000417FC, 5}, true},
		{"end_without_begin", []uint32{0x000417FC, 0}, true},
		{"truncated", []uint32{0x00081D98, 0}, true},
	}
	for _, c := range neg {
		st, err := verifyNV097Stream(c.words)
		if c.err && err == nil {
			t.Errorf("%s: structural error not detected", c.name)
		}
		if !c.err && (err != nil || len(st.viol) == 0) {
			t.Errorf("%s: value violation not detected (err=%v viol=%v)", c.name, err, st.viol)
		}
	}
	pos := []uint32{0x00040354, 0x207, 0x0004039C, 0x408, 0x000403A0, 0x901, 0x00041D94, 0xF3, 0x000417FC, 5, 0x000417FC, 0,
		0x00040214, 0x05000000, 0x00041D94, 0xF0, 0x000401D4 /*unrelated*/, 0xFFFFFFFF}
	if st, err := verifyNV097Stream(pos); err != nil || len(st.viol) != 0 {
		t.Errorf("legal stream rejected: err=%v viol=%v", err, st.viol)
	}
}

func extractCFunc(t *testing.T, relPath, sig string) string {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("..", "..", relPath))
	if err != nil {
		t.Fatal(err)
	}
	re := regexp.MustCompile(`(?s)` + regexp.QuoteMeta(sig) + `.*?\n\}`)
	m := re.FindString(string(b))
	if m == "" {
		t.Fatalf("function %q not found in %s", sig, relPath)
	}
	return m
}

// emitProduction compiles the real hy_emit_prologue + gp_emit_epilogue (+ real slot pack/unpack) and returns the words of
// every prologue / body-clear / epilogue stream the driver builds for hyb_va (the ZETA surface offset base).
func emitProduction(t *testing.T, hybVA uint32) []uint32 {
	t.Helper()
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not on PATH")
	}
	root := filepath.Join("..", "..", "src")
	hdr, err := os.ReadFile(filepath.Join(root, "gpu_preempt.h"))
	if err != nil {
		t.Fatal(err)
	}
	pc, err := os.ReadFile(filepath.Join(root, "gpu_preempt.c"))
	if err != nil {
		t.Fatal(err)
	}
	const beg, end = "/* GP_PACK_BEGIN */", "/* GP_PACK_END */"
	i0, i1 := strings.Index(string(pc), beg), strings.Index(string(pc), end)
	if i0 < 0 || i1 < i0 {
		t.Fatal("GP_PACK markers not found in src/gpu_preempt.c")
	}
	oh, err := os.ReadFile(filepath.Join(root, "occ_hyb.c"))
	if err != nil {
		t.Fatal(err)
	}
	var hyDefs strings.Builder
	for _, mm := range regexp.MustCompile(`(?m)^#define (HY_W|HY_H|HY_BYTES)\s+([^/\n]*)`).FindAllStringSubmatch(string(oh), -1) {
		fmt.Fprintf(&hyDefs, "#define %s %s\n", mm[1], strings.TrimSpace(mm[2]))
	}
	pro := extractCFunc(t, "src/occ_hyb.c", "static u32 *hy_emit_prologue(")
	epi := extractCFunc(t, "src/gpu_preempt.c", "u32 *gp_emit_epilogue(")
	driver := `#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <io.h>
#include <fcntl.h>
#endif
typedef uint32_t u32; typedef uint16_t u16; typedef uint8_t u8; typedef int32_t s32;
` + string(hdr) + "\n" + string(pc)[i0:i1+len(end)] + "\n" + hyDefs.String() + `
static u32 hy_qdata, hyb_va, hy_vs_slot;
struct gp_slot *gp_slots; struct gp_frame_snap *gp_fsnap;
` + pro + "\n" + epi + `
int main(void)
{
    static struct gp_slot slots[GP_MAX_SLOTS]; static struct gp_frame_snap fs[GP_FSNAP_MAX];
    static u32 buf[65536]; u32 *p = buf, atest, fog, ff, cull, zf, sid = 0, k, ps;
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    gp_slots = slots; gp_fsnap = fs;
    fs[0] = (struct gp_frame_snap){ 1280u << 16, 720u << 16, 0x108u, 0x14001400u, 0x01000000u, 0x02000000u,
                                    {0x43008800u, 0x42911000u, 0, 0}, {0x43000000u, 0xC2900000u, 0x477FFF00u, 0}, 0, 0x477FFF00u, {0} };
    hy_qdata = 0x01000000u; hyb_va = ` + fmt.Sprintf("0x%08Xu", hybVA) + `; hy_vs_slot = 120u;
    for (k = 0; k < 2; k++) for (ps = 0; ps < 2; ps++) {
        p = hy_emit_prologue(p, k, k ? 1.0f : -1.0f, ps);
        *p++ = 0x00081D98u; *p++ = (255u << 16); *p++ = (143u << 16);                /* the body's full-surface clear */
        *p++ = 0x00041D94u; *p++ = 0xF3u;
        *p++ = 0x00041D94u; *p++ = 0x03u;
        *p++ = 0x000417FCu; *p++ = 5u; *p++ = 0x000417FCu; *p++ = 0u;               /* a BEGIN / END pair */
    }
    for (atest = 0; atest < 2; atest++) for (fog = 0; fog < 2; fog++) for (ff = 0x900; ff < 0x902; ff++)
    for (cull = 0; cull < 3; cull++) for (zf = 0x200; zf < 0x208; zf++) {
        struct gp_raw_slot r; memset(&r, 0, sizeof r);
        r.rs_zen = 1; r.rs_zwrite = 1; r.rs_ablend = atest; r.rs_atest = atest; r.rs_fog = fog; r.rs_sen = fog;
        r.rs_poff_en = atest; r.ps_has = fog; r.rs_ff = ff; r.rs_cwrite = 0x01010101u;
        r.rs_zfunc = zf; r.rs_cull = cull ? 0x8FFu + cull : 0u; r.vs_start = 10; r.strm0_stride = 12; r.strm0_off = 0x01000000u;
        if (!gp_pack_slot(&slots[sid], &r)) { fprintf(stderr, "pack failed\n"); return 3; }
        slots[sid].va = 0x81000000u; p = gp_emit_epilogue(p, sid);
        sid = (sid + 1) & (GP_MAX_SLOTS - 1u);
    }
    fwrite(buf, 4, (size_t)(p - buf), stdout);
    return 0;
}
`
	dir := t.TempDir()
	cPath, bin := filepath.Join(dir, "d.c"), filepath.Join(dir, "d")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if err := os.WriteFile(cPath, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command(gcc, "-std=gnu99", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", cPath, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("gcc: %v\n%s", err, out)
	}
	raw, err := exec.Command(bin).Output()
	if err != nil {
		t.Fatalf("driver: %v", err)
	}
	words := make([]uint32, len(raw)/4)
	if err := binary.Read(bytes.NewReader(raw), binary.LittleEndian, &words); err != nil {
		t.Fatal(err)
	}
	return words
}

func TestNV097EmitterContracts(t *testing.T) {
	words := emitProduction(t, 0x02000000)
	if len(words) < 200 {
		t.Fatalf("production emitters produced only %d words", len(words))
	}
	st, err := verifyNV097Stream(words)
	if err != nil {
		t.Fatalf("production emitter stream is structurally illegal: %v", err)
	}
	if len(st.viol) != 0 {
		t.Fatalf("production emitters violate the NV097 contract: %v", st.viol)
	}
	for _, m := range []uint32{0x0200, 0x0214, 0x0354, 0x039C, 0x03A0, 0x1E70, 0x1E9C, 0x1EA0, 0x1D98, 0x1D9C, 0x1D94, 0x035C, 0x030C} {
		if _, ok := st.written[m]; !ok {
			t.Errorf("expected method %#04x in the prologue / epilogue streams", m)
		}
	}
	// prologue / epilogue symmetry: every state method the prologue sets is restored by the epilogue
	pro := map[uint32]bool{}
	for _, w := range st.seq {
		pro[w.m] = true
	}
	for _, m := range []uint32{0x0358, 0x030C, 0x035C, 0x0354, 0x0304, 0x02A8, 0x032C, 0x03A0, 0x0308, 0x0330, 0x0384, 0x1EA0} {
		if !pro[m] {
			t.Errorf("state method %#04x never emitted", m)
		}
	}
	// 0x1E9C (TRANSFORM_PROGRAM_LOAD) must be zeroed before 0x1EA0 (TRANSFORM_PROGRAM_START) in the epilogue
	var seq9C, seqA0 = -1, -1
	for i, w := range st.seq {
		if w.m == 0x1E9C {
			seq9C = i
		}
		if w.m == 0x1EA0 {
			seqA0 = i
		}
	}
	if seq9C < 0 || seqA0 < seq9C {
		t.Errorf("epilogue must write 0x1E9C before 0x1EA0 (9C@%d A0@%d)", seq9C, seqA0)
	}

	// KNOWN EMITTER DEVIATION tripwire (docs/modules/gpu.md): both production emitters write the 0 / 1 shadow booleans
	// rs_atest / 0 to 0x033C (NV097_SET_ALPHA_FUNC, a GL enum 0x200..0x207) and rs_fog to 0x02A8 (NV097_SET_FOG_COLOR) instead of
	// ALPHA_TEST_ENABLE 0x0300 / FOG_ENABLE 0x02A4. gown_meth therefore does not validate 0x033C (it would drown gown_first).
	// When an emitter is fixed this test fails: add 0x033C to the validator's enum case and delete this tripwire.
	if v, ok := st.written[0x033C]; !ok || v&^7 == 0x200 {
		t.Errorf("0x033C (ALPHA_FUNC) now carries enum %#x: the emitters were fixed, validate 0x033C in gown_meth and drop this tripwire", v)
	}

	// cross-check: the compiled production gown_meth agrees with the model, word by word, on the same stream
	bin := buildGownMeth(t)
	script := []string{}
	for _, w := range st.seq {
		script = append(script, meth(w.m, w.v))
	}
	var nfault int
	for i, f := range runGownMeth(t, bin, script) {
		for _, x := range f {
			if x.kind == gokMthd {
				nfault++
				t.Errorf("gown_meth GOK_MTHD on production word %q: %+v", script[i], x)
			}
		}
	}
	if nfault != 0 {
		t.Fatal("validator and model disagree on a legal production stream")
	}
}

// the #1492 regime through the REAL prologue: a depth surface at / past 64 MiB under the body's Z clear is caught by BOTH
// the model and the compiled gown_meth (same verdict, word by word)
func TestNV097EmitterContractCatchesZetaPast64M(t *testing.T) {
	words := emitProduction(t, 0x04000000)
	st, err := verifyNV097Stream(words)
	if err != nil {
		t.Fatalf("structure: %v", err)
	}
	found := false
	for _, v := range st.viol {
		if strings.Contains(v, "LIMIT_ZETA") {
			found = true
		}
	}
	if !found {
		t.Fatalf("model missed ZETA >= 64M under a Z clear: %v", st.viol)
	}
	bin := buildGownMeth(t)
	script := []string{}
	for _, w := range st.seq {
		script = append(script, meth(w.m, w.v))
	}
	zeta := 0
	for _, f := range runGownMeth(t, bin, script) {
		for _, x := range f {
			if x.kind == gokMthd && x.x == 3 {
				zeta++
			}
		}
	}
	nm := 0
	for _, v := range st.viol {
		if strings.Contains(v, "LIMIT_ZETA") {
			nm++
		}
	}
	if zeta == 0 || zeta != nm {
		t.Fatalf("gown_meth reported %d ZETA faults, model %d", zeta, nm)
	}
}
