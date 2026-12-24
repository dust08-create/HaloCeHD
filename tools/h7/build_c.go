package main

import (
	"cmp"
	"context"
	"errors"
	"os"
	"path"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
)

// The C module (git:archive/gate-pre-h7:gate/crates/build/src/cmod.rs `build`): compile src/occ.c (Pentium III: MMX + SSE1) and the strict
// layer objects and link them flat at OCC_VA inside the cave -> <gen>/occ.bin + <gen>/occ_syms.inc (nasm equates
// OCC_<name>). The flags, sources and offsets come from src/recipe (info.go); the order of the steps, the linker
// script and the equates file are the build's own and must stay byte for byte what h720-build writes (the S3 matrix).

// toolchain is the compiler and its optimization override (H720_CC, H720_COPT; the compiler-matrix H720_CEXTRA / H720_LDEXTRA are retired).
type toolchain struct {
	probe    toolProbe
	cc, copt string
}

func newToolchain(r *Recipe, lookup func(string) (string, bool)) *toolchain {
	p := realProbe()
	p.env = lookup
	v, _ := lookup("H720_COPT")
	return &toolchain{probe: p, cc: toolProg("cc", p), copt: cmp.Or(v, r.defaultCopt())}
}

func (t *toolchain) prog(kind string) string { return toolProg(kind, t.probe) }

func dashD(defines []string) []string {
	out := make([]string, len(defines))
	for i, d := range defines {
		out[i] = "-D" + d
	}
	return out
}

// runTool runs argv and returns its stdout; a failure carries the command and what it printed.
func runTool(ctx context.Context, dir string, argv ...string) (string, error) {
	so, se, err := runCmd(ctx, dir, nil, argv[0], argv[1:]...)
	if err != nil {
		if ctx.Err() != nil {
			return "", ctx.Err()
		}
		return "", xef("%s failed: %v\n%s%s", filepath.Base(argv[0]), err, trimS(se), trimS(so))
	}
	return normNL(string(so)), nil
}

// firstLine is the first line of a tool's version output (the manifest records it).
func (t *toolchain) firstLine(ctx context.Context, kind string, args ...string) (string, error) {
	so, _, err := runCmd(ctx, "", nil, t.prog(kind), args...)
	if err != nil && len(so) == 0 {
		return "", xef("%s: %v", t.prog(kind), err)
	}
	l, _, _ := strings.Cut(normNL(string(so)), "\n")
	return strings.TrimSpace(l), nil
}

// cmodSpec is what one C module build needs.
type cmodSpec struct {
	r        *Recipe
	tc       *toolchain
	root     string // forward slashes
	defines  []string
	opt      string
	flavour  string   // for the overflow message
	bootVA   int64    // #900: where the boot-only section H7BOOT sits (0: none): src/dev/boot_sec.c is compiled as a second object and linked there; .boot is cut out of occ.bin into boot.bin
	covFiles []string // #1099 slice 2a: repo-relative .c files to instrument with -fsanitize-coverage=trace-pc (dev/TELEM only; empty: no coverage object, release/playtest byte-identical)
}

func genPath(dir, name string) string { return filepath.ToSlash(filepath.Join(dir, name)) }

// covBranchFlags instrument one object for #1099 slice 2a branch coverage:
// trace-pc call sites plus -g1 line tables in occ.elf (0 B in occ.bin) so xbx
// can addr2line the PCs dv_cov_tbl records. DEV_COV_BRANCH arms src/dev/cov_pc.c.
// -fno-optimize-sibling-calls (#1227) is mandatory: a tail-call `jmp __sanitizer_cov_trace_pc`
// would make dv_cov_record read the CALLER's return address and NOP out the caller's `call <func>`.
var covBranchFlags = []string{"-fsanitize-coverage=trace-pc", "-fno-optimize-sibling-calls", "-g1", "-DDEV_COV_BRANCH"}

// covPlan validates covFiles against the layer sources and splits it into the
// layer paths to instrument individually and whether the occ unity TU must be
// instrumented. A covFile that is not a layer source lives inside the unity
// TU (src/*.c included by occ.c), so there is no per-file object to flag:
// the whole TU is instrumented and xbx restricts reporting to the changed
// lines. Sites self-disarm after one hit (cov_pc.c), so the runtime cost is
// bounded; the cave-size cost is not, and the existing maxSize check in
// build is what refuses an over-full cave. Coverage is dev-only: without
// TELEM in defines this is an error, never a silent release change.
func covPlan(covFiles []string, layerPaths []string, defines []string) (layerCov map[string]bool, occCov bool, err error) {
	if len(covFiles) == 0 {
		return nil, false, nil
	}
	if !slices.Contains(defines, "TELEM") {
		return nil, false, errors.New("branch coverage (--cov-branch) is dev-only: TELEM is not defined for this flavour")
	}
	layers := map[string]bool{}
	for _, p := range layerPaths {
		layers[p] = true
	}
	layerCov = map[string]bool{}
	for _, f := range covFiles {
		f = path.Clean(strings.ReplaceAll(strings.TrimSpace(f), "\\", "/"))
		if f == "" || f == "." || !strings.HasSuffix(f, ".c") || strings.HasPrefix(f, "/") || strings.HasPrefix(f, "..") || strings.Contains(f, "/..") {
			return nil, false, xef("branch coverage: %q is not a repo-relative .c path", f)
		}
		if layers[f] {
			layerCov[f] = true
		} else {
			occCov = true
		}
	}
	return layerCov, occCov, nil
}

// parseAsmFileDirective parses `.file <id> "<p>" ["<name>"] [md5 ...]` with proper C-string unquoting (#1227).
func parseAsmFileDirective(tr string) (id, filePath string, ok bool) {
	rest := strings.TrimSpace(strings.TrimPrefix(tr, ".file"))
	sp := strings.IndexAny(rest, " \t")
	if sp <= 0 {
		return "", "", false
	}
	id, rest = rest[:sp], strings.TrimSpace(rest[sp:])
	var qs []string
	for len(rest) > 0 && len(qs) < 2 {
		if rest[0] != '"' {
			break
		}
		i := 1
		for i < len(rest) {
			if rest[i] == '\\' && i+1 < len(rest) {
				i += 2
				continue
			}
			if rest[i] == '"' {
				break
			}
			i++
		}
		if i >= len(rest) {
			return "", "", false
		}
		uq, err := strconv.Unquote(rest[:i+1])
		if err != nil {
			uq = rest[1:i]
		}
		qs = append(qs, uq)
		rest = strings.TrimSpace(rest[i+1:])
	}
	if len(qs) == 0 {
		return "", "", false
	}
	p := qs[0]
	if len(qs) == 2 {
		p = qs[0] + "/" + qs[1]
	}
	return id, path.Clean(strings.ReplaceAll(p, "\\", "/")), true
}

// filterOccCovAsm strips __sanitizer_cov_trace_pc calls outside want from GCC -S -g1 assembly (#1227).
// Keeps unity-TU occ.c coverage scoped strictly to requested files so cave size stays within 0xBA000 and boot/DPC code is untouched.
func filterOccCovAsm(asm string, want map[string]bool) (string, error) {
	var out strings.Builder
	out.Grow(len(asm))
	wantID := map[string]bool{}
	curWant := false
	kept := 0
	matchPath := func(p string) bool {
		for w := range want {
			w = path.Clean(strings.ReplaceAll(w, "\\", "/"))
			base := strings.TrimPrefix(w, "src/")
			if p == w || strings.HasSuffix(p, "/"+w) || p == base || strings.HasSuffix(p, "/"+base) {
				return true
			}
		}
		return false
	}
	for line := range strings.SplitSeq(asm, "\n") {
		tr := strings.TrimSpace(line)
		switch {
		case strings.HasPrefix(tr, ".file ") || strings.HasPrefix(tr, ".file\t"):
			if id, p, ok := parseAsmFileDirective(tr); ok && matchPath(p) {
				wantID[id] = true
			}
		case strings.HasPrefix(tr, ".loc ") || strings.HasPrefix(tr, ".loc\t"):
			if f := strings.Fields(tr); len(f) >= 2 {
				curWant = wantID[f[1]]
			}
		case strings.HasPrefix(tr, ".section") || strings.HasPrefix(tr, ".size"):
			curWant = false
		case strings.HasPrefix(tr, "call") && strings.Contains(tr, "__sanitizer_cov_trace_pc"):
			if !curWant {
				continue
			}
			kept++
		}
		out.WriteString(line)
		out.WriteByte('\n')
	}
	if len(want) > 0 && (len(wantID) == 0 || kept == 0) {
		return "", xef("branch coverage: filterOccCovAsm kept %d trace-pc sites (%d matched .file IDs) for %v", kept, len(wantID), want)
	}
	return out.String(), nil
}

// build compiles and links the C module into gdir; the returned size is its virtual (RAM) size including the
// NOLOAD .bss, which occ.bin does not carry (the .cave loader zero-fills [RawSize, VirtualSize), #843). maxSize
// is the room that virtual size must fit.
func (c *cmodSpec) build(ctx context.Context, gdir string, maxSize int64) (int64, error) {
	r := c.r
	off := r.occOff(c.defines)
	va := r.Image.Org + off
	if err := os.MkdirAll(gdir, 0o755); err != nil {
		return 0, err
	}
	o, elf, binf, ld := genPath(gdir, "occ.o"), genPath(gdir, "occ.elf"), genPath(gdir, "occ.bin"), genPath(gdir, "occ.ld")
	if err := os.WriteFile(ld, []byte(occLinkScript(c.bootVA, va)), 0o644); err != nil {
		return 0, err
	}
	cflags := r.cflags(c.tc.cc, c.tc.copt, nil, c.opt)
	cc := append([]string{c.tc.cc}, cflags...)
	cc = append(cc, dashD(c.defines)...)
	var layerPaths []string
	for _, ls := range r.layerSources() {
		layerPaths = append(layerPaths, ls.Path)
	}
	layerCov, occCov, err := covPlan(c.covFiles, layerPaths, c.defines)
	if err != nil {
		return 0, err
	}
	var bootCC, covCC, link []string
	if len(c.covFiles) > 0 {
		// The coverage sink is its own object, compiled without the sanitizer
		// flag (it must not instrument itself) and linked only for coverage
		// builds; no occ.c include line is needed. occ.elf already lands in
		// gdir for addr2line; -g1 above is what gives it line tables.
		co := genPath(gdir, "cov_pc.o")
		covCC = append(append([]string(nil), cc...), "-DDEV_COV_BRANCH", "-c", c.root+"/src/dev/cov_pc.c", "-o", co)
		link = append(link, co)
	}
	if c.bootVA != 0 {
		bo := genPath(gdir, "boot_sec.o")
		bootCC = append(append([]string(nil), cc...), "-I", gdir, "-c", c.root+"/src/dev/boot_sec.c", "-o", bo)
		link = append(link, bo)
		cc = append(cc, xsp("-DBOOT_VA=0x%x", c.bootVA))
	}
	occAsm := ""
	if occCov {
		cc = append(cc, covBranchFlags...)
		occAsm = genPath(gdir, "occ.s")
		cc = append(cc, "-I", gdir, "-MD", "-MF", o+".d", "-S", c.root+"/"+r.occSource(), "-o", occAsm)
	} else {
		cc = append(cc, "-I", gdir, "-MD", "-MF", o+".d", "-c", c.root+"/"+r.occSource(), "-o", o) // -MD: the files it opens (#749, the folders check)
	}

	// occ.c and every layer source compile at the same time; the archive and the link keep the recipe's order.
	extra := [][]string{cc}
	if bootCC != nil {
		extra = append(extra, bootCC)
	}
	if covCC != nil {
		extra = append(extra, covCC)
	}
	lib, feats, _, err := compileLayersCov(ctx, r, c.tc, c.root, gdir, cflags, c.defines, true, nil, layerCov, extra...)
	if err != nil {
		return 0, err
	}
	if occAsm != "" {
		raw, err := os.ReadFile(occAsm)
		if err != nil {
			return 0, err
		}
		want := map[string]bool{}
		for _, f := range c.covFiles {
			f = path.Clean(strings.ReplaceAll(strings.TrimSpace(f), "\\", "/"))
			if !layerCov[f] {
				want[f] = true
			}
		}
		filtered, err := filterOccCovAsm(string(raw), want)
		if err != nil {
			return 0, err
		}
		if err := os.WriteFile(occAsm, []byte(filtered), 0o644); err != nil {
			return 0, err
		}
		if _, err := runTool(ctx, "", c.tc.cc, "-m32", "-c", occAsm, "-o", o); err != nil {
			return 0, err
		}
	}
	link = append(link, feats...)
	ldCmd := append([]string{c.tc.prog("ld"), "-m", "elf_i386", "-T", ld, "-o", elf, o}, append(link, lib)...)
	if _, err := runTool(ctx, "", ldCmd...); err != nil {
		return 0, err
	}
	if _, err := runTool(ctx, "", c.tc.prog("objcopy"), "-O", "binary", "-R", ".boot", "-R", ".bss", "--set-section-flags", ".all=alloc,load,contents", elf, binf); err != nil {
		return 0, err
	}
	if bootCC != nil {
		if _, err := runTool(ctx, "", c.tc.prog("objcopy"), "-O", "binary", "-j", ".boot", elf, genPath(gdir, "boot.bin")); err != nil {
			return 0, err
		}
	}
	st, err := os.Stat(binf)
	if err != nil {
		return 0, err
	}
	nm, err := runTool(ctx, "", c.tc.prog("nm"), elf)
	if err != nil {
		return 0, err
	}
	mem, err := occMemSize(nm, va, st.Size())
	if err != nil {
		return 0, err
	}
	if mem > maxSize {
		return 0, &caveOverflow{flavour: c.flavour, used: mem, room: maxSize, what: "occ module too big"}
	}
	// OCC_SIZE is the virtual size, not len(occ.bin): the asm layout after the C module (asm_bss_start) must
	// stay past the C .bss even though those bytes are no longer in the file.
	return mem, os.WriteFile(genPath(gdir, "occ_syms.inc"), []byte(symsInc(off, va, mem, nm)), 0o644)
}

// occLinkScript is the occ.elf linker script: the boot object's sections go to .boot at its own address (its
// entry, .text.boot_entry, is the first byte: the cave calls BOOT_VA, and its .bss/COMMON are claimed there
// first); the cave C module is .all (initialized: text, rodata, data) followed by a NOLOAD .bss (the remaining
// .bss*/COMMON), so occ.bin carries no zero pages and no 66 90 alignment padding from inside .bss. The
// _occ_bss_start and _occ_bss_end bound the virtual .bss for occMemSize, caveBssCheck, and entry zeroing.
func occLinkScript(bootVA, va int64) string {
	boot := ""
	if bootVA != 0 {
		boot = xsp(".boot 0x%x : { *boot_sec.o(.text.boot_entry) *boot_sec.o(.text* .rodata* .data* .bss* COMMON) } ", bootVA)
	}
	return xsp("SECTIONS { %s. = 0x%x; .all : { *(.text*) *(.rodata*) *(.data*) } .bss (NOLOAD) : { *(.bss*) *(COMMON) } _occ_bss_start = ADDR(.bss); _occ_bss_end = ADDR(.bss) + SIZEOF(.bss); /DISCARD/ : { *(.comment) *(.note*) *(.eh_frame*) } }\n", boot, va)
}

// occMemSize is the C module's virtual size from `nm` output: _occ_bss_end - va, at least the initialized
// occ.bin size blob (an orphan initialized section can land past an empty .bss). A missing symbol is an error,
// never a silent fall back to blob: that would let the C .bss grow into asm_bss_start unchecked.
func occMemSize(nm string, va, blob int64) (int64, error) {
	for _, a := range mapParseNm(nm) {
		if a.name == "_occ_bss_end" && int64(a.addr) >= va {
			return max(blob, int64(a.addr)-va), nil
		}
	}
	return 0, errors.New("nm has no _occ_bss_end at or above the module VA: the C .bss is unbounded")
}

// occSource is the path of the one translation unit (role occ in sources.tsv).
func (r *Recipe) occSource() string {
	for _, s := range r.Sources {
		if s.Role == "occ" {
			return s.Path
		}
	}
	return "src/occ.c"
}

// compileLayers compiles extra commands plus every layer source concurrently, archives hal
// objects into libhal.a, and returns (libhal, featureObjs, layerObjs, error).
func compileLayers(ctx context.Context, r *Recipe, tc *toolchain, root, gdir string, cflags, defines []string, dep bool, sem chan struct{}, extra ...[]string) (string, []string, []string, error) {
	return compileLayersCov(ctx, r, tc, root, gdir, cflags, defines, dep, sem, nil, extra...)
}

// compileLayersCov is compileLayers with #1099 slice 2a branch coverage:
// layer sources named in layerCov also get covBranchFlags; every other
// object is compiled exactly as before.
func compileLayersCov(ctx context.Context, r *Recipe, tc *toolchain, root, gdir string, cflags, defines []string, dep bool, sem chan struct{}, layerCov map[string]bool, extra ...[]string) (string, []string, []string, error) {
	layers := r.layerSources()
	objs := make([]string, len(layers))
	cmds := append([][]string(nil), extra...)
	for i, s := range layers {
		stem := strings.ReplaceAll(s.Path, "/", "_")
		objs[i] = genPath(gdir, stem[:len(stem)-2]+".o")
		cmd := r.layerFlags(tc.cc, cflags, s, defines, root)
		if layerCov[s.Path] {
			cmd = append(cmd, covBranchFlags...)
		}
		if dep {
			cmd = append(cmd, "-MD", "-MF", objs[i]+".d")
		}
		cmds = append(cmds, append(cmd, "-c", root+"/"+s.Path, "-o", objs[i]))
	}
	errs := make([]error, len(cmds))
	var wg sync.WaitGroup
	cctx, cancel := context.WithCancel(ctx)
	defer cancel()
	for i, cmd := range cmds {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if sem != nil {
				sem <- struct{}{}
				defer func() { <-sem }()
			}
			if _, errs[i] = runTool(cctx, "", cmd...); errs[i] != nil {
				cancel()
			}
		}()
	}
	wg.Wait()
	if err := firstError(ctx, errs); err != nil {
		return "", nil, nil, err
	}
	lib := genPath(gdir, "libhal.a")
	os.Remove(lib)
	ar := []string{tc.prog("ar"), "rcs", lib}
	var feats []string
	for i, s := range layers {
		if s.Role == "hal" {
			ar = append(ar, objs[i])
		} else {
			feats = append(feats, objs[i])
		}
	}
	if _, err := runTool(ctx, "", ar...); err != nil {
		return "", nil, nil, err
	}
	return lib, feats, objs, nil
}

// symsInc is the occ_syms.inc equates from `nm` output. The first line names the old builder: the .syms file the build
// installs is this text, kept byte for byte.
func symsInc(off, va, size int64, nm string) string {
	var s strings.Builder
	xfp(&s, "; generated by tools/build_c.py\nOCC_OFF equ 0x%x\nOCC_VA equ 0x%x\nOCC_SIZE equ 0x%x\n", off, va, size)
	seen := map[string]bool{} // the boot object's local names may repeat a name of the cave (nm -n lists the cave first): the cave's equate stays
	for _, a := range mapParseNm(nm) {
		ok := strings.IndexByte("TtDdBbRr", a.typ) >= 0
		for i := range len(a.name) {
			ok = ok && isASCIIWord(a.name[i]) // UTF-8 bytes of other characters are >= 0x80: never a word byte; '.' drops .LC0
		}
		if ok && !seen[a.name] {
			seen[a.name] = true
			xfp(&s, "OCC_%s equ 0x%08x\n", a.name, a.addr)
		}
	}
	return s.String()
}

// firstError is the first real failure of a set of steps: a step that only saw its siblings' cancellation (or the
// run's own timeout) is noise, even when the context it is given has been cancelled by a failing sibling (#752: a compile
// error was reported as "interrupted"). Only when no step has a real error does the ended context answer.
func firstError(ctx context.Context, errs []error) error {
	for _, e := range errs {
		if e != nil && !errors.Is(e, context.Canceled) && !errors.Is(e, context.DeadlineExceeded) {
			return e
		}
	}
	if ctx.Err() != nil {
		return ctxCause(ctx)
	}
	return cmp.Or(errs...)
}

// ctxEnded is why a run's context ended; it wraps the context error, so a caller's errors.Is sees a cancellation.
type ctxEnded struct {
	msg   string
	cause error
}

func (e ctxEnded) Error() string { return e.msg }
func (e ctxEnded) Unwrap() error { return e.cause }

// ctxCause names why a run's context ended.
func ctxCause(ctx context.Context) error {
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return ctxEnded{"timed out (--timeout): the running tools were killed", context.DeadlineExceeded}
	}
	return ctxEnded{"interrupted: the running tools were killed", context.Canceled}
}
