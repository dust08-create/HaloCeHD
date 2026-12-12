package main

import (
	"encoding/binary"
	"flag"
	"fmt"
	"os"
	"sort"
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

// attribute counts samples per nearest symbol. A sample in the kernel is bucketed "kernel"; one with no symbol
// within maxGap bytes below it is bucketed "other:<page>".
func attribute(samples []uint32, t *SymTab, maxGap uint32) []ProfRow {
	type key struct {
		name string
		addr uint32
	}
	cnt := map[key]int{}
	for _, a := range samples {
		switch {
		case a >= kernelBase:
			cnt[key{"kernel", 0}]++
		default:
			if s, off, ok := t.Nearest(a); ok && off <= maxGap {
				cnt[key{s.Name, s.Addr}]++
			} else {
				cnt[key{fmt.Sprintf("other:%x", a&^0xFFF), 0}]++
			}
		}
	}
	rows := make([]ProfRow, 0, len(cnt))
	for k, n := range cnt {
		rows = append(rows, ProfRow{Name: k.name, Addr: k.addr, Samples: n})
	}
	sort.Slice(rows, func(i, j int) bool {
		if rows[i].Samples != rows[j].Samples {
			return rows[i].Samples > rows[j].Samples
		}
		return rows[i].Name < rows[j].Name
	})
	acc := 0
	for i := range rows {
		acc += rows[i].Samples
		rows[i].Percent = 100 * float64(rows[i].Samples) / float64(len(samples))
		rows[i].Cum = 100 * float64(acc) / float64(len(samples))
	}
	return rows
}

func init() {
	register(&Cmd{
		Name:    "prof",
		Short:   "name the functions of a profiler sample dump",
		Summary: "attribute a profiler EIP dump to function names",
		Usage:   "xbx prof [--tag TAG] [--top N] [--n N] [--exclude LO-HI,...] [--max-gap N] DUMP.bin",
		Help: `
Reads a profiler dump (a file of little-endian u32 EIP samples, zero = empty slot) and prints, for each
function, how many samples fell in it and the share of the total, most samples first. Names come from the
same symbol set as xbx sym: builds/<tag>.nm, builds/<tag>.map, the owner's FTP build in agent/ftp, and the RE
ledger re/names.tsv. A sample at or above 0x80000000 is counted as "kernel"; one with no symbol within
--max-gap bytes below it as "other:<page>". Local only; sends nothing to the console.

Arguments:
  DUMP.bin       the sample file
  --tag TAG      build tag (default: the newest builds/*.nm, else the FTP build)
  --top N        rows to print (default 60)
  --n N          use only the first N samples
  --exclude R    drop samples in hex ranges, e.g. 3b5000-445000,10000-20000
  --max-gap N    default: data/timings.tsv sym_max_gap_bytes

Example:
  xbx prof agent/pulls/prof.bin --tag t746dev4 --top 30

Exit codes: 0 done; 1 no symbol files or no samples; 2 refused (no file, bad range).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tag := fs.String("tag", "", "build tag")
			top := fs.Int("top", 60, "rows to print")
			n := fs.Int("n", 0, "first N samples only")
			excl := fs.String("exclude", "", "hex ranges LO-HI,LO-HI to drop")
			gap := fs.Int("max-gap", 0, "bytes below a symbol that still count as inside it")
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
				rows := attribute(samples, t, uint32(maxGap))
				if *top > 0 && *top < len(rows) {
					rows = rows[:*top]
				}
				var b strings.Builder
				fmt.Fprintf(&b, "# tag %s (%s)\nsamples %d\n", t.Tag, strings.Join(t.Sources, ", "), len(samples))
				for _, r := range rows {
					fmt.Fprintf(&b, "%6d %5.2f%% %6.1f%%  %s\n", r.Samples, r.Percent, r.Cum, r.Name)
				}
				c.Detail = "tag=" + t.Tag
				c.Emit(map[string]any{"ok": true, "tag": t.Tag, "sources": t.Sources, "samples": len(samples), "rows": rows}, b.String())
				return ExitOK
			}
		},
	})
}
