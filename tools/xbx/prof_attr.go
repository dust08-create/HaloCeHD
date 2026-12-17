package main

import (
	"bufio"
	"cmp"
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
)

// Profiler attribution (xbx prof). An image sample belongs to the Ghidra function whose [entry, entry+size)
// holds it (re/export/functions.tsv, every function start, named or not). Only the cave and other addresses the
// export does not cover fall back to the nearest CODE symbol. Labels and equates (OCC_SIZE, GM_BSPG, ...) are
// never buckets.

// FuncRange is one function of the Ghidra export.
type FuncRange struct {
	Entry, Size uint32
	Name        string
}

// parseFuncs reads functions.tsv (entry, name, size) sorted by entry. A function with no name is FUN_<entry>.
func parseFuncs(sc *bufio.Scanner) ([]FuncRange, error) {
	rows, err := parseTSV(sc, "functions.tsv")
	if err != nil {
		return nil, err
	}
	var out []FuncRange
	for _, r := range rows {
		a, e1 := strconv.ParseUint(strings.TrimPrefix(strings.ToLower(r["entry"]), "0x"), 16, 32)
		sz, e2 := strconv.ParseUint(r["size"], 10, 32)
		if e1 != nil || e2 != nil || sz == 0 {
			continue
		}
		name := r["name"]
		if name == "" {
			name = fmt.Sprintf("FUN_%08x", a)
		}
		out = append(out, FuncRange{uint32(a), uint32(sz), name})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Entry < out[j].Entry })
	return out, nil
}

// findExport is the export folder: the --export flag, else re/export found the way tools/re does it (walking up
// from the working directory, then the project's HaloCeHD checkout). "" when there is none.
func findExport(flagDir string) string {
	if flagDir != "" {
		return flagDir
	}
	if p, err := repoFile(filepath.Join("re", "export", "functions.tsv")); err == nil {
		return filepath.Dir(p)
	}
	return ""
}

func loadFuncs(dir string) ([]FuncRange, error) {
	var out []FuncRange
	err := scanFile(filepath.Join(dir, "functions.tsv"), func(sc *bufio.Scanner) error {
		var e error
		out, e = parseFuncs(sc)
		return e
	})
	return out, err
}

// isCodeSym says a symbol names code: an nm text symbol, an asm label of the map, or a ledger function. Equates
// and data (OCC_SIZE, GM_BSPG, PBC_POOL_BYTES, buffers) are not.
func isCodeSym(s Sym) bool {
	switch s.Src {
	case "nm":
		return strings.ContainsAny(s.Kind, "TtWw")
	case "map":
		return s.Kind == "label"
	case "names":
		return s.Kind == "func"
	}
	return false
}

// codeOnly is the symbol table without non-code symbols.
func codeOnly(t *SymTab) *SymTab {
	c := &SymTab{Tag: t.Tag, Sources: t.Sources}
	for _, s := range t.Syms {
		if isCodeSym(s) {
			c.Syms = append(c.Syms, s)
		}
	}
	return c
}

// XSection is a section of an xbe image.
type XSection struct {
	Name         string
	VA, Size     uint32
	Raw, RawSize uint32
	hdrOff       int
}

// parseXBESections lists the sections of an xbe image (nil when too short or not XBEH).
func parseXBESections(d []byte) []XSection {
	if len(d) < 0x124 || string(d[:4]) != "XBEH" {
		return nil
	}
	le := binary.LittleEndian
	base := int64(le.Uint32(d[0x104:]))
	n := int64(le.Uint32(d[0x11C:]))
	tab := int64(le.Uint32(d[0x120:])) - base
	var out []XSection
	for i := int64(0); i < n; i++ {
		o := tab + 56*i
		if o < 0 || o+0x38 > int64(len(d)) {
			return out
		}
		no := int64(le.Uint32(d[o+20:])) - base
		if no < 0 || no >= int64(len(d)) {
			continue
		}
		end := no
		for end < int64(len(d)) && d[end] != 0 {
			end++
		}
		out = append(out, XSection{string(d[no:end]), le.Uint32(d[o+4:]), le.Uint32(d[o+8:]), le.Uint32(d[o+12:]), le.Uint32(d[o+16:]), int(o)})
	}
	return out
}

// readXBESections lists the sections of an xbe file ("" or unreadable: none).
func readXBESections(path string) []XSection {
	d, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	return parseXBESections(d)
}

// sectionOf names where an address lies: "kernel", an xbe section, "cave" (no xbe section: code the build added),
// or "image" when no xbe was read.
func sectionOf(a uint32, secs []XSection) string {
	if a >= kernelBase {
		return "kernel"
	}
	if len(secs) == 0 {
		return "image"
	}
	for _, s := range secs {
		if a >= s.VA && a < s.VA+s.Size {
			return s.Name
		}
	}
	return "cave"
}

// SecRow is the sample count of one section.
type SecRow struct {
	Name    string  `json:"name"`
	Samples int     `json:"samples"`
	Percent float64 `json:"percent"`
}

func sectionSummary(samples []uint32, secs []XSection) []SecRow {
	cnt := map[string]int{}
	for _, a := range samples {
		cnt[sectionOf(a, secs)]++
	}
	var rows []SecRow
	for n, c := range cnt {
		rows = append(rows, SecRow{n, c, 100 * float64(c) / float64(len(samples))})
	}
	slices.SortFunc(rows, func(a, b SecRow) int { return cmp.Or(cmp.Compare(b.Samples, a.Samples), strings.Compare(a.Name, b.Name)) })
	return rows
}

// attribute counts samples per function. funcs may be nil (no export): every non-kernel sample then goes to the
// nearest code symbol, which is approximate. code is the symbol table with code symbols only.
func attribute(samples []uint32, funcs []FuncRange, code *SymTab, maxGap uint32) []ProfRow {
	// a build or ledger name at a function's exact entry beats the export's name
	names := map[uint32]string{}
	rank := map[string]int{"nm": 3, "map": 2, "names": 1}
	best := map[uint32]int{}
	for _, s := range code.Syms {
		if r := rank[s.Src]; r > best[s.Addr] {
			best[s.Addr], names[s.Addr] = r, s.Name
		}
	}
	type key struct {
		name string
		addr uint32
	}
	cnt := map[key]int{}
	for _, a := range samples {
		if a >= kernelBase {
			cnt[key{"kernel", 0}]++
			continue
		}
		if i := sort.Search(len(funcs), func(i int) bool { return funcs[i].Entry > a }); i > 0 {
			if f := funcs[i-1]; a-f.Entry < f.Size {
				n := f.Name
				if s, ok := names[f.Entry]; ok {
					n = s
				}
				cnt[key{n, f.Entry}]++
				continue
			}
		}
		if s, off, ok := code.Nearest(a); ok && off <= maxGap {
			cnt[key{s.Name, s.Addr}]++
		} else {
			cnt[key{fmt.Sprintf("other:%x", a&^0xFFF), 0}]++
		}
	}
	rows := make([]ProfRow, 0, len(cnt))
	for k, n := range cnt {
		rows = append(rows, ProfRow{Name: k.name, Addr: k.addr, Samples: n})
	}
	slices.SortFunc(rows, func(a, b ProfRow) int { return cmp.Or(cmp.Compare(b.Samples, a.Samples), strings.Compare(a.Name, b.Name)) })
	acc := 0
	for i := range rows {
		acc += rows[i].Samples
		rows[i].Percent = 100 * float64(rows[i].Samples) / float64(len(samples))
		rows[i].Cum = 100 * float64(acc) / float64(len(samples))
	}
	return rows
}
