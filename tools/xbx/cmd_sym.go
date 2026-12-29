package main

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
	regS("sym", "look up a symbol address or the symbol at an address", "xbx sym [--tag TAG] [--kernel] [--idw WORD] [--exact] [--limit N] NAME|0xADDR...", `
Resolves symbols or 0xADDR locally against builds/<tag>.nm/.map, re/names.tsv, or OXOS kernel map (--kernel).
Example: xbx sym --kernel --idw 0x32cad89e KeBugCheckEx
Exit codes: 0 resolved; 1 unmatched or missing symbols.`, func(fs xfs) xrun {
		tag := fs.String("tag", "", "build tag")
		exact := fs.Bool("exact", false, "exact names only")
		limit := fs.Int("limit", 20, "results per query")
		kernel := fs.Bool("kernel", false, "kernel map (auto for >=0x80010000)")
		idw := fs.String("idw", "", "kernel ks_idw hex word")
		gap := fs.Int("max-gap", 0, "max gap above symbol")
		return func(c *Ctx, pos xss) int {
			if len(pos) == 0 {
				return c.Refuse("no-query", "give a symbol name or a 0x address (see: xbx sym --help)")
			}
			maxGap := must(resolveMaxGap(*gap))
			var idwV uint32
			hasIdw := *idw != ""
			if hasIdw {
				v, err := xpu(xtpre(xlow(*idw), "0x"), 16, 32)
				if err != nil {
					return c.Refuse("bad-idw", xsp("--idw %q is not a hex word (read it with: xbx peek ks_idw)", *idw))
				}
				idwV = uint32(v)
			}
			isKernel := func(q string) bool {
				if xpre(xlow(q), "0x") {
					a, err := xpu(q[2:], 16, 32)
					return *kernel || err == nil && a >= kernelImageBase
				}
				return *kernel
			}
			var t, kt *SymTab
			var kinfo string
			for _, q := range pos {
				if isKernel(q) {
					if kt == nil {
						kt, kinfo = must2(loadKernelSyms(idwV, hasIdw))
					}
				} else if t == nil {
					t = must(loadSymTab(*tag))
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
				r, tab, isHex := result{q, []hit{}}, t, xpre(xlow(q), "0x")
				if isKernel(q) {
					tab = kt
				}
				if isHex {
					a, err := xpu(q[2:], 16, 32)
					if err != nil {
						return c.Refuse("bad-address", xsp("%q is not a hex address", q))
					}
					if s, off, ok := tab.Nearest(uint32(a)); ok && off <= uint32(maxGap) {
						r.Hits = append(r.Hits, hit{s, off})
					}
				} else {
					for _, s := range tab.Lookup(q, *exact) {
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
			ft := firstTab(t, kt)
			if ft != nil {
				out["tag"], out["sources"] = ft.Tag, ft.Sources
			}
			if kt != nil {
				out["kernel"] = kinfo
			}
			c.Detail = "tag=" + ft.Tag
			c.Emit(out, b.String())
			return code
		}
	})
}
