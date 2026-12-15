package main

import (
	"context"
	_ "embed"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
)

// isa (#749, S4 of #734; replaces tools/check_isa.py and its capstone dependency): the Xbox CPU is a Pentium III, so
// every instruction of the C module and of the asm is MMX + SSE1 at most (P3 = MMX + SSE1 only). The build leaves the
// linked C module (occ.elf) and the asm lines that name an mm or xmm register (nasm -l; the lines check_isa.py read);
// this check runs i686-elf-objdump over them and judges each decoded instruction against the table
// tools/h7/data/isa_mnemonics.tsv (its header gives the rules and where the names come from).
//
// The C module is swept function by function over the symbol table, as the Python tool did: data must neither look
// like instructions nor stop the decoding of later code. A function that does not decode to its last byte (objdump
// prints (bad)) is an incomplete scan, which fails like a bad instruction.

//go:embed data/isa_mnemonics.tsv
var isaTableTSV string

type isaRow struct{ rule, set string }

type isaTable struct{ rows map[string]isaRow }

func parseIsaTable(text string) (*isaTable, error) {
	t := &isaTable{rows: map[string]isaRow{}}
	for n, l := range strings.Split(strings.ReplaceAll(text, "\r\n", "\n"), "\n") {
		if l == "" || l[0] == '#' {
			continue
		}
		f := strings.Split(l, "\t")
		if len(f) != 3 || f[0] == "" || (f[1] != "bad" && f[1] != "sse1" && f[1] != "ok" && f[1] != "mmx") {
			return nil, fmt.Errorf("isa_mnemonics.tsv line %d: want mnemonic, bad|sse1|ok|mmx, set", n+1)
		}
		if _, dup := t.rows[f[0]]; dup {
			return nil, fmt.Errorf("isa_mnemonics.tsv line %d: %s twice", n+1, f[0])
		}
		t.rows[f[0]] = isaRow{f[1], f[2]}
	}
	return t, nil
}

var isaPrefixes = map[string]bool{"rep": true, "repz": true, "repnz": true, "repe": true, "repne": true, "lock": true,
	"data16": true, "data32": true, "addr16": true, "addr32": true, "cs": true, "ds": true, "es": true, "fs": true, "gs": true,
	"ss": true, "notrack": true, "bnd": true, "xacquire": true, "xrelease": true}

// cmpPred is an objdump pseudo-op of cmpps, cmpss, cmppd or cmpsd (the predicate in the name): it has the row of its instruction.
var cmpPred = regexp.MustCompile(`^cmp(?:eq|lt|le|unord|neq|nlt|nle|ord)([ps][sd])$`)

var wideReg = regexp.MustCompile(`%[xyz]mm\d+`)

// isaSplit is the mnemonic and operands of one objdump instruction text, prefixes skipped.
func isaSplit(text string) (mn, ops string) {
	if i := strings.Index(text, "#"); i >= 0 {
		text = text[:i]
	}
	f := strings.Fields(text)
	for len(f) > 1 && isaPrefixes[f[0]] {
		f = f[1:]
	}
	if len(f) == 0 {
		return "", ""
	}
	return f[0], strings.Join(f[1:], " ")
}

// judge says why an instruction is not a Pentium III one ("" = it is).
func (t *isaTable) judge(mn, ops string) string {
	if mn == "" {
		return ""
	}
	row, listed := t.rows[cmpPred.ReplaceAllString(mn, "cmp$1")]
	if listed {
		switch row.rule {
		case "ok":
			return ""
		case "bad":
			return row.set
		}
	}
	if strings.HasPrefix(mn, "v") && mn != "verr" && mn != "verw" {
		return "AVX/VMX (v-prefixed)"
	}
	if wideReg.MatchString(ops) && !(listed && row.rule == "sse1") {
		return "SSE2 or newer (xmm register on a non-SSE1 instruction)"
	}
	if mmReg.MatchString(ops) && !(listed && (row.rule == "sse1" || row.rule == "mmx")) {
		return "an mm register on a mnemonic that is not in the Pentium III MMX set of isa_mnemonics.tsv"
	}
	return ""
}

var mmReg = regexp.MustCompile(`%mm\d`)

type isaHit struct {
	addr   int64
	text   string
	why    string
	where  string // the function, or the asm source line
	asm    bool
	incomp bool
}

var objLine = regexp.MustCompile(`^\s*([0-9a-f]+):\t(.*)$`)
var fnSym = regexp.MustCompile(`(?m)^([0-9a-f]+)\s+\w+\s+F\s+\.all\s+([0-9a-f]+)\s+(\S+)\s*$`)

type isaFn struct {
	va, size int64
	name     string
}

// isaFunctions reads the function symbols of `objdump -t` (the C module is one section, .all).
func isaFunctions(symtab string) []isaFn {
	var fs []isaFn
	for _, m := range fnSym.FindAllStringSubmatch(strings.ReplaceAll(symtab, "\r\n", "\n"), -1) {
		va, _ := strconv.ParseInt(m[1], 16, 64)
		sz, _ := strconv.ParseInt(m[2], 16, 64)
		fs = append(fs, isaFn{va, sz, m[3]})
	}
	sort.Slice(fs, func(i, j int) bool { return fs[i].va < fs[j].va })
	return fs
}

// isaScanC judges the instructions of `objdump -d` (--no-show-raw-insn) that lie inside a function. It returns the
// number of instructions judged and the hits.
func (t *isaTable) scanC(dis string, fns []isaFn) (int, []isaHit) {
	type ins struct {
		addr int64
		text string
	}
	var all []ins
	for _, l := range strings.Split(strings.ReplaceAll(dis, "\r\n", "\n"), "\n") {
		if m := objLine.FindStringSubmatch(l); m != nil {
			a, _ := strconv.ParseInt(m[1], 16, 64)
			all = append(all, ins{a, strings.TrimSpace(m[2])})
		}
	}
	sort.Slice(all, func(i, j int) bool { return all[i].addr < all[j].addr })
	var hits []isaHit
	n := 0
	k := 0
	for _, f := range fns {
		for k < len(all) && all[k].addr < f.va {
			k++
		}
		got := 0
		for j := k; j < len(all) && all[j].addr < f.va+f.size; j++ {
			got++
			n++
			mn, ops := isaSplit(all[j].text)
			if strings.HasPrefix(mn, "(bad)") || mn == ".byte" {
				hits = append(hits, isaHit{addr: all[j].addr, text: all[j].text, why: "the scan does not decode to the end of the function", where: f.name, incomp: true})
				continue
			}
			if why := t.judge(mn, ops); why != "" {
				hits = append(hits, isaHit{addr: all[j].addr, text: all[j].text, why: why, where: f.name})
			}
		}
		if got == 0 && f.size > 0 {
			hits = append(hits, isaHit{addr: f.va, text: "(no instruction)", why: "the scan decoded nothing of the function", where: f.name, incomp: true})
		}
	}
	return n, hits
}

// isaAsmChunks is the binary the asm SIMD lines are decoded from (each line's bytes, then an int3) and where each
// line starts in it.
func isaAsmChunks(simd []byte) (bin []byte, starts []int, lines []isaAsmLine) {
	for _, l := range strings.Split(string(simd), "\n") {
		f := strings.SplitN(l, "\t", 3)
		if len(f) != 3 {
			continue
		}
		code, err := hex.DecodeString(f[1])
		va, err2 := strconv.ParseInt(f[0], 16, 64)
		if err != nil || err2 != nil {
			continue
		}
		starts = append(starts, len(bin))
		bin = append(bin, code...)
		lines = append(lines, isaAsmLine{va: va, src: f[2], end: len(bin)})
		bin = append(bin, 0xCC)
	}
	return bin, starts, lines
}

type isaAsmLine struct {
	va  int64
	src string
	end int // where the line's bytes end in the chunk binary: the int3 that follows must decode there
}

// scanAsm judges the decoded chunks. dis is `objdump -D -b binary -m i386` over the chunks of isaAsmChunks.
func (t *isaTable) scanAsm(dis string, starts []int, lines []isaAsmLine) (int, []isaHit) {
	var hits []isaHit
	n := 0
	int3At := map[int64]bool{}
	for _, l := range strings.Split(strings.ReplaceAll(dis, "\r\n", "\n"), "\n") {
		m := objLine.FindStringSubmatch(l)
		if m == nil {
			continue
		}
		off, _ := strconv.ParseInt(m[1], 16, 64)
		i := sort.Search(len(starts), func(i int) bool { return int64(starts[i]) > off }) - 1
		if i < 0 {
			continue
		}
		text := strings.TrimSpace(m[2])
		mn, ops := isaSplit(text)
		if mn == "int3" {
			int3At[off] = true
			continue
		}
		n++
		why := t.judge(mn, ops)
		incomp := false
		if strings.HasPrefix(mn, "(bad)") || mn == ".byte" {
			why, incomp = "the bytes of the line do not decode", true
		}
		if why != "" {
			hits = append(hits, isaHit{addr: lines[i].va + (off - int64(starts[i])), text: text, why: why, where: strings.TrimSpace(lines[i].src), asm: true, incomp: incomp})
		}
	}
	// full coverage: the int3 after every line must decode at the end of its bytes, else the decode lost step in it
	for _, ln := range lines {
		if !int3At[int64(ln.end)] {
			hits = append(hits, isaHit{addr: ln.va, text: "(" + strings.TrimSpace(ln.src) + ")", why: "the asm line does not decode to its last byte", where: strings.TrimSpace(ln.src), asm: true, incomp: true})
		}
	}
	return n, hits
}

func init() {
	registerCheck(&Check{
		ID:     "isa",
		Core:   true,
		Short:  "every instruction of the C module and the asm is Pentium III: MMX and SSE1 at most (objdump over the build's objects)",
		Rule:   "P3 = MMX + SSE1 only (replaces tools/check_isa.py)",
		Inputs: []string{"src/**", "tools/h7/data/isa_mnemonics.tsv"},
		Needs:  "build",
		Run:    checkIsa,
	})
}

const isaFix = "use MMX or SSE1 only (a Pentium III has no SSE2: no xmm integer or double ops, no movnti, no pshufb ...); in C keep -mno-sse2 (src/recipe/cflags.tsv), in asm use the SSE1 form or the mm register"

func checkIsa(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := needStage(e)
	if err != nil {
		return nil, err
	}
	tab, err := parseIsaTable(isaTableTSV)
	if err != nil {
		return nil, err
	}
	var mu sync.Mutex
	var out []Finding
	var firstErr error
	var wg sync.WaitGroup
	for _, fb := range st.Head {
		if fb.A == nil {
			continue
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			fs, info, err := isaFlavour(ctx, tab, fb)
			mu.Lock()
			defer mu.Unlock()
			if err != nil && firstErr == nil {
				firstErr = fmt.Errorf("%s: %v", fb.Name, err)
			}
			out = append(out, fs...)
			e.Note("isa", "%s", info)
		}()
	}
	wg.Wait()
	if firstErr != nil {
		return nil, firstErr
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Msg < out[j].Msg })
	return out, nil
}

const isaMaxShown = 12

func isaFlavour(ctx context.Context, tab *isaTable, fb *flavBuild) ([]Finding, string, error) {
	a := fb.A
	if len(a.Elf) == 0 {
		return nil, "", fmt.Errorf("the build left no linked C module (cache entry without elf)")
	}
	if len(a.Simd) == 0 {
		return nil, "", fmt.Errorf("the build left no asm code lines (cache entry without them); refusing an empty asm scan")
	}
	dir, err := os.MkdirTemp("", "h7-isa-")
	if err != nil {
		return nil, "", err
	}
	defer os.RemoveAll(dir)
	elf := filepath.ToSlash(filepath.Join(dir, "occ.elf"))
	if err := os.WriteFile(elf, a.Elf, 0o644); err != nil {
		return nil, "", err
	}
	od := fb.sp.tc.prog("objdump")
	bin, starts, lines := isaAsmChunks(a.Simd)
	var symtab, dis, adis string
	var e1, e2, e3 error
	var wg sync.WaitGroup
	wg.Add(2)
	go func() { defer wg.Done(); symtab, e1 = runTool(ctx, "", od, "-t", elf) }()
	go func() { defer wg.Done(); dis, e2 = runTool(ctx, "", od, "-d", "-j", ".all", "--no-show-raw-insn", elf) }()
	if len(bin) > 0 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			bf := filepath.ToSlash(filepath.Join(dir, "asm.bin"))
			if e3 = os.WriteFile(bf, bin, 0o644); e3 == nil {
				adis, e3 = runTool(ctx, "", od, "-D", "-b", "binary", "-m", "i386", "--no-show-raw-insn", bf)
			}
		}()
	}
	wg.Wait()
	if len(bin) == 0 {
		return nil, "", fmt.Errorf("the build left no asm code lines (cache entry without them); refusing an empty asm scan")
	}
	for _, e := range []error{e1, e2, e3} {
		if e != nil {
			return nil, "", e
		}
	}
	fns := isaFunctions(symtab)
	if len(fns) == 0 {
		return nil, "", fmt.Errorf("no C function symbols found in the linked module; refusing an empty scan")
	}
	nc, hits := tab.scanC(dis, fns)
	na, ahits := tab.scanAsm(adis, starts, lines)
	if na == 0 {
		return nil, "", fmt.Errorf("the asm decode produced no instruction; refusing an empty scan")
	}
	hits = append(hits, ahits...)
	var fs []Finding
	for i, h := range hits {
		if i == isaMaxShown {
			fs = append(fs, Finding{File: "src", Rule: "isa", Msg: fmt.Sprintf("%s: ... and %d more", fb.Name, len(hits)-isaMaxShown), Fix: isaFix})
			break
		}
		kind, where := "C module", "in "+h.where
		if h.asm {
			kind, where = "asm", "<- "+h.where
		}
		if len(where) > 90 {
			where = where[:90]
		}
		label := "NOT PENTIUM III"
		if h.incomp {
			label = "INCOMPLETE ISA SCAN"
		}
		fs = append(fs, Finding{File: "src", Rule: "isa",
			Msg: fmt.Sprintf("%s (%s): %s 0x%x %s [%s] %s", fb.Name, kind, label, h.addr, h.text, h.why, where), Fix: isaFix})
	}
	verdict := "all Pentium III"
	if len(hits) > 0 {
		verdict = fmt.Sprintf("%d not Pentium III", len(hits))
	}
	return fs, fmt.Sprintf("isa %s: %d C instructions in %d functions, %d asm instructions: %s", fb.Name, nc, len(fns), na, verdict), nil
}
