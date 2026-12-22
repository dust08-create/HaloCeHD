package main

import "encoding/hex"

func init() {
	register(&Cmd{
		Name:  "poke",
		Short: "write console memory by address or symbol",
		Usage: "xbx --ticket N poke [--code] SPEC=TYPE:VALUE...",
		Help: `
Writes console memory (SPEC=TYPE:VALUE where TYPE is u8, u16, u32, i32, f32, hex).

Arguments:
  --code   write code range with CR0.WP cleared and read-back (max 64 B)

Example:
  xbx --ticket 628 poke cm_req=u32:1

Exit codes: 0 accepted; 1 refused by console; 2 refused locally; 3 console down.`,
		Setup: func(fs xfs) xrun {
			code := fs.Bool("code", false, "code poke")
			return func(c *Ctx, pos xss) int {
				if len(pos) == 0 {
					return c.Refuse("no-target", "give at least one SPEC=TYPE:VALUE (see: xbx poke --help)")
				}
				if rc, ok := c.RequireSeat(); !ok {
					return rc
				}
				for _, p := range pos {
					if !needsSymbols(specOf(p)) {
						if _, err := parsePokeSpec(p, nil); err != nil {
							return c.RefuseErr("bad-target", err)
						}
					} else if _, v, ok := xcut(p, "="); !ok {
						return c.Refuse("bad-target", xsp("%q: want SPEC=TYPE:VALUE, for example cm_req=u32:1", p))
					} else if _, err := parseValue(v); err != nil {
						return c.RefuseErr("bad-target", err)
					}
				}
				return c.withSession(func(s *Session) int {
					sym, rc := c.needSyms(s, specsOf(pos)...)
					if rc != 0 {
						return rc
					}
					var reqs xpw
					for _, p := range pos {
						r, err := parsePokeSpec(p, sym)
						if err != nil {
							return c.RefuseErr("bad-target", err)
						}
						if *code && len(r.Data) > 64 {
							return c.Refuse("too-long", xsp("%q: a code poke writes at most 64 bytes", p))
						}
						reqs = append(reqs, r)
					}
					if sym != nil {
						if t, terr := s.Symbols(); terr == nil {
							for i, p := range pos {
								name, _, _ := xcut(specOf(p), "+")
								if why := detBitRefusal(name, reqs[i].Data, t); why != "" {
									return c.Refuse("det-ctr-needed", why)
								}
							}
						}
					}
					exit := ExitOK
					var b xsb
					var out []M
					if *code {
						for i, r := range reqs {
							st, rb, err := s.X.Cpoke(r.Addr, r.Data, s.Deadline)
							if err != nil {
								return c.Fatal(s, err)
							}
							m := M{"target": pos[i], "addr": xsp("%#08x", r.Addr), "status": st, "text": cpokeStatusText(st), "readback": hex.EncodeToString(rb)}
							out = append(out, m)
							if st != 0 {
								exit = ExitFailed
							}
							xfp(&b, "%s (%#08x): %s, read-back %s\n", pos[i], r.Addr, cpokeStatusText(st), hex.EncodeToString(rb))
						}
					} else {
						line := func(i int, st uint16) {
							xfp(&b, "%s (%#08x, %d bytes): %s\n", pos[i], reqs[i].Addr, len(reqs[i].Data), pokeStatusText(st))
						}
						sts, err := s.X.Poke(reqs, s.Deadline)
						if err != nil {
							// A timeout in the middle: say which datagrams were applied before it. Poke is
							// not atomic over several datagrams, so the owner must know what is already in.
							for i, st := range sts {
								if st != pokeUnknown {
									line(i, st)
								}
							}
							if b.Len() > 0 {
								c.Errorf("xbx: poke stopped part way; these were answered before it (the others may or may not have been applied):\n%s", b.String())
							}
							return c.Fatal(s, err)
						}
						for i, st := range sts {
							out = append(out, M{"target": pos[i], "addr": xsp("%#08x", reqs[i].Addr), "len": len(reqs[i].Data), "status": st, "text": pokeStatusText(st)})
							if st != 0 {
								exit = ExitFailed
							}
							line(i, st)
						}
					}
					c.Detail = xsp("%d targets code=%v tag=%s", len(pos), *code, s.Hello.Tag)
					c.Emit(M{"ok": exit == ExitOK, "build_tag": s.Hello.Tag, "pokes": out}, b.String())
					return exit
				})
			}
		},
	})
}
