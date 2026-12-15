package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
)

// The C module (git:archive/gate-pre-h7:gate/crates/build/src/cmod.rs `build`): compile src/occ.c (Pentium III: MMX + SSE1) and the strict
// layer objects and link them flat at OCC_VA inside the cave -> <gen>/occ.bin + <gen>/occ_syms.inc (nasm equates
// OCC_<name>). The flags, sources and offsets come from src/recipe (info.go); the order of the steps, the linker
// script and the equates file are the build's own and must stay byte for byte what h720-build writes (the S3 matrix).

// toolchain is the compiler and the legacy compiler-matrix environment (H720_CC, H720_COPT, H720_CEXTRA, H720_LDEXTRA).
type toolchain struct {
	probe    toolProbe
	cc, copt string
	cextra   []string
	ldextra  []string
}

func newToolchain(r *Recipe, lookup func(string) (string, bool)) *toolchain {
	p := realProbe()
	p.env = lookup
	get := func(k string) string { v, _ := lookup(k); return v }
	t := &toolchain{probe: p, cc: toolProg("cc", p), copt: get("H720_COPT"), cextra: strings.Fields(get("H720_CEXTRA")), ldextra: strings.Fields(get("H720_LDEXTRA"))}
	if t.copt == "" {
		for _, c := range r.CFlags {
			if c.OptSlot {
				t.copt = c.Flag
			}
		}
	}
	return t
}

func (t *toolchain) prog(kind string) string { return toolProg(kind, t.probe) }

// text is a tool's stdout as text: the CR LF of a Windows tool is LF.
func text(b []byte) string { return strings.ReplaceAll(string(b), "\r\n", "\n") }

// runTool runs argv and returns its stdout; a failure carries the command and what it printed.
func runTool(ctx context.Context, dir string, argv ...string) (string, error) {
	so, se, err := runCmd(ctx, dir, nil, argv[0], argv[1:]...)
	if err != nil {
		if ctx.Err() != nil {
			return "", ctx.Err()
		}
		return "", fmt.Errorf("%s failed: %v\n%s%s", filepath.Base(argv[0]), err, strings.TrimSpace(string(se)), strings.TrimSpace(string(so)))
	}
	return text(so), nil
}

// firstLine is the first line of a tool's version output (the manifest records it).
func (t *toolchain) firstLine(ctx context.Context, kind string, args ...string) (string, error) {
	so, _, err := runCmd(ctx, "", nil, t.prog(kind), args...)
	if err != nil && len(so) == 0 {
		return "", fmt.Errorf("%s: %v", t.prog(kind), err)
	}
	l, _, _ := strings.Cut(text(so), "\n")
	return strings.TrimSpace(l), nil
}

// cmodSpec is what one C module build needs.
type cmodSpec struct {
	r       *Recipe
	tc      *toolchain
	root    string // forward slashes
	defines []string
	opt     string
	flavour string // for the overflow message
	bootVA  int64  // #900: where the boot-only section H7BOOT sits (0: none): src/dev/boot_sec.c is compiled as a second object and linked there; .boot is cut out of occ.bin into boot.bin
}

// build compiles and links the C module into gdir; the returned size is occ.bin's. maxSize is the room.
func (c *cmodSpec) build(ctx context.Context, gdir string, maxSize int64) (int64, error) {
	r := c.r
	off := r.occOff(c.defines)
	va := r.Image.Org + off
	if err := os.MkdirAll(gdir, 0o755); err != nil {
		return 0, err
	}
	j := func(n string) string { return filepath.ToSlash(filepath.Join(gdir, n)) }
	o, elf, binf, ld := j("occ.o"), j("occ.elf"), j("occ.bin"), j("occ.ld")
	boot := ""
	if c.bootVA != 0 { // the boot object's sections go to .boot at its own address; its entry (.text.boot_entry) is the first byte: the cave calls BOOT_VA
		boot = fmt.Sprintf(".boot 0x%x : { *boot_sec.o(.text.boot_entry) *boot_sec.o(.text* .rodata* .data* .bss* COMMON) } ", c.bootVA)
	}
	script := fmt.Sprintf("SECTIONS { %s. = 0x%x; .all : { *(.text*) *(.rodata*) *(.data*) *(.bss*) *(COMMON) } /DISCARD/ : { *(.comment) *(.note*) *(.eh_frame*) } }\n", boot, va)
	if err := os.WriteFile(ld, []byte(script), 0o644); err != nil {
		return 0, err
	}
	cflags := r.cflags(c.tc.cc, c.tc.copt, c.tc.cextra, c.opt)
	defs := make([]string, len(c.defines))
	for i, d := range c.defines {
		defs[i] = "-D" + d
	}
	cc := append([]string{c.tc.cc}, cflags...)
	cc = append(cc, defs...)
	var bootCC []string
	if c.bootVA != 0 {
		bootCC = append(append([]string(nil), cc...), "-I", gdir, "-c", c.root+"/src/dev/boot_sec.c", "-o", j("boot_sec.o"))
		cc = append(cc, fmt.Sprintf("-DBOOT_VA=0x%x", c.bootVA))
	}
	cc = append(cc, "-I", gdir, "-MD", "-MF", o+".d", "-c", c.root+"/"+r.occSource(), "-o", o) // -MD: the files it opens (#749, the folders check)

	// occ.c and every layer source compile at the same time; the archive and the link keep the recipe's order.
	layers := r.layerSources()
	objs := make([]string, len(layers))
	var wg sync.WaitGroup
	errs := make([]error, len(layers)+2)
	// the first failure cancels the sibling compiles (their process trees are killed)
	cctx, cancel := context.WithCancel(ctx)
	defer cancel()
	step := func(k int, argv []string) {
		defer wg.Done()
		if _, errs[k] = runTool(cctx, "", argv...); errs[k] != nil {
			cancel()
		}
	}
	wg.Add(1)
	go step(0, cc)
	if bootCC != nil {
		wg.Add(1)
		go step(len(layers)+1, bootCC)
	}
	for i, s := range layers {
		stem := strings.ReplaceAll(s.Path, "/", "_")
		objs[i] = j(stem[:len(stem)-2] + ".o")
		cmd := append(r.layerFlags(c.tc.cc, cflags, s, c.defines, c.root), "-MD", "-MF", objs[i]+".d", "-c", c.root+"/"+s.Path, "-o", objs[i])
		wg.Add(1)
		go step(i+1, cmd)
	}
	wg.Wait()
	if err := firstError(ctx, errs); err != nil {
		return 0, err
	}
	lib := j("libhal.a")
	os.Remove(lib)
	ar := []string{c.tc.prog("ar"), "rcs", lib}
	var link []string
	for i, s := range layers {
		if s.Role == "hal" {
			ar = append(ar, objs[i])
		} else {
			link = append(link, objs[i])
		}
	}
	if _, err := runTool(ctx, "", ar...); err != nil {
		return 0, err
	}
	ldCmd := append([]string{c.tc.prog("ld"), "-m", "elf_i386"}, c.tc.ldextra...)
	ldCmd = append(ldCmd, "-T", ld, "-o", elf, o)
	ldCmd = append(ldCmd, link...)
	ldCmd = append(ldCmd, lib)
	if bootCC != nil {
		ldCmd = append(ldCmd, j("boot_sec.o"))
	}
	if _, err := runTool(ctx, "", ldCmd...); err != nil {
		return 0, err
	}
	if _, err := runTool(ctx, "", c.tc.prog("objcopy"), "-O", "binary", "-R", ".boot", "--set-section-flags", ".all=alloc,load,contents", elf, binf); err != nil {
		return 0, err
	}
	if bootCC != nil {
		if _, err := runTool(ctx, "", c.tc.prog("objcopy"), "-O", "binary", "-j", ".boot", elf, j("boot.bin")); err != nil {
			return 0, err
		}
	}
	st, err := os.Stat(binf)
	if err != nil {
		return 0, err
	}
	blob := st.Size()
	if blob > maxSize {
		return 0, &caveOverflow{flavour: c.flavour, used: blob, room: maxSize, over: blob - maxSize, what: "occ.bin too big"}
	}
	nm, err := runTool(ctx, "", c.tc.prog("nm"), elf)
	if err != nil {
		return 0, err
	}
	return blob, os.WriteFile(j("occ_syms.inc"), []byte(symsInc(off, va, blob, nm)), 0o644)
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

// symsInc is the occ_syms.inc equates from `nm` output. The first line names the old builder: the .syms file the build
// installs is this text, kept byte for byte.
func symsInc(off, va, size int64, nm string) string {
	var s strings.Builder
	fmt.Fprintf(&s, "; generated by tools/build_c.py\nOCC_OFF equ 0x%x\nOCC_VA equ 0x%x\nOCC_SIZE equ 0x%x\n", off, va, size)
	hex := func(c byte) bool { return c >= '0' && c <= '9' || c >= 'a' && c <= 'f' }
	seen := map[string]bool{} // the boot object's local names may repeat a name of the cave (nm -n lists the cave first): the cave's equate stays
	for _, l := range strings.Split(nm, "\n") {
		if len(l) <= 11 || l[8] != ' ' || l[10] != ' ' || !strings.ContainsRune("TtDdBbRr", rune(l[9])) {
			continue
		}
		ok := true
		for i := 0; i < 8; i++ {
			ok = ok && hex(l[i])
		}
		name := l[11:]
		if !ok || name == "" || strings.HasPrefix(name, ".") {
			continue
		}
		for _, ch := range name {
			ok = ok && (ch == '_' || ch >= '0' && ch <= '9' || ch >= 'a' && ch <= 'z' || ch >= 'A' && ch <= 'Z')
		}
		if ok && !seen[name] {
			seen[name] = true
			fmt.Fprintf(&s, "OCC_%s equ 0x%s\n", name, l[:8])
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
	for _, e := range errs {
		if e != nil {
			return e
		}
	}
	return nil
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
