package main

import (
	"strconv"
)

func resolveMaxGap(gap int) (int, error) {
	if gap > 0 {
		return gap, nil
	}
	tm, err := loadTimings()
	if err != nil {
		return 0, err
	}
	return tm.Int("sym_max_gap_bytes")
}

func init() {
	register(&Cmd{
		Name:  "sym",
		Short: "look up a symbol address or the symbol at an address",
		Usage: "xbx sym [--tag TAG] [--kernel] [--idw WORD] [--exact] [--limit N] NAME|0xADDR...",
		Help: `
Resolves symbols or 0xADDR locally against builds/<tag>.nm/.map, re/names.tsv, or OXOS kernel map (--kernel).

Arguments:
  NAME|0xADDR   one or more queries
  --tag TAG     build tag (default newest)
  --exact       exact match only
  --limit N     max results per query (default 20)
  --max-gap N   max address offset above symbol
  --kernel      search OXOS kernel map (auto for >=0x80010000)
  --idw WORD    select kernel map matching ks_idw

Example:
  xbx sym --kernel --idw 0x32cad89e KeBugCheckEx

Exit codes: 0 resolved; 1 unmatched or missing symbols.`,
		Setup: func(fs xfs) xrun {
			tag := fs.String("tag", "", "build tag")
			exact := fs.Bool("exact", false, "exact names only")
			limit := fs.Int("limit", 20, "results per query")
			kernel := fs.Bool("kernel", false, "look the queries up in our kernel's map (an address at or above 0x80010000 does this by itself)")
			idw := fs.String("idw", "", "ks_idw of the running kernel (xbx peek ks_idw): picks its map in the h7 kernel store; default the pinned kernel")
			gap := fs.Int("max-gap", 0, "an address farther than this above its symbol has no symbol (default: data/timings.tsv sym_max_gap_bytes)")
			return func(c *Ctx, pos xss) int {
				if len(pos) == 0 {
					return c.Refuse("no-query", "give a symbol name or a 0x address (see: xbx sym --help)")
				}
				maxGap, err := resolveMaxGap(*gap)
				if err != nil {
					return c.FailErr(err)
				}
				var idwV uint32
				hasIdw := false
				if *idw != "" {
					v, err := strconv.ParseUint(xtpre(xlow(*idw), "0x"), 16, 32)
					if err != nil {
						return c.Refuse("bad-idw", xsp("--idw %q is not a hex word (read it with: xbx peek ks_idw)", *idw))
					}
					idwV, hasIdw = uint32(v), true
				}
				// a query is the kernel's when --kernel says so or it is an address in the kernel image; the build's tables are loaded only if one is not
				isKernel := func(q string) bool {
					if *kernel {
						return true
					}
					if xpre(xlow(q), "0x") {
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
								return c.FailErr(err)
							}
						}
					} else if t == nil {
						if t, err = loadSymTab(*tag); err != nil {
							return c.FailErr(err)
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
				var b xsb
				code := ExitOK
				if t != nil {
					xfp(&b, "# tag %s (%s)\n", t.Tag, xjoin(t.Sources, ", "))
				}
				if kt != nil {
					xfp(&b, "# %s (%s)\n", kinfo, xjoin(kt.Sources, ", "))
				}
				for _, q := range pos {
					r := result{Query: q, Hits: []hit{}}
					t := t // the table of this query
					if isKernel(q) {
						t = kt
					}
					isHex := xpre(xlow(q), "0x")
					if isHex {
						a, err := strconv.ParseUint(q[2:], 16, 32)
						if err != nil {
							return c.Refuse("bad-address", xsp("%q is not a hex address", q))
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
						if isHex {
							xfp(&b, "%s: no symbol within %d bytes below it\n", q, maxGap)
						} else {
							xfp(&b, "%s: no match\n", q)
						}
					}
					for _, h := range r.Hits {
						if isHex {
							xfp(&b, "%s = %s+0x%x  [%s %s]\n", q, h.Name, h.Offset, h.Src, h.Kind)
						} else {
							xfp(&b, "0x%08x  %s  [%s %s]\n", h.Addr, h.Name, h.Src, h.Kind)
						}
					}
					results = append(results, r)
				}
				out := M{"ok": code == ExitOK, "results": results}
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
