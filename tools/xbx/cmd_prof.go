package main

import (
	"encoding/binary"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// xbx prof: attribute a sampling-profiler dump (little-endian u32 EIPs, as pulled from the console's
// profiler ring) to function names with the symbol lookup of xbx sym. It replaces tools/prof_attr.py (#761).

const kernelBase = 0x80000000 // every address at or above it is the kernel

// addrRange is a half-open [Lo, Hi) address range.
type addrRange struct{ Lo, Hi uint32 }

// parseRanges reads "lo-hi,lo-hi" in hex.
func parseRanges(s string) ([]addrRange, error) {
	var out []addrRange
	for _, p := range strings.Split(s, ",") {
		p = strings.TrimSpace(p)
		if p == "" {
			continue
		}
		lo, hi, ok := strings.Cut(p, "-")
		if !ok {
			return nil, fmt.Errorf("range %q: want LO-HI in hex", p)
		}
		l, e1 := strconv.ParseUint(strings.TrimPrefix(lo, "0x"), 16, 32)
		h, e2 := strconv.ParseUint(strings.TrimPrefix(hi, "0x"), 16, 32)
		if e1 != nil || e2 != nil || h <= l {
			return nil, fmt.Errorf("range %q: want LO-HI in hex with HI above LO", p)
		}
		out = append(out, addrRange{uint32(l), uint32(h)})
	}
	return out, nil
}

// readSamples decodes the dump: zero samples (empty ring slots) are dropped, then the excluded ranges,
// then the list is cut to the first n (n 0 = all).
func readSamples(raw []byte, n int, ex []addrRange) []uint32 {
	var out []uint32
	for i := 0; i+4 <= len(raw); i += 4 {
		v := binary.LittleEndian.Uint32(raw[i:])
		if v == 0 {
			continue
		}
		skip := false
		for _, r := range ex {
			if v >= r.Lo && v < r.Hi {
				skip = true
				break
			}
		}
		if !skip {
			out = append(out, v)
		}
	}
	if n > 0 && n < len(out) {
		out = out[:n]
	}
	return out
}

// ProfRow is one function (or bucket) of the report.
type ProfRow struct {
	Name    string  `json:"name"`
	Addr    uint32  `json:"addr,omitempty"`
	Samples int     `json:"samples"`
	Percent float64 `json:"percent"`
	Cum     float64 `json:"cum_percent"`
}

func init() {
	register(&Cmd{
		Name:    "prof",
		Short:   "name the functions of a profiler sample dump",
		Summary: "attribute a profiler EIP dump to function names",
		Usage:   "xbx prof [--tag TAG] [--top N] [--n N] [--exclude LO-HI,...] [--max-gap N] [--export DIR] [--xbe FILE] DUMP.bin",
		Help: `
Reads a profiler dump (a file of little-endian u32 EIP samples, zero = empty slot) and prints, for each
function, how many samples fell in it and the share of the total, most samples first. A sample in the retail image
belongs to the Ghidra function whose [entry, entry+size) holds it (re/export/functions.tsv, found like tools/re
does; an unnamed one is FUN_<addr>); the name at that entry in the build symbols or the ledger wins when there
is one. A sample outside every export function (the cave) goes to the nearest code symbol of xbx sym
(builds/<tag>.nm and .map, the FTP build, re/names.tsv); labels, equates and data are never buckets. Kernel
samples (0x80000000 and up) are "kernel"; no symbol within --max-gap bytes is "other:<page>". Without an export
every sample uses the nearest code symbol, and a WARN says the rows are approximate. A section summary (xbe
sections, cave, kernel) comes first. Local only; sends nothing to the console.

Arguments:
  DUMP.bin       the sample file
  --tag TAG      build tag (default: the newest builds/*.nm, else the FTP build)
  --top N        rows to print (default 60)
  --n N          use only the first N samples
  --exclude R    drop samples in hex ranges, e.g. 3b5000-445000,10000-20000
  --max-gap N    default: data/timings.tsv sym_max_gap_bytes
  --export DIR   the Ghidra export folder (default: re/export found by walking up)
  --xbe FILE     stock xbe for the section summary (default: base/defaultHaloCE.xbe)

Example:
  xbx prof agent/pulls/prof.bin --tag t746dev4 --top 30

Exit codes: 0 done; 1 no symbol files or no samples; 2 refused (no file, bad range).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tag := fs.String("tag", "", "build tag")
			top := fs.Int("top", 60, "rows to print")
			n := fs.Int("n", 0, "first N samples only")
			excl := fs.String("exclude", "", "hex ranges LO-HI,LO-HI to drop")
			gap := fs.Int("max-gap", 0, "bytes below a symbol that still count as inside it")
			exp := fs.String("export", "", "Ghidra export folder")
			xbe := fs.String("xbe", "", "stock xbe for the section summary")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 {
					return c.Refuse("no-file", "give one dump file (see: xbx prof --help)", nil)
				}
				ex, err := parseRanges(*excl)
				if err != nil {
					return c.Refuse("bad-range", err.Error(), nil)
				}
				raw, err := os.ReadFile(pos[0])
				if err != nil {
					return c.Refuse("no-file", err.Error(), nil)
				}
				tm, err := loadTimings()
				if err != nil {
					return c.Fail(err.Error())
				}
				maxGap := *gap
				if maxGap <= 0 {
					if maxGap, err = tm.Int("sym_max_gap_bytes"); err != nil {
						return c.Fail(err.Error())
					}
				}
				t, err := loadSymTab(*tag)
				if err != nil {
					return c.Fail(err.Error())
				}
				samples := readSamples(raw, *n, ex)
				if len(samples) == 0 {
					return c.Fail("no samples in " + pos[0])
				}
				var funcs []FuncRange
				warn := ""
				if dir := findExport(*exp); dir != "" {
					if funcs, err = loadFuncs(dir); err != nil {
						return c.Fail(err.Error())
					}
				}
				if len(funcs) == 0 {
					warn = "no Ghidra export (re/export/functions.tsv; see --export): rows come from the nearest code symbol and are approximate"
				}
				xp := *xbe
				if xp == "" {
					xp, _ = repoFile(filepath.Join("base", "defaultHaloCE.xbe"))
				}
				secs := sectionSummary(samples, readXBESections(xp))
				rows := attribute(samples, funcs, codeOnly(t), uint32(maxGap))
				if *top > 0 && *top < len(rows) {
					rows = rows[:*top]
				}
				var b strings.Builder
				fmt.Fprintf(&b, "# tag %s (%s)\nsamples %d\n", t.Tag, strings.Join(t.Sources, ", "), len(samples))
				if warn != "" {
					fmt.Fprintf(&b, "WARN: %s\n", warn)
				}
				for _, s := range secs {
					fmt.Fprintf(&b, "  %-10s %6d %5.1f%%\n", s.Name, s.Samples, s.Percent)
				}
				for _, r := range rows {
					fmt.Fprintf(&b, "%6d %5.2f%% %6.1f%%  %s\n", r.Samples, r.Percent, r.Cum, r.Name)
				}
				c.Detail = "tag=" + t.Tag
				c.Emit(map[string]any{"ok": true, "tag": t.Tag, "sources": t.Sources, "samples": len(samples), "sections": secs, "warn": warn, "rows": rows}, b.String())
				return ExitOK
			}
		},
	})
}
