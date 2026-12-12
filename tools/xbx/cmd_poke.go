package main

import (
	"encoding/hex"
	"flag"
	"fmt"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "poke",
		Short:   "write console memory by address or symbol",
		Summary: "write console memory, raw or by symbol, several targets in one call; --code for code bytes",
		Usage:   "xbx --ticket N poke [--code] SPEC=TYPE:VALUE...",
		Help: `
Writes memory on the console. Every SPEC=VALUE is sent in the same call, packed into as few
datagrams as fit (up to 64 entries and 1400 request bytes each). The console parses a whole
datagram before it writes a byte, and a resent request is replayed from its reply cache, never
executed twice. Several datagrams are not atomic together.

SPEC is a raw address 0x4a6e00, a symbol (exact name, resolved in the console's own build) or
either plus an offset, as for peek. VALUE is TYPE:VALUE, little-endian as the console reads it:
u8:N, u16:N, u32:N, i32:N, f32:X, hex:AABBCC (N is decimal or 0x hex). Example: cm_req=u32:1.

A plain poke is applied at once in the console's receive handler, so it can race the game thread.
Refused by the console (per entry, exit 1): the read-only image (use --code), memory that is not
readable, and the link's own memory (stub pages, frame pool, sessions).

--code writes code bytes (cpoke: at most 64 bytes, in the code range only, interrupts off with
write-protect cleared around the copy, then a read-back). With --code each SPEC=VALUE is one
cpoke and the read-back is shown; a hook site of the link itself is refused. Code pokes go into
the live image: every one is a decision, never a guess.

Arguments:
  --code   code poke (cpoke) instead of a plain poke

Example:
  xbx --ticket 628 poke cm_req=u32:1
  xbx --ticket 628 poke --code 0x109a80=hex:c3

Exit codes: 0 every write accepted; 1 some write refused by the console; 2 refused (bad SPEC or VALUE, no symbols for the console's build, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			code := fs.Bool("code", false, "code poke")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) == 0 {
					return c.Refuse("no-target", "give at least one SPEC=TYPE:VALUE (see: xbx poke --help)", nil)
				}
				if rc, ok := c.RequireSeat(); !ok {
					return rc
				}
				for _, p := range pos {
					if !needsSymbols(specsOf([]string{p})[0]) {
						if _, err := parsePokeSpec(p, nil); err != nil {
							return c.Refuse("bad-target", err.Error(), nil)
						}
					} else if _, v, ok := strings.Cut(p, "="); !ok {
						return c.Refuse("bad-target", fmt.Sprintf("%q: want SPEC=TYPE:VALUE, for example cm_req=u32:1", p), nil)
					} else if _, err := parseValue(v); err != nil {
						return c.Refuse("bad-target", err.Error(), nil)
					}
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				sym, err := s.symsFor(specsOf(pos)...)
				if err != nil {
					return c.Refuse("no-symbols", err.Error(), nil)
				}
				var reqs []PokeReq
				for _, p := range pos {
					r, err := parsePokeSpec(p, sym)
					if err != nil {
						return c.Refuse("bad-target", err.Error(), nil)
					}
					if *code && len(r.Data) > 64 {
						return c.Refuse("too-long", fmt.Sprintf("%q: a code poke writes at most 64 bytes", p), nil)
					}
					reqs = append(reqs, r)
				}
				if sym != nil {
					if t, terr := s.Symbols(); terr == nil {
						for i, p := range pos {
							name, _, _ := strings.Cut(specsOf([]string{p})[0], "+")
							if why := detBitRefusal(name, reqs[i].Data, t); why != "" {
								return c.Refuse("det-ctr-needed", why, nil)
							}
						}
					}
				}
				exit := ExitOK
				var b strings.Builder
				var out []map[string]any
				if *code {
					for i, r := range reqs {
						st, rb, err := s.X.Cpoke(r.Addr, r.Data, s.Deadline)
						if err != nil {
							return c.Fatal(s, err)
						}
						m := map[string]any{"target": pos[i], "addr": fmt.Sprintf("%#08x", r.Addr), "status": st, "text": cpokeStatusText(st), "readback": hex.EncodeToString(rb)}
						out = append(out, m)
						if st != 0 {
							exit = ExitFailed
						}
						fmt.Fprintf(&b, "%s (%#08x): %s, read-back %s\n", pos[i], r.Addr, cpokeStatusText(st), hex.EncodeToString(rb))
					}
				} else {
					sts, err := s.X.Poke(reqs, s.Deadline)
					if err != nil {
						// A timeout in the middle: say which datagrams were applied before it. Poke is
						// not atomic over several datagrams, so the owner must know what is already in.
						for i, st := range sts {
							if st == pokeUnknown {
								continue
							}
							fmt.Fprintf(&b, "%s (%#08x, %d bytes): %s\n", pos[i], reqs[i].Addr, len(reqs[i].Data), pokeStatusText(st))
						}
						if b.Len() > 0 {
							c.Errorf("xbx: poke stopped part way; these were answered before it (the others may or may not have been applied):\n%s", b.String())
						}
						return c.Fatal(s, err)
					}
					for i, st := range sts {
						out = append(out, map[string]any{"target": pos[i], "addr": fmt.Sprintf("%#08x", reqs[i].Addr), "len": len(reqs[i].Data), "status": st, "text": pokeStatusText(st)})
						if st != 0 {
							exit = ExitFailed
						}
						fmt.Fprintf(&b, "%s (%#08x, %d bytes): %s\n", pos[i], reqs[i].Addr, len(reqs[i].Data), pokeStatusText(st))
					}
				}
				c.Detail = fmt.Sprintf("%d targets code=%v tag=%s", len(pos), *code, s.Hello.Tag)
				c.Emit(map[string]any{"ok": exit == ExitOK, "build_tag": s.Hello.Tag, "pokes": out}, b.String())
				return exit
			}
		},
	})
}
