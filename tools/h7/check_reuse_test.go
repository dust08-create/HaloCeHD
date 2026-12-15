package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Tests of lever, reuse and reuse_asm, ported from the Rust unit tests of git:archive/gate-pre-h7:gate/crates/checks/src/integ (#753), on in-memory
// trees: the findings are asserted as keys (a baseline judges the same keys, TestSetBaseline).

func memRun(t *testing.T, files map[string]string, f func(ctx context.Context, tr *fileTree, ix func() (*sxIndex, error)) (map[string]string, []Finding, bool, error)) (map[string]string, []Finding) {
	t.Helper()
	tr := newMemTree(files)
	cur, hard, _, err := f(context.Background(), tr, func() (*sxIndex, error) { return sxFromTree(context.Background(), tr) })
	if err != nil {
		t.Fatal(err)
	}
	return cur, hard
}

func hasKey(cur map[string]string, prefix string) bool {
	for k := range cur {
		if strings.HasPrefix(k, prefix) {
			return true
		}
	}
	return false
}

const (
	tPure = "# registry\n" +
		"proj_view\tfn\tfc_w.pv\tfc_window\tprojection once per window\n" +
		"fc_half_tan\tfn\tfc_w.htan\tfc_window\thalf tangent once per window\n" +
		"0x2FC6C0\tin\tfc_w.mirror\tfc_window\twindow words\n" +
		"0x2FAD20\tin\tfc_w.split\tfc_window\tplayer count\n" +
		"src/tick.c\ttick\t-\t-\ttick work\n"
	tProj  = "int proj_view(int *pv) { return pv != 0; }\n"
	tFctx  = "#include \"hal/proj.c\"\n#include \"hal/fctx.h\"\n#define FC_WIN_WORDS 0x2FC6C0u\n#define FC_PLAYERS  0x2FAD20u\nstruct fc_win fc_w;\nstatic float fc_half_tan(void) { return 1.0f; }\nvoid fc_window(void)\n{\n    unsigned w = *(volatile unsigned *)FC_WIN_WORDS;\n    fc_w.htan = (int)fc_half_tan();\n    fc_w.ok = proj_view(&fc_w.pv) + (int)w;\n}\n"
	tFctxH = "struct fc_win { int pv; int ok; int htan; };\nextern struct fc_win fc_w;\n"
	tFeat  = "#include \"hal/fctx.h\"\nint shadow_ok(void) { return fc_w.ok; }\n"
	tTick  = "int tk_step(void) { return 1; }\n"
)

func reuseTree(extra map[string]string) map[string]string {
	m := map[string]string{
		pureTable:                tPure,
		"src/hal/proj.c":         tProj,
		"src/hal/fctx.h":         tFctxH,
		"src/fctx.c":             tFctx,
		"src/features/shadows.c": tFeat,
		"src/tick.c":             tTick,
		"src/old.c":              "unsigned old_read(void) { return *(volatile unsigned *)0x2fc6c0; }\n",
	}
	for k, v := range extra {
		m[k] = v
	}
	return m
}

func reuseC(t *testing.T, extra map[string]string) (map[string]string, []Finding) {
	return memRun(t, reuseTree(extra), func(ctx context.Context, tr *fileTree, ix func() (*sxIndex, error)) (map[string]string, []Finding, bool, error) {
		return reuseRun(ctx, tr, "reuse", false, ix)
	})
}

func TestReuseMainLikeTree(t *testing.T) {
	t.Parallel()
	cur, hard := reuseC(t, nil)
	if hard != nil || len(cur) != 1 || !hasKey(cur, "raw 0x2FC6C0 src/old.c:old_read") {
		t.Fatalf("only the raw site of old.c: the filler, its consumer and the tick file are clean: %v %v", cur, hard)
	}
}

func TestReuseCallOutsideFiller(t *testing.T) {
	t.Parallel()
	cur, _ := reuseC(t, map[string]string{"src/features/shadows.c": "#include \"hal/proj.c\"\n" + tFeat + "int again(void) { int pv; return proj_view(&pv); }\n"})
	if !hasKey(cur, "call proj_view src/features/shadows.c:again") {
		t.Fatal(cur)
	}
	// reading the context passes; reading it never excuses a recompute
	cur, _ = reuseC(t, map[string]string{"src/features/shadows.c": tFeat + "int two(void) { return fc_w.ok + fc_w.htan; }\n"})
	if len(cur) != 1 {
		t.Fatalf("an fc_w read passes: %v", cur)
	}
	cur, _ = reuseC(t, map[string]string{"src/features/shadows.c": "#include \"hal/proj.c\"\n" + tFeat + "int both(void) { int pv; return fc_w.ok + proj_view(&pv); }\n"})
	if !hasKey(cur, "call proj_view src/features/shadows.c:both") {
		t.Fatal(cur)
	}
}

func TestReuseTickPath(t *testing.T) {
	t.Parallel()
	cur, _ := reuseC(t, map[string]string{"src/tick.c": "#include \"hal/fctx.h\"\nint tk_step(void) { return fc_w.ok; }\n"})
	if !hasKey(cur, "tick fc_w src/tick.c:tk_step") {
		t.Fatal(cur)
	}
	// a render helper nothing on the tick calls stays free; a tick root calling it makes it a tick read
	cur, _ = reuseC(t, map[string]string{
		"src/tick.c":             "#include \"features/shadows.c\"\nint tk_step(void) { return render_help(); }\n",
		"src/features/shadows.c": tFeat + "int render_help(void) { return fc_w.htan; }\n"})
	if !hasKey(cur, "tick fc_w src/features/shadows.c:render_help") || hasKey(cur, "tick fc_w src/features/shadows.c:shadow_ok") {
		t.Fatal(cur)
	}
}

func TestReuseRawTokenAndAlias(t *testing.T) {
	t.Parallel()
	cur, _ := reuseC(t, map[string]string{"src/gpu_rs.c": "unsigned rs(void) { return *(volatile unsigned short *)0X002FC6C0; }\n"})
	if !hasKey(cur, "raw 0x2FC6C0 src/gpu_rs.c:rs") {
		t.Fatal(cur)
	}
	cur, _ = reuseC(t, map[string]string{"src/gpu_rs.c": "#define MY_WIN 0x2FC6C0\n#define MY_WIN2 (MY_WIN)\nunsigned rs(void) { return *(volatile unsigned short *)MY_WIN2; }\n"})
	if !hasKey(cur, "raw 0x2FC6C0 src/gpu_rs.c:rs") || !hasKey(cur, "raw 0x2FC6C0 src/gpu_rs.c:-") {
		t.Fatalf("alias use and alias define at file scope: %v", cur)
	}
	// the filler's own aliases in its own file are free; another function of that file is not the filler
	cur, _ = reuseC(t, map[string]string{"src/fctx.c": tFctx + "unsigned other(void) { return FC_PLAYERS; }\n"})
	if !hasKey(cur, "raw 0x2FAD20 src/fctx.c:other") || hasKey(cur, "raw 0x2FAD20 src/fctx.c:fc_window") || hasKey(cur, "raw 0x2FC6C0 src/fctx.c") {
		t.Fatal(cur)
	}
}

func TestReuseBadRegistryFailsOutright(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ table, want string }{
		{"proj_view\tfn\tfc_w.pv\tnosuch\twhy\n", "filler nosuch"},
		{"nosuch_fn\tfn\tfc_w.pv\tfc_window\twhy\n", "nosuch_fn is not a C function"},
		{"src/none.c\ttick\t-\t-\twhy\n", "tick root src/none.c"},
		{"proj_view\tbad\tf\tfc_window\twhy\n", "kind bad"},
		{"proj_view\tfn\tf\tfc_window\n", "all five set"},
		{"foo\tin\tf\tfc_window\twhy\n", "hex literal"},
		{"proj_view\tfn\tf\tfc_window\ta\nproj_view\tfn\tf\tfc_window\tb\n", "duplicate"},
		{tPure + "0x24\tin\tfc_w.x\tfc_window\toffset\n", "below 0x10000"},
	} {
		_, hard := reuseC(t, map[string]string{pureTable: c.table})
		found := false
		for _, f := range hard {
			found = found || strings.Contains(f.Msg, c.want)
		}
		if !found {
			t.Errorf("%q: %v", c.table, hard)
		}
	}
}

func TestReuseCInlineAsmString(t *testing.T) {
	t.Parallel()
	cur, _ := reuseC(t, map[string]string{"src/gpu_x.c": "/* 0x2FAD20 */\nvoid f(void) { /* 0x2FAD20 */ }  // 0x2FAD20\n"})
	if hasKey(cur, "raw 0x2FAD20") {
		t.Fatalf("comments stay free: %v", cur)
	}
	cur, _ = reuseC(t, map[string]string{"src/gpu_x.c": "void f(void) { __asm__(\"movl 0x2FAD20,%%eax\"); }\n"})
	if !hasKey(cur, "raw 0x2FAD20 src/gpu_x.c:f") {
		t.Fatal(cur)
	}
}

func reuseAsm(t *testing.T, a string, extra map[string]string) (map[string]string, []Finding) {
	files := map[string]string{pureTable: tPure, "src/halo720.asm": "BITS 32\n%include \"gen/occ_syms.inc\"\n%include \"asm/a.asm\"\n", "src/asm/a.asm": a}
	for k, v := range extra {
		files[k] = v
	}
	return memRun(t, files, func(ctx context.Context, tr *fileTree, ix func() (*sxIndex, error)) (map[string]string, []Finding, bool, error) {
		return reuseRun(ctx, tr, "reuse_asm", true, ix)
	})
}

func TestReuseAsmPlantedPushAndSpellings(t *testing.T) {
	t.Parallel()
	cur, hard := reuseAsm(t, "hook:\n    ret\n", nil)
	if len(cur) != 0 || hard != nil {
		t.Fatal(cur, hard)
	}
	cur, _ = reuseAsm(t, "%macro GETP 0\n    push 0x2FAD20\n%endmacro\nhook:\n    ret\n", nil)
	if !hasKey(cur, "raw 0x2FAD20 src/asm/a.asm:-") {
		t.Fatalf("a macro body is `-`: %v", cur)
	}
	for _, c := range []struct{ line, row string }{
		{"mov eax,[0x2FAD20]", "0x2FAD20"}, {"cmp word [0x2FC6C0+2],0", "0x2FC6C0"}, {"mov ax,[ebx+0x2FC6C0]", "0x2FC6C0"},
		{"dd 1,0x2FAD20", "0x2FAD20"}, {"dw 2,0X2fad20", "0x2FAD20"}, {"push 2FAD20h", "0x2FAD20"}, {"push 0h2FAD20", "0x2FAD20"},
		{"push $2FAD20", "0x2FAD20"}, {"push 0x2F_AD20", "0x2FAD20"}, {"push 0x002FAD20", "0x2FAD20"}, {"push 3124512", "0x2FAD20"},
	} {
		cur, _ := reuseAsm(t, "hook:\n    "+c.line+"\n    ret\n", nil)
		if !hasKey(cur, fmt.Sprintf("raw %s src/asm/a.asm:hook", c.row)) {
			t.Errorf("%s: %v", c.line, cur)
		}
	}
}

func TestReuseAsmAliasMacroContinuation(t *testing.T) {
	t.Parallel()
	cur, _ := reuseAsm(t, "PL equ 0x2FAD20\nPL2 equ (PL)\n%macro GETP 0\n    mov eax,[PL2]\n%endmacro\nhook:\n    mov eax,[PL]\n    ret\n", nil)
	if !hasKey(cur, "raw 0x2FAD20 src/asm/a.asm:-") || !hasKey(cur, "raw 0x2FAD20 src/asm/a.asm:hook") {
		t.Fatal(cur)
	}
	cur, _ = reuseAsm(t, "hook:\n    mov ax,[WINW]\n    ret\n", map[string]string{
		"src/halo720.asm": "BITS 32\n%include \"asm/b.asm\"\n%include \"asm/a.asm\"\n", "src/asm/b.asm": "%xdefine WINW 0x2FC6C0\n"})
	if !hasKey(cur, "raw 0x2FC6C0 src/asm/a.asm:hook") || !hasKey(cur, "raw 0x2FC6C0 src/asm/b.asm:-") {
		t.Fatal(cur)
	}
	cur, _ = reuseAsm(t, "hook:\n    push \\\n        0x2FAD20\n    ret\n", nil)
	if !hasKey(cur, "raw 0x2FAD20 src/asm/a.asm:hook") {
		t.Fatalf("a value on the continuation line belongs to the first line's label: %v", cur)
	}
}

func TestReuseAsmCommentsStringsOffsetsPass(t *testing.T) {
	t.Parallel()
	cur, hard := reuseAsm(t, "; push 0x2FAD20 in a comment, it's fine\nhook:\n    mov eax,[eax+0x24]   ; [0x2FAD20] again\n    push 0x2FC6C4\n    push 0x2FAD2\n    push 0x2FAD200\n    push x2FAD20h\n    push 0x24\n    push 36\nmsg: db \"0x2FAD20\", 0\n    db '2FAD20h', `0x2FAD20`\ng_0x2FAD20: dd 0\n    ret\n", nil)
	if len(cur) != 0 || hard != nil {
		t.Fatal(cur, hard)
	}
}

func TestReuseAsmDataLabelOwnsItsRows(t *testing.T) {
	t.Parallel()
	cur, _ := reuseAsm(t, "hook:\n    push 0x2FAD20\n    ret\ntbl: dd 1,0x2FC6C0\n    dd 0\n", nil)
	if len(cur) != 2 || !hasKey(cur, "raw 0x2FAD20 src/asm/a.asm:hook") || !hasKey(cur, "raw 0x2FC6C0 src/asm/a.asm:tbl") {
		t.Fatal(cur)
	}
}

func TestReuseAsmUnscannedIncludeFailsOutright(t *testing.T) {
	t.Parallel()
	_, hard := reuseAsm(t, "hook:\n    ret\n", map[string]string{"src/halo720.asm": "BITS 32\n%include \"asm/a.asm\"\n%ifdef X\n%include \"asm/missing.asm\"\n%endif\n"})
	if len(hard) != 1 || !strings.Contains(hard[0].Msg, "missing.asm") {
		t.Fatal(hard)
	}
	files := map[string]string{pureTable: tPure, "src/asm/a.asm": "hook:\n    ret\n"}
	_, hard = memRun(t, files, func(ctx context.Context, tr *fileTree, ix func() (*sxIndex, error)) (map[string]string, []Finding, bool, error) {
		return reuseRun(ctx, tr, "reuse_asm", true, ix)
	})
	if len(hard) != 1 || !strings.Contains(hard[0].Msg, "src/halo720.asm is not in the code map index") {
		t.Fatal(hard)
	}
}

func TestReuseEmptyRegistrySkips(t *testing.T) {
	t.Parallel()
	tr := newMemTree(map[string]string{"src/a.c": "int a;\n"})
	_, _, skip, err := reuseRun(context.Background(), tr, "reuse", false, func() (*sxIndex, error) { t.Fatal("no index needed"); return nil, nil })
	if err != nil || !skip {
		t.Fatal(skip, err)
	}
}

// ---- lever ----

const (
	lvMods = `{"a": ["src/a.c"], "b": ["src/b.c"], "g": ["src/gov.c"]}`
	lvGov  = "enum { LR_X, LR_Y, LR_N };\nu8 lr_ord[LR_N] = { LR_RK(0, LR_X), 0xFFu };\nvoid gov_fn(void) { }\n"
	lvA    = "int a_knob = 1; /* toggle */\nint a_fix = 0; /* toggle */\nvoid a_fn(void) { if (a_knob) { } if (a_fix) { } }\n"
	lvTsv  = "# k\na_knob\tlever\tLR_X\tchanges frame cost\na_fix\tfixed\t-\tdebug\n"
)

func lever(t *testing.T, extra map[string]string) (map[string]string, []Finding) {
	files := map[string]string{mapModulesJSON: lvMods, leverTable: lvTsv, "src/a.c": lvA, "src/b.c": "void b_fn(void) { }\n", leverGov: lvGov}
	for k, v := range extra {
		files[k] = v
	}
	return memRun(t, files, func(ctx context.Context, tr *fileTree, ix func() (*sxIndex, error)) (map[string]string, []Finding, bool, error) {
		cur, hard, err := leverRun(ctx, tr, ix)
		return cur, hard, false, err
	})
}

func TestLeverCleanTree(t *testing.T) {
	t.Parallel()
	cur, hard := lever(t, nil)
	if len(cur) != 0 || hard != nil {
		t.Fatal(cur, hard)
	}
}

func TestLeverKnobWithoutRow(t *testing.T) {
	t.Parallel()
	extra := lvA + "int a_new = 0; /* toggle */\nvoid a_use(void) { if (a_new) { } }\n"
	cur, _ := lever(t, map[string]string{"src/a.c": extra})
	if !hasKey(cur, "unlisted a_new") {
		t.Fatal(cur)
	}
	cur, _ = lever(t, map[string]string{"src/a.c": extra, leverTable: lvTsv + "a_new\tfixed\t-\tdebug\n"})
	if len(cur) != 0 {
		t.Fatal(cur)
	}
}

func TestLeverIDMustBeInEnumAndRanked(t *testing.T) {
	t.Parallel()
	for _, id := range []string{"LR_NOPE", "LR_Y", "LR_N"} {
		cur, _ := lever(t, map[string]string{leverTable: strings.ReplaceAll(lvTsv, "LR_X", id)})
		if !hasKey(cur, "lever a_knob") {
			t.Errorf("%s: %v", id, cur)
		}
	}
}

func TestLeverClassAndIDAgree(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ tsv, key string }{
		{strings.Replace(lvTsv, "\tlever\t", "\tmaybe\t", 1), "class a_knob"},
		{strings.Replace(lvTsv, "a_fix\tfixed\t-", "a_fix\tfixed\tLR_X", 1), "class a_fix"},
		{strings.Replace(lvTsv, "\tlever\tLR_X", "\tlever\t-", 1), "class a_knob"},
	} {
		cur, _ := lever(t, map[string]string{leverTable: c.tsv})
		if !hasKey(cur, c.key) {
			t.Errorf("%s: %v", c.key, cur)
		}
	}
}

func TestLeverWrittenOutsideGovAndOwner(t *testing.T) {
	t.Parallel()
	// the owner and gov.c may write; a fixed knob may be written by anyone
	cur, _ := lever(t, map[string]string{
		"src/a.c": lvA + "void a_set(void) { a_knob = 2; }\n",
		leverGov:  lvGov + "extern int a_knob;\nvoid gov_set(void) { a_knob = 3; }\n",
		"src/b.c": "extern int a_fix;\nvoid b_fn(void) { a_fix = 9; }\n"})
	if len(cur) != 0 {
		t.Fatal(cur)
	}
	cur, _ = lever(t, map[string]string{"src/b.c": "extern int a_knob;\nvoid b_fn(void) { a_knob = 9; }\n"})
	if len(cur) != 1 || !hasKey(cur, "write a_knob src/b.c:b_fn") {
		t.Fatalf("only b writes it wrongly: %v", cur)
	}
}

func TestLeverBadTableFailsOutright(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ tsv, want string }{
		{lvTsv + "ghost\tfixed\t-\tno such knob\n", "ghost is not a knob"},
		{lvTsv + "a_fix\tfixed\t-\ttwice\n", "duplicate row for a_fix"},
		{lvTsv + "a_x\tfixed\n", "want `knob"},
	} {
		_, hard := lever(t, map[string]string{leverTable: c.tsv})
		found := false
		for _, f := range hard {
			found = found || strings.Contains(f.Msg, c.want)
		}
		if !found {
			t.Errorf("%q: %v", c.tsv, hard)
		}
	}
}

// ---- the baseline ----

func TestSetBaseline(t *testing.T) {
	t.Parallel()
	cur := map[string]string{"raw A f:g": "why"}
	if f := judgeSetBaseline("b.txt", "r", "# h\nraw A f:g\twhy\n", nil, cur); len(f) != 0 {
		t.Fatal(f)
	}
	if f := judgeSetBaseline("b.txt", "r", "", nil, cur); len(f) != 1 || !strings.Contains(f[0].Msg, "new key raw A f:g") {
		t.Fatal(f)
	}
	if f := judgeSetBaseline("b.txt", "r", "raw A f:g\twhy\nraw B f:h\twhy\n", nil, cur); len(f) != 1 || f[0].Msg != "stale key raw B f:h" {
		t.Fatal(f)
	}
	mb := "raw B f:h\twhy\n"
	if f := judgeSetBaseline("b.txt", "r", "raw A f:g\twhy\n", &mb, cur); len(f) != 1 || !strings.Contains(f[0].Msg, "line added vs the merge base: raw A f:g") {
		t.Fatal(f)
	}
	for _, bad := range []string{"no tab here\n", "k\t \n", "k\tv\nk\tw\n"} {
		if f := judgeSetBaseline("b.txt", "r", bad, nil, nil); len(f) != 1 {
			t.Errorf("%q: %v", bad, f)
		}
	}
}

// The Rust checks passed on main against these baselines (their finding sets equal the baseline keys), so the Go ports must
// find exactly the baselined keys in the same tree. The parity table of #753 was also run against the Rust gate binary.
func TestRealTreeFindsExactlyTheBaselines(t *testing.T) {
	t.Parallel()
	root := filepath.Join("..", "..")
	if _, err := os.Stat(filepath.Join(root, reuseBaseline)); err != nil {
		t.Skip("no checkout with the integ baselines")
	}
	files, err := mapSourceFromDisk(root)
	if err != nil {
		t.Fatal(err)
	}
	for _, p := range []string{pureTable, leverTable, mapModulesJSON, reuseBaseline, reuseAsmBaseline, leverBaseline} {
		if b, err := os.ReadFile(filepath.Join(root, filepath.FromSlash(p))); err == nil {
			files[p] = normNL(string(b))
		}
	}
	tr := newMemTree(files)
	var ix *sxIndex
	getIx := func() (*sxIndex, error) {
		if ix == nil {
			ix, _ = sxFromTree(context.Background(), tr)
		}
		return ix, nil
	}
	check := func(name, baseline string, run func() (map[string]string, []Finding, error)) {
		cur, hard, err := run()
		if err != nil || hard != nil {
			t.Errorf("%s: %v %v", name, hard, err)
			return
		}
		base, err := parseSetBaseline(files[baseline])
		if err != nil {
			t.Fatal(err)
		}
		for k := range cur {
			if _, ok := base[k]; !ok {
				t.Errorf("%s: new key %s", name, k)
			}
		}
		for k := range base {
			if _, ok := cur[k]; !ok {
				t.Errorf("%s: stale key %s", name, k)
			}
		}
	}
	check("lever", leverBaseline, func() (map[string]string, []Finding, error) {
		c, h, e := leverRun(context.Background(), tr, getIx)
		return c, h, e
	})
	check("reuse", reuseBaseline, func() (map[string]string, []Finding, error) {
		c, h, _, e := reuseRun(context.Background(), tr, "reuse", false, getIx)
		return c, h, e
	})
	check("reuse_asm", reuseAsmBaseline, func() (map[string]string, []Finding, error) {
		c, h, _, e := reuseRun(context.Background(), tr, "reuse_asm", true, getIx)
		return c, h, e
	})
}
