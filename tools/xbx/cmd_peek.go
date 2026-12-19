package main

import "flag"

func init() {
	register(&Cmd{
		Name:  "peek",
		Short: "read console memory by address or symbol",
		Usage: "xbx --ticket N peek [--max-len N] [--hexdump|--u32] SPEC[:LEN]...",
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
  --hexdump     canonical dump, 16 bytes a row: ADDR: xx xx ... |ASCII| (implies --full; --json unchanged)
  --u32         little-endian dwords, 4 a row: ADDR: 0x........ ... (implies --full; trailing 1-3 bytes shown as bytes; --json unchanged)

Our kernel's stats block (#825): a --det-ctr dev build publishes the address of H720Stats (the kernel's data export 446, the counter block) as the variable ks_stats
(0 on a kernel without it). Read the address, then the block:
  xbx --ticket N peek ks_stats            -> the block's address
  xbx --ticket N peek 0xADDR:0x80 --full  -> its first 0x80 bytes (the field layout is in the kernel's H720Stats; names of its code are in: xbx sym --kernel)
Which kernel runs: xbx peek ks_id ks_idw (ks_idw feeds xbx sym --kernel --idw).

Example:
  xbx --ticket 628 peek cm_on cm_n_on 0x2e3594:2
  xbx --ticket 628 peek --json telem_presents

Exit codes: 0 all read; 1 some range unreadable or failed; 2 refused (bad SPEC, no symbols for the console's build, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, xss) int {
			maxLen := fs.Int("max-len", 0, "longest range (0 = data/timings.tsv peek_max_len)")
			full := fs.Bool("full", false, "print every byte of a long range (the text shows the first 32 bytes; --json always has all)")
			hexdump := fs.Bool("hexdump", false, "canonical 16-byte rows with ASCII (implies --full)")
			u32 := fs.Bool("u32", false, "little-endian dwords, 4 a row (implies --full)")
			return func(c *Ctx, pos xss) int {
				if *hexdump && *u32 {
					return c.Refuse("bad-args", "--hexdump and --u32 are alternatives: pick one (see: xbx peek --help)")
				}
				if len(pos) == 0 {
					return c.Refuse("no-target", "give at least one address or symbol (see: xbx peek --help)")
				}
				if code, ok := c.RequireSeat(); !ok {
					return code
				}
				if *maxLen == 0 {
					t, err := loadTimings()
					if err == nil {
						*maxLen, err = t.Int("peek_max_len")
					}
					if err != nil {
						return c.FailErr(err)
					}
				}
				// Syntax errors are refused before anything is sent: parse with a resolver that cannot resolve.
				for _, p := range pos {
					if spec, _, _ := xcut(p, ":"); !needsSymbols(spec) {
						if _, err := parsePeekSpec(p, nil, *maxLen); err != nil {
							return c.RefuseErr("bad-target", err)
						}
					}
				}
				return c.withSession(func(s *Session) int {
					sym, rc := c.needSyms(s, specsOf(pos)...)
					if rc != 0 {
						return rc
					}
					var notes xss
					if sym != nil {
						if t, terr := s.Symbols(); terr == nil {
							seen := xmb{}
							vis := false
							for _, p := range pos {
								name, _, _ := xcut(specOf(p), "+")
								if ovlCounterSyms[name] && !vis {
									vis = true
									if m := t.noManifest(); m != "" {
										return c.Refuse("no-manifest", name+": "+m)
									}
									if t.isDetCtr() {
										continue
									}
									if va, e := sym("se_vis"); e == nil {
										if d, ok, e := s.X.peek1(va, 4, s.Deadline); e == nil && ok {
											if v, ok := leValue(d); ok && v == 0 {
												return c.Refuse("counters-off", xsp("%s is counted only while the stats overlay is up (se_vis = 0 now: the counters are off, not zero); raise the stats level (BACK + DOWN) and read again, or use a --det-ctr dev build (#779)", name))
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
					var reqs xpr
					for _, p := range pos {
						r, err := parsePeekSpec(p, sym, *maxLen)
						if err != nil {
							return c.RefuseErr("bad-target", err)
						}
						reqs = append(reqs, r)
					}
					res, err := s.X.Peek(reqs, s.Deadline)
					if err != nil {
						return c.Fatal(s, err)
					}
					code := ExitOK
					b := ""
					var out []M
					for i, r := range res {
						m := M{"target": pos[i], "addr": xsp("%#08x", r.Addr), "len": reqs[i].Len}
						line := "unreadable on the console"
						if r.Status != 0 {
							code, m["error"] = ExitFailed, line
						} else {
							m["hex"] = xsp("%x", r.Data)
							if v, ok := leValue(r.Data); ok {
								m["value"] = v
							}
							line = describeBytesN(r.Data, *full)
							if *hexdump || *u32 {
								line = "\n" + peekRows(r.Addr, r.Data, *u32)
							}
						}
						b += xsp("%s (%#08x): %s\n", pos[i], r.Addr, line)
						out = append(out, m)
					}
					for _, n := range notes {
						b += n + "\n"
					}
					c.Detail = xsp("%d targets tag=%s", len(pos), s.Hello.Tag)
					c.Emit(M{"ok": code == ExitOK, "build_tag": s.Hello.Tag, "peeks": out}, b)
					return code
				})
			}
		},
	})
}

// peekRows renders a range as address rows: hexdump (16 B/row, ASCII gutter) or, with u32,
// 4 little-endian dwords a row (a trailing 1-3 bytes stay bytes, never padded into a dword).
func peekRows(addr uint32, d xbs, u32 bool) string {
	s := ""
	for i := 0; i < len(d); i += 16 {
		row, asc := d[i:min(i+16, len(d))], ""
		s += xsp("  %08x:", addr+uint32(i))
		if u32 {
			for j := 0; j+4 <= len(row); j += 4 {
				s += xsp(" 0x%08x", le32(row, j))
			}
			for _, b := range row[len(row)/4*4:] {
				s += xsp(" %02x", b)
			}
		} else {
			for j, b := range row {
				if j == 8 {
					s += " "
				}
				s += xsp(" %02x", b)
				if b >= 0x20 && b < 0x7f {
					asc += string(b)
				} else {
					asc += "."
				}
			}
			pad := (16 - len(row)) * 3
			if len(row) <= 8 {
				pad++
			}
			s += xsp("%*s |%s|", pad, "", asc)
		}
		s += "\n"
	}
	return s[:max(0, len(s)-1)]
}
