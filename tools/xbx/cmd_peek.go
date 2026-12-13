package main

import (
	"encoding/hex"
	"flag"
	"fmt"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "peek",
		Short:   "read console memory by address or symbol",
		Summary: "read console memory, raw or by symbol, several targets in one call",
		Usage:   "xbx --ticket N peek [--max-len N] SPEC[:LEN]...",
		Help: `
Reads memory on the console. Every SPEC is read in the same call, packed into as few datagrams
as fit (up to 64 ranges and 1400 reply bytes each; a longer range is split over datagrams).
Served in the console's receive handler, so it works during loads and with a hung game thread;
it reads live memory without stopping the game, so a value that the game thread is writing can
be torn.

SPEC is a raw address 0x4a6e00, a symbol cm_on (the exact name in builds/<tag>.nm, .map or the RE
ledger of the console's own build: the tag comes from the hello, so a symbol is never resolved
against another build), or either plus an offset: cm_on+0x4. LEN is the byte count after a colon
(decimal or 0x hex, default 4): 0x2fc6ac:16, cm_on:1. A range the console cannot read is reported as
unreadable (and the exit code is 1); the others still return.

Arguments:
  --max-len N   refuse a LEN above N (default: data/timings.tsv peek_max_len)
  --full        print every byte of a long range. Without it a range over 32 bytes prints its first 32 and says so (the --json output always has all of them).

Our kernel's stats block (#825): a --det-ctr dev build publishes the address of H720Stats (the kernel's data export 446, the counter block) as the variable ks_stats
(0 on a kernel without it). Read the address, then the block:
  xbx --ticket N peek ks_stats            -> the block's address
  xbx --ticket N peek 0xADDR:0x80 --full  -> its first 0x80 bytes (the field layout is in the kernel's H720Stats; names of its code are in: xbx sym --kernel)
Which kernel runs: xbx peek ks_id ks_idw (ks_idw feeds xbx sym --kernel --idw).

Example:
  xbx --ticket 628 peek cm_on cm_n_on 0x2e3594:2
  xbx --ticket 628 peek --json telem_presents

Exit codes: 0 all read; 1 some range unreadable or failed; 2 refused (bad SPEC, no symbols for the console's build, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			maxLen := fs.Int("max-len", 0, "longest range (0 = data/timings.tsv peek_max_len)")
			bind := fs.String("bind", "", "PC adapter address")
			full := fs.Bool("full", false, "print every byte of a long range (the text shows the first 32 bytes; --json always has all)")
			return func(c *Ctx, pos []string) int {
				if len(pos) == 0 {
					return c.Refuse("no-target", "give at least one address or symbol (see: xbx peek --help)", nil)
				}
				if code, ok := c.RequireSeat(); !ok {
					return code
				}
				if *maxLen == 0 {
					t, err := loadTimings()
					if err != nil {
						return c.Fail(err.Error())
					}
					if *maxLen, err = t.Int("peek_max_len"); err != nil {
						return c.Fail(err.Error())
					}
				}
				// Syntax errors are refused before anything is sent: parse with a resolver that cannot resolve.
				for _, p := range pos {
					spec, _, _ := strings.Cut(p, ":")
					if !needsSymbols(spec) {
						if _, err := parsePeekSpec(p, nil, *maxLen); err != nil {
							return c.Refuse("bad-target", err.Error(), nil)
						}
					}
				}
				s, code := c.Open(*bind)
				if s == nil {
					return code
				}
				defer s.Close()
				sym, err := s.symsFor(specsOf(pos)...)
				if err != nil {
					return c.Refuse("no-symbols", err.Error(), nil)
				}
				var notes []string
				if sym != nil {
					if t, terr := s.Symbols(); terr == nil {
						seen := map[string]bool{}
						for _, p := range pos {
							name, _, _ := strings.Cut(specsOf([]string{p})[0], "+")
							if ovlCounterSyms[name] && !seen["vis"] {
								seen["vis"] = true
								if m := t.noManifest(); m != "" {
									return c.Refuse("no-manifest", name+": "+m, nil)
								}
								if t.isDetCtr() {
									continue
								}
								if va, e := sym("se_vis"); e == nil {
									if r, e := s.X.Peek([]PeekReq{{Addr: va, Len: 4}}, s.Deadline); e == nil && len(r) == 1 && r[0].Status == 0 {
										if v, ok := leValue(r[0].Data); ok && v == 0 {
											return c.Refuse("counters-off", fmt.Sprintf("%s is counted only while the stats overlay is up (se_vis = 0 now: the counters are off, not zero); raise the stats level (BACK + DOWN) and read again, or use a --det-ctr dev build (#779)", name), nil)
										}
									}
								}
							}
							if n := detNote(name, t); n != "" && !seen[name] {
								seen[name] = true
								notes = append(notes, n)
							}
						}
					}
				}
				var reqs []PeekReq
				for _, p := range pos {
					r, err := parsePeekSpec(p, sym, *maxLen)
					if err != nil {
						return c.Refuse("bad-target", err.Error(), nil)
					}
					reqs = append(reqs, r)
				}
				res, err := s.X.Peek(reqs, s.Deadline)
				if err != nil {
					return c.Fatal(s, err)
				}
				code = ExitOK
				var b strings.Builder
				var out []map[string]any
				for i, r := range res {
					m := map[string]any{"target": pos[i], "addr": fmt.Sprintf("%#08x", r.Addr), "len": reqs[i].Len}
					if r.Status != 0 {
						code = ExitFailed
						m["error"] = "unreadable on the console"
						fmt.Fprintf(&b, "%s (%#08x): unreadable on the console\n", pos[i], r.Addr)
					} else {
						m["hex"] = hex.EncodeToString(r.Data)
						if v, ok := leValue(r.Data); ok {
							m["value"] = v
						}
						fmt.Fprintf(&b, "%s (%#08x): %s\n", pos[i], r.Addr, describeBytesN(r.Data, *full))
					}
					out = append(out, m)
				}
				for _, n := range notes {
					fmt.Fprintln(&b, n)
				}
				c.Detail = fmt.Sprintf("%d targets tag=%s", len(pos), s.Hello.Tag)
				c.Emit(map[string]any{"ok": code == ExitOK, "build_tag": s.Hello.Tag, "peeks": out}, b.String())
				return code
			}
		},
	})
}
