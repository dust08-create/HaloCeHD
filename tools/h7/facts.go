package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
)

// cFacts is what objdump says of the linked C module of one build (#913, #866 section 6): the symbol table and the
// disassembly, made once per run and shared by isa, devcost, pagecost and dev-cap.
type cFacts struct {
	once        sync.Once
	Symtab, Dis string
	Fns         []isaFn // the function symbols of the C module, by address
	err         error
}

// inSection is the part of the disassembly dis that objdump printed under `Disassembly of section sec:`.
func inSection(dis, sec string) string {
	var keep []string
	in := false
	for _, l := range strings.Split(dis, "\n") {
		if strings.HasPrefix(l, "Disassembly of section ") {
			in = strings.TrimSuffix(strings.TrimSpace(strings.TrimPrefix(l, "Disassembly of section ")), ":") == sec
		}
		if in {
			keep = append(keep, l)
		}
	}
	return strings.Join(keep, "\n")
}

// facts reads the C module of fb (the build's .elf) with the build's own objdump.
func (fb *flavBuild) facts(ctx context.Context) (*cFacts, error) {
	f := &fb.cf
	f.once.Do(func() {
		if len(fb.A.Elf) == 0 {
			f.err = errors.New("the build left no linked C module (cache entry without elf; rebuild with --no-cache)")
			return
		}
		dir, err := os.MkdirTemp("", "h7-facts-")
		if err != nil {
			f.err = err
			return
		}
		defer os.RemoveAll(dir)
		elf := filepath.ToSlash(filepath.Join(dir, "occ.elf"))
		if f.err = os.WriteFile(elf, fb.A.Elf, 0o644); f.err != nil {
			return
		}
		od, e2 := fb.sp.tc.prog("objdump"), error(nil)
		var wg sync.WaitGroup
		wg.Add(1)
		go func() { defer wg.Done(); f.Dis, e2 = runTool(ctx, "", od, "-d", "--no-show-raw-insn", elf) }()
		f.Symtab, f.err = runTool(ctx, "", od, "-t", elf)
		wg.Wait()
		if f.err = errors.Join(f.err, e2); f.err == nil {
			f.Fns = isaFunctions(f.Symtab)
		}
	})
	return f, f.err
}
