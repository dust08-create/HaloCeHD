package main

func init() {
	register(&Cmd{
		Name:  "peek",
		Short: "read console memory by address or symbol",
		Usage: "xbx --ticket N peek [--max-len N] [--hexdump|--u32] SPEC[:LEN]...",
		Help: `
Reads console memory by raw 0xADDR or symbol (SPEC[:LEN], default 4 B), served from the NIC receive DPC.

Arguments:
  --max-len N  override peek_max_len
  --full       print all bytes (default truncates >32 B)
  --hexdump    16 B/row hex + ASCII (implies --full)
  --u32        4 LE dwords/row (implies --full)

Example:
  xbx --ticket 628 peek --json telem_presents ks_idw

Exit codes: 0 all read; 1 unreadable/failed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			maxLen := fs.Int("max-len", 0, "longest range (0 = data/timings.tsv peek_max_len)")
			full := fs.Bool("full", false, "print every byte of a long range (the text shows the first 32 bytes; --json always has all)")
			hexdump := fs.Bool("hexdump", false, "16 B/row with ASCII")
			u32 := fs.Bool("u32", false, "4 LE dwords/row")
			return func(c *Ctx, pos xss) int {
				if *hexdump && *u32 {
					return c.Refuse("bad-args", "pick one of --hexdump, --u32")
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

// peekRows renders address rows as hexdump (16 B/row) or LE u32 (4/row).
func peekRows(a uint32, d xbs, u32 bool) string {
	s := ""
	for i := 0; i < len(d); i += 16 {
		r, t := d[i:min(i+16, len(d))], ""
		s += xsp("  %08x:", a+uint32(i))
		if u32 {
			j := 0
			for ; j+4 <= len(r); j += 4 {
				s += xsp(" 0x%08x", le32(r, j))
			}
			for _, b := range r[j:] {
				s += xsp(" %02x", b)
			}
		} else {
			for j, b := range r {
				if j == 8 {
					s += " "
				}
				s += xsp(" %02x", b)
				if b < 32 || b > 126 {
					b = '.'
				}
				t += string(b)
			}
			p := (16 - len(r)) * 3
			if len(r) <= 8 {
				p++
			}
			s += xsp("%*s |%s|", p, "", t)
		}
		s += "\n"
	}
	return s[:max(0, len(s)-1)]
}
