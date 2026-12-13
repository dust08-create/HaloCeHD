package main

import (
	"flag"
	"fmt"
	"strconv"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "sym",
		Short:   "look up a symbol address or the symbol at an address",
		Summary: "resolve a symbol name to an address, or an address to the nearest symbol",
		Usage:   "xbx sym [--tag TAG] [--kernel] [--idw WORD] [--exact] [--limit N] NAME|0xADDR...",
		Help: `
Looks symbols up in builds/<tag>.nm, builds/<tag>.map (the cave's NASM map: the C functions and the asm labels), agent/ftp/default.* when that is the owner's FTP build of the tag, and the RE ledger
re/names.tsv. Local only; sends nothing to the console.

A NAME resolves to every symbol with exactly that name; if none, to every symbol whose name
contains it (case-insensitive). An address (0x prefix) resolves to the nearest symbol at or below
it, with the offset: "0x003d2010 = slw_nop+0x10".

Arguments:
  NAME|0xADDR   one or more queries
  --tag TAG     build tag, e.g. m1971pta (default: the newest builds/*.nm)
  --exact       names must match exactly (no substring fallback)
  --limit N     at most N results per query (default 20)
  --max-gap N   an address more than N bytes above the nearest symbol has "no symbol" (default: data/timings.tsv sym_max_gap_bytes)
  --kernel      the queries are our kernel's (the OXOS fork the game runs on): looked up in its linker map. An address at or above 0x80010000 is the kernel's
                without the flag; names need it (a name is the linker's, for example _KeBugCheckEx@20 or a C++ name with @ in it: substring search finds the part)
  --idw WORD    ks_idw of the running kernel (xbx peek ks_idw: the first four bytes of its SHA-256): the map of the store entry whose SHA starts with it is used;
                without it, or when none matches, the pinned kernel's (src/recipe/kernel.tsv). The first output line says which kernel and why.

The kernel's map is local only: store it once with "h7 kernel FILE --map MAP" (%LOCALAPPDATA%\h7\kernel\<sha256>.map).
To read the kernel's stats block (H720Stats) on a --det-ctr dev build: xbx peek ks_stats gives its address; then xbx peek 0xADDR:LEN --full.

Example:
  xbx sym slw_nop
  xbx sym 0x1B2A40 0x003d2010 --tag m1971pta --json
  xbx sym --kernel --idw 0xf55d7036 KeBugCheckEx 0x80010548

Exit codes: 0 every query resolved; 1 some query matched nothing, or no symbol files found.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tag := fs.String("tag", "", "build tag")
			exact := fs.Bool("exact", false, "exact names only")
			limit := fs.Int("limit", 20, "results per query")
			kernel := fs.Bool("kernel", false, "look the queries up in our kernel's map (an address at or above 0x80010000 does this by itself)")
			idw := fs.String("idw", "", "ks_idw of the running kernel (xbx peek ks_idw): picks its map in the h7 kernel store; default the pinned kernel")
			gap := fs.Int("max-gap", 0, "an address farther than this above its symbol has no symbol (default: data/timings.tsv sym_max_gap_bytes)")
			return func(c *Ctx, pos []string) int {
				if len(pos) == 0 {
					return c.Refuse("no-query", "give a symbol name or a 0x address (see: xbx sym --help)", nil)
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
				var idwV uint32
				hasIdw := false
				if *idw != "" {
					v, err := strconv.ParseUint(strings.TrimPrefix(strings.ToLower(*idw), "0x"), 16, 32)
					if err != nil {
						return c.Refuse("bad-idw", fmt.Sprintf("--idw %q is not a hex word (read it with: xbx peek ks_idw)", *idw), nil)
					}
					idwV, hasIdw = uint32(v), true
				}
				// a query is the kernel's when --kernel says so or it is an address in the kernel image; the build's tables are loaded only if one is not
				isKernel := func(q string) bool {
					if *kernel {
						return true
					}
					if strings.HasPrefix(strings.ToLower(q), "0x") {
						a, err := strconv.ParseUint(q[2:], 16, 32)
						return err == nil && a >= kernelImageBase
					}
					return false
				}
				var t, kt *SymTab
				var kinfo string
				for _, q := range pos {
					if isKernel(q) {
						if kt == nil {
							if kt, kinfo, err = loadKernelSyms(idwV, hasIdw); err != nil {
								return c.Fail(err.Error())
							}
						}
					} else if t == nil {
						if t, err = loadSymTab(*tag); err != nil {
							return c.Fail(err.Error())
						}
					}
				}
				type hit struct {
					Sym
					Offset uint32 `json:"offset,omitempty"`
				}
				type result struct {
					Query string `json:"query"`
					Hits  []hit  `json:"hits"`
				}
				var results []result
				var b strings.Builder
				code := ExitOK
				if t != nil {
					fmt.Fprintf(&b, "# tag %s (%s)\n", t.Tag, strings.Join(t.Sources, ", "))
				}
				if kt != nil {
					fmt.Fprintf(&b, "# %s (%s)\n", kinfo, strings.Join(kt.Sources, ", "))
				}
				for _, q := range pos {
					r := result{Query: q, Hits: []hit{}}
					t := t // the table of this query
					if isKernel(q) {
						t = kt
					}
					if strings.HasPrefix(strings.ToLower(q), "0x") {
						a, err := strconv.ParseUint(q[2:], 16, 32)
						if err != nil {
							return c.Refuse("bad-address", fmt.Sprintf("%q is not a hex address", q), nil)
						}
						if s, off, ok := t.Nearest(uint32(a)); ok && off <= uint32(maxGap) {
							r.Hits = append(r.Hits, hit{s, off})
						}
					} else {
						for _, s := range t.Lookup(q, *exact) {
							if len(r.Hits) >= *limit {
								break
							}
							r.Hits = append(r.Hits, hit{Sym: s})
						}
					}
					if len(r.Hits) == 0 {
						code = ExitFailed
						if strings.HasPrefix(strings.ToLower(q), "0x") {
							fmt.Fprintf(&b, "%s: no symbol within %d bytes below it\n", q, maxGap)
						} else {
							fmt.Fprintf(&b, "%s: no match\n", q)
						}
					}
					for _, h := range r.Hits {
						if strings.HasPrefix(strings.ToLower(q), "0x") {
							fmt.Fprintf(&b, "%s = %s+0x%x  [%s %s]\n", q, h.Name, h.Offset, h.Src, h.Kind)
						} else {
							fmt.Fprintf(&b, "0x%08x  %s  [%s %s]\n", h.Addr, h.Name, h.Src, h.Kind)
						}
					}
					results = append(results, r)
				}
				out := map[string]any{"ok": code == ExitOK, "results": results}
				if t0 := firstTab(t, kt); t0 != nil {
					out["tag"], out["sources"] = t0.Tag, t0.Sources
				}
				if kt != nil {
					out["kernel"] = kinfo
				}
				c.Detail = "tag=" + firstTab(t, kt).Tag
				c.Emit(out, b.String())
				return code
			}
		},
	})
}
