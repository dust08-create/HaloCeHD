package main

import (
	"fmt"
	"io"
)

func walkMenuLogs(c *Ctx, s *Session, pm PadMap, steps []MenuStep, look bool, to io.Writer) ([]MenuLog, error) {
	return s.WalkMenu(pm, c.Ticket, steps, look, func(l MenuLog) {
		if !c.JSON {
			xfp(to, "  %s step %d: press %s", l.Route, l.Step, l.Press)
			if l.After != "" {
				xfp(to, " -> %s", l.After)
			}
			if l.Look != "" {
				xfp(to, "  [%s]", l.Look)
			}
			fmt.Fprintln(to)
		}
	})
}

// map NAME: the game's own menus, driven live (D-proc-153). menu: where am I, or walk a route.

func init() {
	regS("map", "go to a level through the game's menus, or --direct", "xbx --ticket N map LEVEL [--diff D] [--look] [--direct]", `
Loads a campaign level via the menus (or directly via --direct).
Example:
  xbx --ticket 632 map a30 --direct

Exit codes: 0 loaded; 1 failed; 2 refused; 3 console down; 4 CRASHED.`, func(fs xfs) xrun {
		diff := fs.String("diff", "", "difficulty")
		direct := fs.Bool("direct", false, "load the map at once, no menus")
		from := fs.String("from", "", "the level the carousel opens on (default: the level last played, remembered in agent/menu_last.json)")
		look := fs.Bool("look", false, "a tiny picture after each menu step")
		return func(c *Ctx, pos xss) int {
			if len(pos) != 1 {
				return c.use("want: map LEVEL")
			}
			level, err := levelOf(pos[0])
			mustROK("bad-map", err)
			if level == "ui" {
				return c.Refuse("no-ui-load", "a direct load of the menu map leaves the bare background with no menu (#225, #579). To get back to the main menu use: xbx relaunch (map ui is refused before the console is touched)")
			}
			d, err := diffOf(*diff)
			mustROK("bad-diff", err)
			pm := must(loadPads())
			levels := must(loadLevels())
			m := must(loadMenus())
			if !*direct && level != "ui" && !xhas(levels, level) {
				return c.Refuse("no-route", xsp("%s is not in the campaign carousel (%s); use --direct to load it without the menus", level, xjoin(levels, " ")))
			}
			if *from != "" && !xhas(levels, *from) {
				return c.Refuse("bad-from", xsp("--from %q: want one of %s", *from, xjoin(levels, " ")))
			}
			return c.withSession(func(s *Session) int {
				if *direct {
					r := mustS(s.DirectMap(level, d))
					c.Detail = xsp("%s direct %.1fs", level, r.Wall)
					return c.ok(M{"level": level, "direct": true, "wall_s": r.Wall}, xsp("map %s loaded directly in %.1f s\n", level, r.Wall))
				}
				t0 := xnow()
				st, _ := mustS2(s.status())
				var text xsb
				// the carousel opens on the level last played from it (and wraps): where it stands is needed
				start := *from
				if start == "" && xhas(levels, st.Map) {
					start = st.Map
				}
				if start == "" {
					start = readMenuLast()
				}
				if !xhas(levels, start) {
					return c.Refuse("no-start", "the carousel wraps and opens on the level last played (any map xbx saw a level in is remembered), which is not known here: give --from LEVEL (the level highlighted on the level select screen: xbx shot --size half shows it)")
				}
				if st.Map != "ui" {
					rememberLevel(st.Map)
					mustS(s.Relaunch("", "", 0, 0))
					if _, ok, err := s.WaitScreen("the_main_menu", 30*xsec, 300*xms); err != nil || !ok {
						return c.Fail("relaunched from level " + st.Map + " but the main menu did not come up")
					}
					xfp(&text, "was in level %s: relaunched to the main menu first\n", st.Map)
				}
				mustS(s.EnsureMenu(pm, c.Ticket))
				if d != 0xFF {
					xfp(&text, "note: --diff is chosen by the menu route (data/menus.tsv), not forced\n")
				}
				cp := must(carouselPresses(levels, start, level))
				steps := append([]MenuStep{}, m["campaign-open"]...)
				if len(cp) > 0 {
					steps = append(steps, MenuStep{Route: "carousel", N: 1, Expect: "solo_level_select_screen", Press: cp, Note: start + " to " + level})
				}
				steps = append(steps, m["campaign-go"]...)
				if len(steps) < 4 {
					return c.Fail("data/menus.tsv needs the routes campaign-open and campaign-go")
				}
				logs, err := walkMenuLogs(c, s, pm, steps, *look, c.Err)
				if err != nil {
					if mf, ok := err.(*MenuFail); ok {
						c.Detail = "menu stop " + mf.Why
						msg := mf.Error()
						if mf.Route == "carousel" {
							msg += xsp("; a stale carousel start is the likely cause (xbx assumed it opened on %s; it opens on the level last played). Next: open the picture, read the highlighted level, run xbx map %s --from THAT_LEVEL", start, level)
						}
						return c.Fail(msg)
					}
					return c.Fatal(s, err)
				}
				wait, _ := s.jobWait()
				var last StatusInfo
				for end := xnow().Add(wait); xnow().Before(end); {
					if last, _, err = s.status(); err == nil {
						mustSOK(s.checkBoot(last.Boot, "the level load"))
						if last.Map != "ui" && last.Map != "" && last.Ticks > 5 {
							break
						}
					}
					xslp(200 * xms)
				}
				if xhas(levels, last.Map) {
					writeMenuLast(last.Map) // what the carousel will open on next time
				}
				if last.Map != level {
					msg := xsp("the menu route ended but the console's map is %q, not %q (waited %v).", last.Map, level, wait)
					if real := staleStart(levels, last.Map, cp); real != "" && real != start {
						msg += xsp(" The carousel was not on %s: it opened on %s. Next: xbx map %s --from %s", start, real, level, real)
					} else {
						msg += xsp(" Next: xbx status --screen to see where the console is, then xbx map %s --from LEVEL_HIGHLIGHTED_ON_THE_SELECT_SCREEN (xbx shot shows it); if the console restarted, the owner relaunched it: xbx status shows the build", level)
					}
					return c.Fail(msg)
				}
				wall := xsince(t0).Seconds()
				c.Detail = xsp("%s via menus %.1fs", level, wall)
				xfp(&text, "map %s up through the menus in %.1f s (%d steps)\n", level, wall, len(logs))
				return c.ok(M{"level": level, "direct": false, "wall_s": wall, "steps": logs}, text.String())
			})
		}
	})
	regS("menu", "show the screen id, or walk a menu route", "xbx --ticket N menu [ROUTE] [--list] [--look]", `
Prints current UI screen id, or walks a route in data/menus.tsv (--list lists routes).
Example: xbx --ticket 632 menu
Exit codes: 0 ok; 1 failed; 2 refused; 3 console down; 4 CRASHED.`, func(fs xfs) xrun {
		list := fs.Bool("list", false, "list the routes")
		look := fs.Bool("look", false, "a tiny picture after each step")
		return func(c *Ctx, pos xss) int {
			m := must(loadMenus())
			routes := routeNames(m)
			if *list {
				var b xsb
				for _, n := range routes {
					st := m[n]
					xfp(&b, "%-14s %d steps: %s\n", n, len(st), st[0].Note)
				}
				return c.ok(M{"routes": routes}, b.String())
			}
			var steps []MenuStep
			if len(pos) > 1 {
				return c.use("want: menu [ROUTE]")
			}
			if len(pos) == 1 {
				if steps = m[pos[0]]; len(steps) == 0 {
					return c.Refuse("no-route", xsp("no route %q in data/menus.tsv (routes: %s)", pos[0], xjoin(routes, ", ")))
				}
			}
			pm := must(loadPads())
			return c.withSession(func(s *Session) int {
				if len(pos) == 0 {
					sc := mustS(s.Screen())
					c.Detail = sc.String()
					return c.ok(M{"screen": sc}, "screen: "+sc.String()+"\n")
				}
				logs, err := walkMenuLogs(c, s, pm, steps, *look, c.Out)
				if err != nil {
					if mf, ok := err.(*MenuFail); ok {
						return c.FailErr(mf)
					}
					return c.Fatal(s, err)
				}
				sc, _ := s.Screen()
				return c.ok(M{"steps": logs, "screen": sc}, xsp("route %s done: %s\n", pos[0], sc.String()))
			})
		}
	})
}
