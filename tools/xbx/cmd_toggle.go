package main

import (
	"cmp"
	"time"
)

func init() {
	register(&Cmd{
		Name:  "toggle",
		Short: "switch a console feature on or off, or show it",
		Usage: "xbx --ticket N toggle NAME on|off|show   |   xbx toggle --list",
		Help: `
Reads or switches a toggle defined in tools/xbx/data/toggles.tsv and verifies the console state.

Arguments:
  --list   list available toggles (local, no seat)

Example:
  xbx --ticket 628 toggle camo on

Exit codes: 0 verified; 1 failed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			list := fs.Bool("list", false, "list the toggles")
			return func(c *Ctx, pos xss) int {
				ts, err := loadToggles()
				if err != nil {
					return c.FailErr(err)
				}
				if *list {
					var b xsb
					var rows []M
					for _, t := range ts {
						xfp(&b, "%-10s writes %s (%s), state %s, mode %s, boot %s\n           %s\n", t.Name, t.Symbol, t.Type, t.State, t.Mode, t.Boot, t.Note)
						rows = append(rows, M{"name": t.Name, "symbol": t.Symbol, "state": t.State, "mode": t.Mode, "boot": t.Boot, "note": t.Note})
					}
					c.Emit(M{"ok": true, "toggles": rows}, b.String())
					return ExitOK
				}
				if len(pos) != 2 {
					return c.Refuse("usage", "want: toggle NAME on|off|show (see: xbx toggle --help)")
				}
				t, err := findToggle(ts, pos[0])
				if err != nil {
					return c.RefuseErr("no-toggle", err)
				}
				act := pos[1]
				if !setOf("on", "off", "show")[act] {
					return c.Refuse("bad-action", xsp("action %q: want on, off or show", act))
				}
				return c.withSession(func(s *Session) int {
					sym, rc := c.needSyms(s, t.Symbol, t.State)
					if rc != 0 {
						return rc
					}
					setAddr, e1 := parseAddr(t.Symbol, sym)
					stAddr, e2 := parseAddr(t.State, sym)
					if err := cmp.Or(e1, e2); err != nil {
						return c.RefuseErr("no-symbols", err)
					}
					read := func() (string, xbs, error) {
						d, err := s.X.peekMust(stAddr, t.stateWidth(), s.Deadline, xsp("the state %s (%#x) is not readable on the console: is this a dev build?", t.State, stAddr))
						if err != nil {
							return "", nil, err
						}
						return t.stateOf(d), d, nil
					}
					before, raw, err := read()
					if err != nil {
						return c.Fatal(s, err)
					}
					res := M{"ok": true, "toggle": t.Name, "before": before, "build_tag": s.Hello.Tag}
					if act == "show" {
						c.Detail = xsp("%s %s", t.Name, before)
						res["state"], res["raw"] = before, xsp("%x", raw)
						c.Emit(res, xsp("%s: %s (%s = %s)\n", t.Name, before, t.State, describeBytes(raw)))
						return ExitOK
					}
					pulse := t.Mode == "pulse"
					if pulse && act != "on" {
						return c.Refuse("bad-action", xsp("%s is a one-shot request: only 'toggle %s on' fires it", t.Name, t.Name))
					}
					if !pulse && before == act {
						c.Detail = xsp("%s already %s", t.Name, act)
						res["state"], res["wrote"] = act, false
						c.Emit(res, xsp("%s: already %s, nothing written\n", t.Name, act))
						return ExitOK
					}
					val := t.On
					if act == "off" {
						val = t.Off
					}
					sts, err := s.X.Poke([]PokeReq{{setAddr, val}}, s.Deadline)
					if err != nil {
						return c.Fatal(s, err)
					}
					if sts[0] != 0 {
						return c.Fail(xsp("toggle %s: writing %s (%#x): %s", t.Name, t.Symbol, setAddr, pokeStatusText(sts[0])))
					}
					in, err := s.Timings.Ints("toggle_verify_ms", "toggle_poll_ms")
					if err != nil {
						return c.FailErr(err)
					}
					verify, poll := time.Duration(in[0])*time.Millisecond, time.Duration(in[1])*time.Millisecond
					want := act
					if pulse {
						want = "off"
					}
					wrote := time.Now()
					last := before
					for {
						if pulse {
							time.Sleep(poll)
						}
						last, raw, err = read()
						if err != nil {
							return c.Fatal(s, err)
						}
						if last == want || time.Since(wrote) >= verify {
							break
						}
						if !pulse {
							time.Sleep(poll)
						}
					}
					took := time.Since(wrote)
					if pulse {
						if last != want {
							c.Detail = t.Name + " not taken"
							return c.Fail(xsp("toggle %s: wrote %s but the game has not taken it after %.1f s (%s = %s). %s", t.Name, t.Symbol, took.Seconds(), t.State, describeBytes(raw), t.Note))
						}
						c.Detail = xsp("%s fired, taken after %.0fms", t.Name, ms(took))
						c.Emit(M{"ok": true, "toggle": t.Name, "wrote": true, "taken_ms": ms(took), "build_tag": s.Hello.Tag},
							xsp("%s: request written, the game took it after %.0f ms\n", t.Name, ms(took)))
						return ExitOK
					}
					res["after"], res["state"], res["wrote"], res["verify_ms"] = last, last, true, ms(took)
					if last != act {
						c.Detail = xsp("%s %s->%s not verified", t.Name, before, last)
						msg := xsp("toggle %s %s: wrote %s but %s still reads %s after %.1f s. %s", t.Name, act, t.Symbol, t.State, describeBytes(raw), took.Seconds(), t.Note)
						res["ok"], res["error"] = false, msg
						return c.errOut(ExitFailed, res, msg)
					}
					c.Detail = xsp("%s %s->%s %.0fms", t.Name, before, last, ms(took))
					c.Emit(res, xsp("%s: %s -> %s, verified by %s = %s after %.0f ms\n", t.Name, before, last, t.State, describeBytes(raw), ms(took)))
					return ExitOK
				})
			}
		},
	})
}
