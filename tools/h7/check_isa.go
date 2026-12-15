package main

import (
	"context"
	_ "embed"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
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

// scanC judges the instructions of the C module (in address order) that lie inside a function. It returns the number
// of instructions judged and the hits.
func (t *isaTable) scanC(ins []fIns, fns []fSym) (int, []isaHit) {
	var hits []isaHit
	n, k := 0, 0
	for _, f := range fns {
		for k < len(ins) && ins[k].VA < f.VA {
			k++
		}
		got := 0
		for _, in := range ins[k:] {
			if in.VA >= f.VA+f.Size {
				break
			}
			got++
			if why, incomp := t.judgeIns(in, "the scan does not decode to the end of the function"); why != "" {
				hits = append(hits, isaHit{addr: in.VA, text: in.Text, why: why, where: f.Name, incomp: incomp})
			}
		}
		n += got
		if got == 0 && f.Size > 0 {
			hits = append(hits, isaHit{addr: f.VA, text: "(no instruction)", why: "the scan decoded nothing of the function", where: f.Name, incomp: true})
		}
	}
	return n, hits
}

// judgeIns is judge, or bad when the decode lost step there ((bad), .byte): an incomplete scan.
func (t *isaTable) judgeIns(in fIns, bad string) (string, bool) {
	if strings.HasPrefix(in.Mn, "(bad)") || in.Mn == ".byte" {
		return bad, true
	}
	return t.judge(in.Mn, in.Ops), false
}

// isaAsmChunks is the binary the asm lines are decoded from (each line's bytes, then an int3) and where each line
// starts in it.
func isaAsmChunks(asm []caveLine) (bin []byte, starts []int, lines []isaAsmLine) {
	for _, l := range asm {
		if code, err := hex.DecodeString(l.Hex); err == nil {
			starts = append(starts, len(bin))
			bin = append(bin, code...)
			lines = append(lines, isaAsmLine{va: l.VA, src: l.Src, end: len(bin)})
			bin = append(bin, 0xCC)
		}
	}
	return bin, starts, lines
}

type isaAsmLine struct {
	va  int64
	src string
	end int // where the line's bytes end in the chunk binary: the int3 that follows must decode there
}

// scanAsm judges the decoded chunks: ins is `objdump -D -b binary -m i386` over the chunks of isaAsmChunks.
func (t *isaTable) scanAsm(ins []fIns, starts []int, lines []isaAsmLine) (int, []isaHit) {
	var hits []isaHit
	n := 0
	int3At := map[int64]bool{}
	for _, in := range ins {
		i := sort.Search(len(starts), func(i int) bool { return int64(starts[i]) > in.VA }) - 1
		if i < 0 {
			continue
		}
		if in.Mn == "int3" {
			int3At[in.VA] = true
			continue
		}
		n++
		if why, incomp := t.judgeIns(in, "the bytes of the line do not decode"); why != "" {
			hits = append(hits, isaHit{addr: lines[i].va + (in.VA - int64(starts[i])), text: in.Text, why: why, where: strings.TrimSpace(lines[i].src), asm: true, incomp: incomp})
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
	cf, err := fb.facts(ctx)
	if err != nil {
		return nil, "", err
	}
	bin, starts, lines := isaAsmChunks(cf.Asm)
	if len(bin) == 0 {
		return nil, "", fmt.Errorf("the build left no asm code lines (cache entry without them); refusing an empty asm scan")
	}
	dir, err := os.MkdirTemp("", "h7-isa-")
	if err != nil {
		return nil, "", err
	}
	defer os.RemoveAll(dir)
	bf := filepath.ToSlash(filepath.Join(dir, "asm.bin"))
	if err := os.WriteFile(bf, bin, 0o644); err != nil {
		return nil, "", err
	}
	adis, err := runTool(ctx, "", fb.sp.tc.prog("objdump"), "-D", "-b", "binary", "-m", "i386", "--no-show-raw-insn", bf)
	if err != nil {
		return nil, "", err
	}
	fns := cf.funcs(".all")
	if len(fns) == 0 {
		return nil, "", fmt.Errorf("no C function symbols found in the linked module; refusing an empty scan")
	}
	nc, hits := tab.scanC(slices.DeleteFunc(slices.Clone(cf.Ins), func(in fIns) bool { return in.Sec != ".all" }), fns)
	na, ahits := tab.scanAsm(newFacts(nil, adis, "", "").Ins, starts, lines)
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
