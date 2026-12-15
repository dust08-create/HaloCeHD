package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Tests of the build-stage checks (#749) on canned data: no compiler, no objdump. The real compilers run under
// `-tags real` (gate_real_test.go).

func wide(s string) []byte {
	var b []byte
	for _, c := range []byte(s) {
		b = append(b, c, 0)
	}
	return b
}

// goodImage is shaped like a release: the allowed paths, other strings, no other D: path (the Rust tests' `good`).
func goodImage() []byte {
	v := []byte("MZ\x00\x00some text\x00")
	v = append(v, []byte(`\??\D:\screenshots`+"\x00")...)
	v = append(v, []byte(`\??\C:\other`+"\x00"+`\Device\Harddisk0`+"\x00")...)
	v = append(v, []byte(`\??\D:\halo_hd.ini`+"\x00")...)
	v = append(v, wide(`\??\D:\screenshots`)...)
	return append(v, 0, 0, 0xff, 0x01)
}

func withPath(img []byte, p string) []byte {
	return append(append([]byte{}, img...), append([]byte(p), 0)...)
}

func TestDpathAllowedPaths(t *testing.T) {
	t.Parallel()
	if got := len(dpathScan(goodImage())); got != 3 {
		t.Errorf("good image has %d literals, want 3", got)
	}
	if v := dpathViolations(goodImage(), nil); len(v) != 0 {
		t.Errorf("good image: %v", v)
	}
	img := goodImage()
	for _, ok := range []string{`\??\D:\screenshots\shot0000.bmp`, `\??\D:\screenshots\occ0000.bin`, `\??\D:\`, `\??\D:`} {
		img = withPath(img, ok)
	}
	if v := dpathViolations(img, nil); len(v) != 0 {
		t.Errorf("remap and screenshot literals: %v", v)
	}
}

func TestDpathPlantedPathsFail(t *testing.T) {
	t.Parallel()
	for _, p := range []string{`\??\D:\crash.log`, `\??\D:\debug.log`, `\??\D:\bugs`, `\??\D:\aa`, `\??\D:\screenshotsX`, `\??\D:\foo`, `\??\d:\debug.log`} {
		v := dpathViolations(withPath(goodImage(), p), nil)
		errIf(t, len(v) != 1 || v[0].path != p, "%s: %v", p, v)
	}
	img := append(goodImage(), wide(`\??\D:\bugs`)...)
	img = append(img, 0, 0)
	v := dpathViolations(img, nil)
	errIf(t, len(v) != 1 || !v[0].wide || v[0].path != `\??\D:\bugs`, "utf16: %v", v)
}

func TestDpathDotAndStrayBytes(t *testing.T) {
	t.Parallel()
	for _, bad := range []string{`\??\D:\screenshots\..\debug.log`, `\??\D:\screenshots\.\x`, `\??\D:\screenshots\\x`, `\??\D:\screenshots\x\..`, `\??\D:\screenshots\`} {
		errIf(t, dpathOK(bad), "allowed %s", bad)
	}
	errIf(t, !dpathOK(`\??\D:\screenshots\a\b.bmp`), "a path inside screenshots is allowed")
	for _, tail := range []string{"\x80x", "\tx", "\x01", "\x7f"} {
		for _, base := range []string{`\??\D:\halo_hd.ini`, `\??\D:\screenshots\a`} {
			img := append(goodImage(), []byte(base+tail+"\x00")...)
			v := dpathViolations(img, nil)
			errIf(t, len(v) != 1 || !v[0].dirty || !strings.Contains(v[0].path, `\x`), "%q + %q: %v", base, tail, v)
		}
	}
	end := append(goodImage(), []byte(`\??\D:\halo_hd.ini`)...) // ended by the end of the image: clean
	if v := dpathViolations(end, nil); len(v) != 0 {
		t.Errorf("end of image: %v", v)
	}
	long := append(goodImage(), []byte(`\??\D:\screenshots\`+strings.Repeat("a", 200))...)
	if v := dpathViolations(long, nil); len(v) != 1 {
		t.Errorf("a run over %d bytes: %v", dpathMax, v)
	}
	w := append(goodImage(), wide(`\??\D:\halo_hd.ini`)...)
	w = append(w, 0x41, 0x01, 0, 0)
	if v := dpathViolations(w, nil); len(v) != 1 {
		t.Errorf("a wide literal with a stray high byte: %v", v)
	}
	errIf(t, len(dpathScan(nil)) != 0 || len(dpathScan([]byte(`\??\D`))) != 0, "short images")
}

func TestDpathStockLiteralsAreNotOurs(t *testing.T) {
	t.Parallel()
	stock := append(make([]byte, 8), []byte(`\??\D:\old`+"\x00")...)
	if v := dpathViolations(stock, stock); len(v) != 0 {
		t.Errorf("the stock's own literal at the same offset: %v", v)
	}
	shifted := append(make([]byte, 24), []byte(`\??\D:\old`+"\x00")...)
	if v := dpathViolations(shifted, stock); len(v) != 1 {
		t.Errorf("the same literal at another offset is ours: %v", v)
	}
}

func TestIsaTableParsesAndJudges(t *testing.T) {
	t.Parallel()
	tab, err := parseIsaTable(isaTableTSV)
	if err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		text string
		bad  bool
	}{
		{"movaps (%eax),%xmm0", false},
		{"mulss  %xmm1,%xmm0", false},
		{"cvtsi2ssl 0x4(%esp),%xmm0", false},
		{"cvtps2pi %xmm0,%mm1", false},
		{"cmpltps %xmm1,%xmm0", false},
		{"pause", false},
		{"rep stos %eax,%es:(%edi)", false},
		{"movsl  %ds:(%esi),%es:(%edi)", false}, // the string move is not movsd
		{"paddb  %mm1,%mm0", false},
		{"movq   %mm0,(%eax)", false},
		{"pshufw $0x1b,%mm1,%mm0", false},
		{"mov    %eax,%ebx", false},
		{"mulsd  %xmm1,%xmm0", true},
		{"movsd  (%eax),%xmm0", true},
		{"paddq  %mm1,%mm0", true}, // SSE2 on an mm register
		{"paddb  %xmm1,%xmm0", true},
		{"movd   %eax,%xmm0", true},
		{"movq   %xmm0,(%eax)", true},
		{"pxor   %xmm0,%xmm0", true},
		{"pshufb %mm1,%mm0", true},
		{"movnti %eax,(%ebx)", true},
		{"lfence", true},
		{"popcnt %eax,%ebx", true},
		{"vmovaps %ymm0,%ymm1", true},
		{"vaddps %ymm0,%ymm1,%ymm2", true},
		{"pf2id  %mm0,%mm1", true},
		{"lock cmpxchg %eax,(%ebx)", false},
		{"verr   %ax", false},
	}
	for _, c := range cases {
		mn, ops := isaSplit(c.text)
		if got := tab.judge(mn, ops) != ""; got != c.bad {
			t.Errorf("%q: refused=%v, want %v", c.text, got, c.bad)
		}
	}
	for _, p := range strings.Fields("eq lt le unord neq nlt nle ord") { // no rows: derived from cmpps, cmpss, cmppd, cmpsd
		for suf, want := range map[string]string{"ps": "", "ss": "", "pd": "SSE2", "sd": "SSE2"} {
			got := tab.judge("cmp"+p+suf, "%xmm1,%xmm0")
			errIf(t, got != want, "cmp%s%s: %q, want %q", p, suf, got, want)
		}
	}
	if _, err := parseIsaTable("a\tbad\n"); err == nil {
		t.Error("a short row parses")
	}
	if _, err := parseIsaTable("a\tbad\tx\na\tbad\tx\n"); err == nil {
		t.Error("a mnemonic twice parses")
	}
}

func TestIsaScanC(t *testing.T) {
	t.Parallel()
	tab, _ := parseIsaTable(isaTableTSV)
	dis := `
00001000 <good>:
    1000:	push   %ebp
    1001:	movaps (%eax),%xmm0
    1004:	pause
    1006:	ret
00001010 <bad>:
    1010:	paddb  %xmm1,%xmm0
    1014:	ret
00001020 <cut>:
    1020:	nop
    1021:	(bad)
00002000 <data_after>:
    2000:	paddb  %xmm1,%xmm0
`
	fns := []isaFn{{0x1000, 0x10, "good"}, {0x1010, 8, "bad"}, {0x1020, 4, "cut"}}
	n, hits := tab.scanC(dis, fns)
	errIf(t, n != 8, "%d instructions judged, want 8 (the code outside the functions is data)", n)
	errIf(t, len(hits) != 2 || hits[0].where != "bad" || hits[0].addr != 0x1010 || hits[1].where != "cut" || !hits[1].incomp, "hits %+v", hits)
	if _, hits := tab.scanC("", []isaFn{{0x1000, 4, "empty"}}); len(hits) != 1 || !hits[0].incomp {
		t.Errorf("a function with no decoded instruction is an incomplete scan: %+v", hits)
	}
	fns2 := isaFunctions("003b5000 g     F .all\t00000020 fn_a\n003b5020 l     O .all\t00000004 data\n003b5030 g     F .all\t00000010 fn_b\r\n")
	errIf(t, len(fns2) != 2 || fns2[0].name != "fn_a" || fns2[1].va != 0x3b5030 || fns2[1].size != 0x10, "functions: %+v", fns2)
}

func TestIsaScanAsm(t *testing.T) {
	t.Parallel()
	tab, _ := parseIsaTable(isaTableTSV)
	simd := []byte("3b5000\t0F28C1\tmovaps xmm0, xmm1\n3b5010\t0FD4C1\tpaddq mm0, mm1\nbroken line\n")
	bin, starts, lines := isaAsmChunks(simd)
	fatalIf(t, len(bin) != 8 || len(starts) != 2 || starts[1] != 4 || bin[3] != 0xCC, "chunks: % x %v", bin, starts)
	dis := "   0:\tmovaps %xmm1,%xmm0\n   3:\tint3\n   4:\tpaddq  %mm1,%mm0\n   7:\tint3\n"
	n, hits := tab.scanAsm(dis, starts, lines)
	errIf(t, n != 2 || len(hits) != 1 || hits[0].addr != 0x3b5010 || !hits[0].asm || !strings.Contains(hits[0].where, "paddq"), "%d judged, hits %+v", n, hits)
}

func TestSimdLinesAndDeps(t *testing.T) {
	t.Parallel()
	// every instruction line is kept whatever its source names (a %define hides xmm0 from a text match), data is not
	lst := "     1 00000000 90                      nop\n" +
		"     2 00000001 660F6FC1                movdqa RR, xmm1\n" +
		"     3 00000005 05000000                dd 5\n" +
		"     4 00000009                         lab:\n" +
		"     5 00000009 0FC302              <1> movnti [edx],eax ; comment\n"
	cave := []byte{0x90, 0x66, 0x0F, 0x6F, 0xC1, 5, 0, 0, 0, 0x0F, 0xC3, 0x02}
	got := string(asmCodeChunks(lst, cave, 0x3b5000, 12))
	errIf(t, got != "3b5000\t90\tnop\n3b5001\t660F6FC1\tmovdqa RR, xmm1\n3b5009\t0FC302\t<1> movnti [edx],eax ; comment\n", "asm chunks: %q", got)
	tab, _ := parseIsaTable(isaTableTSV)
	bin, starts, lines := isaAsmChunks([]byte(got))
	dis := "   0:\tnop\n   1:\tint3\n   2:\tmovdqa %xmm1,%xmm0\n   6:\tint3\n   7:\tmovnti %eax,(%edx)\n   a:\tint3\n"
	_ = bin
	if n, hits := tab.scanAsm(dis, starts, lines); n != 3 || len(hits) != 2 {
		t.Errorf("the hidden movdqa and the movnti must both be found: %d %+v", n, hits)
	}
	if _, hits := tab.scanAsm("   0:\tnop\n   1:\tint3\n   2:\t(bad)\n", starts, lines); len(hits) < 2 || !hits[0].incomp {
		t.Errorf("a (bad) and a missing terminator are incomplete scans: %+v", hits)
	}
	root := "C:/Users/me/repo"
	gcc := "C:/Users/me/repo/builds/occ.o: C:/Users/me/repo/src/occ.c \\\r\n c:/users/me/repo/src/helpers.h \\\r\n src/dev/x.h C:/tc/include/stddef.h\n"
	if got := string(depLines(root, gcc)); got != "C:/tc/include/stddef.h\nsrc/dev/x.h\nsrc/helpers.h\nsrc/occ.c\n" {
		t.Errorf("gcc deps: %q", got)
	}
	nasm := "cave.bin: wrap.asm src/halo720.asm src/my\\ file.asm\n"
	if got := string(depLines(root, nasm)); got != "src/halo720.asm\nsrc/my file.asm\nwrap.asm\n" {
		t.Errorf("nasm deps: %q", got)
	}
	if got := string(joinDeps([]byte("a\nb\n"), []byte("b\nc\n"))); got != "a\nb\nc\n" {
		t.Errorf("join: %q", got)
	}
}

func TestSelectPullsInNeeds(t *testing.T) {
	t.Parallel()
	b := &Check{ID: "b", Inputs: []string{"src/**"}}
	d := &Check{ID: "d", Inputs: []string{"never/**"}, Needs: "b"}
	// named: d alone is named, b is needed
	ds := Select([]*Check{b, d}, nil, []string{"d"}, false)
	errIf(t, !ds[0].Run || !strings.Contains(ds[0].Because, "needed by d") || !ds[1].Run, "%+v", ds)
	ds = Select([]*Check{b, d}, []Change{{Status: 'M', Path: "docs/a.md"}}, nil, false)
	errIf(t, ds[0].Run || ds[1].Run, "a docs change selects neither: %+v", ds)
}

func TestRunnerWaitsForNeedsAndSkipsWhenItFailsToFinish(t *testing.T) {
	clk := newFakeClock()
	e := &Env{Clock: clk}
	order := make(chan string, 4)
	a := &Check{ID: "a", Run: func(context.Context, *Env) ([]Finding, error) {
		order <- "a"
		return nil, nil
	}}
	b := &Check{ID: "b", Needs: "a", Run: func(context.Context, *Env) ([]Finding, error) {
		order <- "b"
		return nil, nil
	}}
	rows := runChecks(context.Background(), e, decide(b, a))
	if first := <-order; first != "a" || rows[0].Verdict != VPass || rows[1].Verdict != VPass {
		t.Errorf("a must finish first: %s %+v", first, rows)
	}
	broken := &Check{ID: "a", Run: func(context.Context, *Env) ([]Finding, error) { return nil, errors.New("no tool") }}
	rows = runChecks(context.Background(), e, decide(b, broken))
	errIf(t, rows[0].Verdict != VSkipped || !strings.Contains(rows[0].SkippedBecause, "did not finish") || rows[1].Verdict != VTool, "a dependent of a broken check is skipped: %+v", rows)
}

func TestStageChecks(t *testing.T) {
	t.Parallel()
	ctx := context.Background()
	mk := func(name string, xbe string, used, rs int64, deps string) *flavBuild {
		return &flavBuild{Name: name, A: &artifacts{Xbe: []byte(xbe), CaveUsed: used, CaveRS: rs, AsmUsed: used / 2, OccSize: used - used/2, Deps: []byte(deps)}}
	}
	e := &Env{Clock: newFakeClock()}
	// release identical to main: by tree and by sha
	st := &buildStage{Head: []*flavBuild{mk("release", "X", 0x6c580, 0x6f000, "src/occ.c\nsrc/asm/10.asm\n")}, SameTree: true}
	e.stage.Store(st)
	if fs, err := checkRelease(ctx, e); err != nil || len(fs) != 0 || !strings.Contains(e.takeNotes("release")[0], "identical to main") {
		t.Errorf("same tree: %v %v", fs, err)
	}
	st.SameTree = false
	st.Base = mk("release@main", "X", 0x6c580, 0x6f000, "")
	if _, err := checkRelease(ctx, e); err != nil || !strings.Contains(e.takeNotes("release")[0], "identical to main") {
		t.Errorf("same sha: %v", err)
	}
	st.Base = mk("release@main", "Y", 0x6c500, 0x6f000, "")
	if _, err := checkRelease(ctx, e); err != nil || !strings.Contains(e.takeNotes("release")[0], "+128 B vs main") {
		t.Errorf("delta: %v", err)
	}
	st.Base = &flavBuild{Name: "release@main", Err: errors.New("main does not build")}
	if _, err := checkRelease(ctx, e); err == nil || !strings.Contains(err.Error(), "main does not build") {
		t.Errorf("no main build is a tool error, got %v", err)
	}
	// folders
	if fs, err := checkFolders(ctx, e); err != nil || len(fs) != 0 {
		t.Errorf("folders clean: %v %v", fs, err)
	}
	st.Head[0].A.Deps = []byte("src/occ.c\nsrc/dev/dv_mem.c\nsrc/hal/../playtest/x.h\n")
	if fs, _ := checkFolders(ctx, e); len(fs) != 2 || fs[0].File != "src/dev/dv_mem.c" || fs[1].File != "src/playtest/x.h" {
		t.Errorf("folders: %+v", fs)
	}
	st.Head[0].A.Deps = nil
	if _, err := checkFolders(ctx, e); err == nil {
		t.Error("an empty dependency list must not pass")
	}
	// cave
	st.Head = append(st.Head, &flavBuild{Name: "dev", Err: &caveOverflow{flavour: "dev", used: 0xbb000, room: 0xba000, over: 0x1000}})
	fs, _ := checkCave(ctx, e)
	errIf(t, len(fs) != 1 || !strings.Contains(fs[0].Msg, "dev: cave overflow by 4096 bytes") || !strings.Contains(fs[0].Fix, "D-arch-13"), "cave: %+v", fs)
	if n := e.takeNotes("cave"); len(n) != 1 || !strings.Contains(n[0], "cave release: size 0x6f000, used 0x6c580, free 10880 B") {
		t.Errorf("cave room: %v", n)
	}
	// dpath on a planted literal
	st.Head[0].A.Xbe = withPath(goodImage(), `\??\D:\crash.log`)
	st.Stock = goodImage()
	if fs, _ := checkDpath(ctx, e); len(fs) != 1 || !strings.Contains(fs[0].Msg, "crash.log") {
		t.Errorf("dpath: %+v", fs)
	}
	// the stage is a tool problem when the build check did not store it
	if _, err := checkDpath(ctx, &Env{}); err == nil {
		t.Error("no stage must be a tool error")
	}
}

func TestFoldersPathRules(t *testing.T) {
	t.Parallel()
	e := &Env{Clock: newFakeClock()}
	st := &buildStage{Root: "C:/repo", Head: []*flavBuild{{Name: "release", A: &artifacts{}}}}
	e.stage.Store(st)
	run := func(deps string) error {
		st.Head[0].A.Deps = []byte(deps)
		_, err := checkFolders(context.Background(), e)
		return err
	}
	if err := run("C:/tc/include/stddef.h\n"); err == nil || !strings.Contains(err.Error(), "none of the") {
		t.Errorf("no src/ entry must be a tool error, got %v", err)
	}
	if err := run("src/occ.c\nD:/other/clone/src/dev/x.h\n"); err == nil || !strings.Contains(err.Error(), "absolute path") {
		t.Errorf("an absolute path with /src/ in it must be a tool error, got %v", err)
	}
	if err := run("src/occ.c\nC:/tc/include/stddef.h\n"); err != nil {
		t.Errorf("a toolchain header outside the checkout is fine: %v", err)
	}
}

func TestIsaRefusesAnEmptyAsmScan(t *testing.T) {
	t.Parallel()
	fb := &flavBuild{Name: "release", A: &artifacts{Elf: []byte("elf")}}
	tab, _ := parseIsaTable(isaTableTSV)
	if _, _, err := isaFlavour(context.Background(), tab, fb); err == nil || !strings.Contains(err.Error(), "empty asm scan") {
		t.Errorf("no asm lines must not pass: %v", err)
	}
	if n, hits := tab.scanAsm("", nil, nil); n != 0 || len(hits) != 0 {
		t.Errorf("nothing decoded: %d %v", n, hits)
	}
}

func TestErrorLinesFindsTheErrorUnderTheWarnings(t *testing.T) {
	t.Parallel()
	msg := "gcc failed: exit status 1\nIn file included from a.c:1:\na.c:3:5: warning: x\n  3 | int y;\na.c:9:1: error: expected expression\nld: undefined reference to `foo'"
	if got := errorLines(msg, 6); got != "a.c:9:1: error: expected expression | ld: undefined reference to `foo'" {
		t.Errorf("%q", got)
	}
	if got := errorLines("one\ntwo", 6); got != "one | two" {
		t.Errorf("no error line: %q", got)
	}
}

func TestCacheKeepsGateArtifactsAndPrunesStaleTemps(t *testing.T) {
	t.Setenv("H7_CACHE", t.TempDir())
	c := openCache()
	a := &artifacts{Xbe: []byte("x"), Map: []byte("m"), Syms: []byte("s"), Elf: []byte("elf"), Simd: []byte("simd"), Deps: []byte("src/a.c\n"), CaveUsed: 1}
	c.put("k", a)
	g := c.get("k")
	fatalIf(t, g == nil || string(g.Elf) != "elf" || string(g.Simd) != "simd" || string(g.Deps) != "src/a.c\n", "round trip: %+v", g)
	stale, fresh := filepath.Join(c.dir, "put-stale"), filepath.Join(c.dir, "put-fresh")
	os.Mkdir(stale, 0o755)
	os.Mkdir(fresh, 0o755)
	old := time.Now().Add(-2 * time.Hour)
	os.Chtimes(stale, old, old)
	c.prune()
	if _, err := os.Stat(stale); err == nil {
		t.Error("a put-* directory older than an hour survived the prune")
	}
	if _, err := os.Stat(fresh); err != nil {
		t.Error("a fresh put-* directory (another run's) was removed")
	}
}
