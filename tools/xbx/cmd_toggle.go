package main

import (
	"flag"
	"fmt"
	"strings"
	"time"
)

func init() {
	register(&Cmd{
		Name:    "toggle",
		Short:   "switch a console feature on or off, or show it",
		Summary: "switch a named console feature on or off, or show it (camo); verified by reading the state back",
		Usage:   "xbx --ticket N toggle NAME on|off|show   |   xbx toggle --list",
		Help: `
A toggle is a row of tools/xbx/data/toggles.tsv: the symbol that is written, the values, the
symbol that is read to know the state, and whether the game applies the write at once (level) or
at the next frame (edge: the symbol is a request flag; the state symbol shows the result). Symbols
resolve in the build map of the console's own build (the tag from the hello).

on / off: reads the state first; if it already is what you asked, nothing is written. Otherwise it
writes the request and polls the state (every toggle_poll_ms) for up to toggle_verify_ms (default
2 s) until it reads as asked: the command exits 0 only when the console shows the new state.
show: prints the state (on, off, or other with the raw value) and writes nothing.
--list: prints the toggles in data/toggles.tsv; talks to nothing and needs no seat.

Start of the list: camo (active camo on the player; TELEM builds; needs a level with a player: a
request outside a level, or within 10 Presents of the previous one, is dropped and the verify fails).

Arguments:
  --list   list the toggles

Example:
  xbx --ticket 628 toggle camo on
  xbx --ticket 628 toggle camo show --json

Exit codes: 0 the console shows the asked state; 1 the write was refused or the state did not
change in time; 2 refused (unknown toggle or action, no seat, no symbols for the console's build); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			list := fs.Bool("list", false, "list the toggles")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				ts, err := loadToggles()
				if err != nil {
					return c.Fail(err.Error())
				}
				if *list {
					var b strings.Builder
					var rows []map[string]any
					for _, t := range ts {
						fmt.Fprintf(&b, "%-10s writes %s (%s), state %s, mode %s, boot %s\n           %s\n", t.Name, t.Symbol, t.Type, t.State, t.Mode, t.Boot, t.Note)
						rows = append(rows, map[string]any{"name": t.Name, "symbol": t.Symbol, "state": t.State, "mode": t.Mode, "boot": t.Boot, "note": t.Note})
					}
					c.Emit(map[string]any{"ok": true, "toggles": rows}, b.String())
					return ExitOK
				}
				if len(pos) != 2 {
					return c.Refuse("usage", "want: toggle NAME on|off|show (see: xbx toggle --help)", nil)
				}
				t, err := findToggle(ts, pos[0])
				if err != nil {
					return c.Refuse("no-toggle", err.Error(), nil)
				}
				act := pos[1]
				if act != "on" && act != "off" && act != "show" {
					return c.Refuse("bad-action", fmt.Sprintf("action %q: want on, off or show", act), nil)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				sym, err := s.symsFor(t.Symbol, t.State)
				if err != nil {
					return c.Refuse("no-symbols", err.Error(), nil)
				}
				setAddr, err := parseAddr(t.Symbol, sym)
				if err != nil {
					return c.Refuse("no-symbols", err.Error(), nil)
				}
				stAddr, err := parseAddr(t.State, sym)
				if err != nil {
					return c.Refuse("no-symbols", err.Error(), nil)
				}
				read := func() (string, []byte, error) {
					r, err := s.X.Peek([]PeekReq{{stAddr, t.stateWidth()}}, s.Deadline)
					if err != nil {
						return "", nil, err
					}
					if r[0].Status != 0 {
						return "", nil, fmt.Errorf("the state %s (%#x) is not readable on the console: is this a TELEM build?", t.State, stAddr)
					}
					return t.stateOf(r[0].Data), r[0].Data, nil
				}
				before, raw, err := read()
				if err != nil {
					return c.Fatal(s, err)
				}
				res := map[string]any{"ok": true, "toggle": t.Name, "before": before, "build_tag": s.Hello.Tag}
				if act == "show" {
					c.Detail = fmt.Sprintf("%s %s", t.Name, before)
					res["state"], res["raw"] = before, fmt.Sprintf("%x", raw)
					c.Emit(res, fmt.Sprintf("%s: %s (%s = %s)\n", t.Name, before, t.State, describeBytes(raw)))
					return ExitOK
				}
				if t.Mode == "pulse" {
					if act != "on" {
						return c.Refuse("bad-action", fmt.Sprintf("%s is a one-shot request: only 'toggle %s on' fires it", t.Name, t.Name), nil)
					}
					sts, err := s.X.Poke([]PokeReq{{setAddr, t.On}}, s.Deadline)
					if err != nil {
						return c.Fatal(s, err)
					}
					if sts[0] != 0 {
						return c.Fail(fmt.Sprintf("toggle %s: writing %s (%#x): %s", t.Name, t.Symbol, setAddr, pokeStatusText(sts[0])))
					}
					verify, _ := s.Timings.Millis("toggle_verify_ms")
					poll, _ := s.Timings.Millis("toggle_poll_ms")
					wrote := time.Now()
					for {
						time.Sleep(poll)
						last, raw, err := read()
						if err != nil {
							return c.Fatal(s, err)
						}
						if last == "off" {
							c.Detail = fmt.Sprintf("%s fired, taken after %.0fms", t.Name, ms(time.Since(wrote)))
							c.Emit(map[string]any{"ok": true, "toggle": t.Name, "wrote": true, "taken_ms": ms(time.Since(wrote)), "build_tag": s.Hello.Tag},
								fmt.Sprintf("%s: request written, the game took it after %.0f ms\n", t.Name, ms(time.Since(wrote))))
							return ExitOK
						}
						if time.Since(wrote) >= verify {
							c.Detail = t.Name + " not taken"
							return c.Fail(fmt.Sprintf("toggle %s: wrote %s but the game has not taken it after %.1f s (%s = %s). %s", t.Name, t.Symbol, time.Since(wrote).Seconds(), t.State, describeBytes(raw), t.Note))
						}
					}
				}
				if before == act {
					c.Detail = fmt.Sprintf("%s already %s", t.Name, act)
					res["state"], res["wrote"] = act, false
					c.Emit(res, fmt.Sprintf("%s: already %s, nothing written\n", t.Name, act))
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
					return c.Fail(fmt.Sprintf("toggle %s: writing %s (%#x): %s", t.Name, t.Symbol, setAddr, pokeStatusText(sts[0])))
				}
				verify, err := s.Timings.Millis("toggle_verify_ms")
				if err != nil {
					return c.Fail(err.Error())
				}
				poll, err := s.Timings.Millis("toggle_poll_ms")
				if err != nil {
					return c.Fail(err.Error())
				}
				wrote := time.Now()
				last := before
				for {
					last, raw, err = read()
					if err != nil {
						return c.Fatal(s, err)
					}
					if last == act || time.Since(wrote) >= verify {
						break
					}
					time.Sleep(poll)
				}
				took := time.Since(wrote)
				res["after"], res["state"], res["wrote"], res["verify_ms"] = last, last, true, ms(took)
				if last != act {
					c.Detail = fmt.Sprintf("%s %s->%s not verified", t.Name, before, last)
					res["ok"] = false
					msg := fmt.Sprintf("toggle %s %s: wrote %s but %s still reads %s after %.1f s. %s", t.Name, act, t.Symbol, t.State, describeBytes(raw), took.Seconds(), t.Note)
					if c.JSON {
						res["error"] = msg
						c.Emit(res, "")
					} else {
						c.Errorf("xbx: %s\n", msg)
					}
					return ExitFailed
				}
				c.Detail = fmt.Sprintf("%s %s->%s %.0fms", t.Name, before, last, ms(took))
				c.Emit(res, fmt.Sprintf("%s: %s -> %s, verified by %s = %s after %.0f ms\n", t.Name, before, last, t.State, describeBytes(raw), ms(took)))
				return ExitOK
			}
		},
	})
}
