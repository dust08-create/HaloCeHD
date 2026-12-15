package main

import (
	"flag"
	"fmt"
	"slices"
	"strings"
	"time"
)

// map NAME: the game's own menus, driven live (D-proc-153). menu: where am I, or walk a route.

func logLine(l MenuLog) string {
	s := fmt.Sprintf("  %s step %d: press %s", l.Route, l.Step, l.Press)
	if l.After != "" {
		s += " -> " + l.After
	}
	if l.Look != "" {
		s += "  [" + l.Look + "]"
	}
	return s
}

func init() {
	register(&Cmd{
		Name:    "map",
		Short:   "go to a level through the game's menus, or --direct",
		Summary: "go to a level through the game's own menus (checked with the screen id), or --direct to load it at once",
		Usage:   "xbx --ticket N map LEVEL [--diff D] [--look] [--direct]",
		Help: `
The default way to a level is the menus: from the main menu campaign-open, the level carousel (shortest way round, it wraps) and campaign-go of data/menus.tsv are walked
(each step: the screen it starts from, the presses, the screen it must reach; a wrong screen stops
the walk with a picture of what is there). One pad press first ends a playing attract video
(D-proc-152). From inside a level the console is relaunched to the main menu first (a direct load of the menu map leaves no menu drawn: #225).
--direct and scene load from the menu map first check a menu widget is on screen and refuse otherwise (recover: xbx launch).
--direct is the dev fallback: the console's own map request, no menus, 10 to 20 s.
--look saves a tiny picture after each menu step.

Arguments:
  LEVEL     a10 a30 a50 b30 b40 c10 c20 c40 d20 d40 (or levels\a30\a30)
  --diff D  easy, normal, hard or legendary (default: unchanged)
  --from L  the level the carousel opens on (it wraps and opens on the level last played; remembered in agent/menu_last.json)
  --direct  load the map at once without the menus
  --look    a picture after each step

Example:
  xbx --ticket 632 map a30 --look
  xbx --ticket 632 launch                  back to the main menu from a level

Exit codes: 0 the level is up; 1 a menu step went wrong (see the picture) or the load failed; 2 refused (no route, no seat); 3 console down; 4 the game CRASHED and was relaunched (JSON crashed true: the owner relaunches; xbx status shows the build; there is no crash record).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			diff := fs.String("diff", "", "difficulty")
			direct := fs.Bool("direct", false, "load the map at once, no menus")
			from := fs.String("from", "", "the level the carousel opens on (default: the level last played, remembered in agent/menu_last.json)")
			look := fs.Bool("look", false, "a tiny picture after each menu step")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 {
					return c.Refuse("usage", "want: map LEVEL", nil)
				}
				level, err := levelOf(pos[0])
				if err != nil {
					return c.Refuse("bad-map", err.Error(), nil)
				}
				if level == "ui" {
					return c.Refuse("no-ui-load", "a direct load of the menu map leaves the bare background with no menu (#225, #579). To get back to the main menu use: xbx launch (map ui is refused before the console is touched)", nil)
				}
				d, err := diffOf(*diff)
				if err != nil {
					return c.Refuse("bad-diff", err.Error(), nil)
				}
				pm, err := loadPads()
				if err != nil {
					return c.Fail(err.Error())
				}
				levels, err := loadLevels()
				if err != nil {
					return c.Fail(err.Error())
				}
				m, err := loadMenus()
				if err != nil {
					return c.Fail(err.Error())
				}
				if !*direct && level != "ui" && slices.Index(levels, level) < 0 {
					return c.Refuse("no-route", fmt.Sprintf("%s is not in the campaign carousel (%s); use --direct to load it without the menus", level, strings.Join(levels, " ")), nil)
				}
				if *from != "" && slices.Index(levels, *from) < 0 {
					return c.Refuse("bad-from", fmt.Sprintf("--from %q: want one of %s", *from, strings.Join(levels, " ")), nil)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				if *direct {
					r, err := s.DirectMap(level, d)
					if err != nil {
						return c.Fatal(s, err)
					}
					c.Detail = fmt.Sprintf("%s direct %.1fs", level, r.Wall)
					c.Emit(map[string]any{"ok": true, "level": level, "direct": true, "wall_s": r.Wall}, fmt.Sprintf("map %s loaded directly in %.1f s\n", level, r.Wall))
					return ExitOK
				}
				t0 := time.Now()
				st, _, err := s.X.Status(s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				var text strings.Builder
				// the carousel opens on the level last played from it (and wraps): where it stands is needed
				start := *from
				if start == "" && slices.Index(levels, st.Map) >= 0 {
					start = st.Map
				}
				if start == "" {
					start = readMenuLast()
				}
				if slices.Index(levels, start) < 0 {
					return c.Refuse("no-start", "the carousel wraps and opens on the level last played (any map xbx saw a level in is remembered), which is not known here: give --from LEVEL (the level highlighted on the level select screen: xbx shot --size half shows it)", nil)
				}
				if st.Map != "ui" {
					if _, err := s.Launch("", ""); err != nil {
						return c.Fatal(s, err)
					}
					if _, ok, err := s.WaitScreen("the_main_menu", 30*time.Second, 300*time.Millisecond); err != nil || !ok {
						return c.Fail("relaunched from level " + st.Map + " but the main menu did not come up")
					}
					fmt.Fprintf(&text, "was in level %s: relaunched to the main menu first\n", st.Map)
				}
				if _, err := s.EnsureMenu(pm, c.Ticket); err != nil {
					return c.Fatal(s, err)
				}
				if d != 0xFF {
					// the difficulty is a cell the walk's own menu choice sets; a direct request is not made from here
					fmt.Fprintf(&text, "note: --diff is chosen by the menu route (data/menus.tsv), not forced\n")
				}
				cp, err := carouselPresses(levels, start, level)
				if err != nil {
					return c.Fail(err.Error())
				}
				steps := append([]MenuStep{}, m["campaign-open"]...)
				if len(cp) > 0 {
					steps = append(steps, MenuStep{Route: "carousel", N: 1, Expect: "solo_level_select_screen", Press: cp, Note: start + " to " + level})
				}
				steps = append(steps, m["campaign-go"]...)
				if len(steps) < 4 {
					return c.Fail("data/menus.tsv needs the routes campaign-open and campaign-go")
				}
				logs, err := s.WalkMenu(pm, c.Ticket, steps, *look, func(l MenuLog) {
					if !c.JSON {
						c.Errorf("%s\n", logLine(l))
					}
				})
				if err != nil {
					if mf, ok := err.(*MenuFail); ok {
						c.Detail = "menu stop " + mf.Why
						msg := mf.Error()
						if mf.Route == "carousel" {
							msg += fmt.Sprintf("; a stale carousel start is the likely cause (xbx assumed it opened on %s; it opens on the level last played). Next: open the picture, read the highlighted level, run xbx map %s --from THAT_LEVEL", start, level)
						}
						return c.Fail(msg)
					}
					return c.Fatal(s, err)
				}
				// the level is up when the console's map name is the level and it ticks
				wait, _ := s.jobWait()
				end := time.Now().Add(wait)
				var last StatusInfo
				for time.Now().Before(end) {
					last, _, err = s.X.Status(s.Soon())
					if err == nil {
						if cerr := s.checkBoot(last.Boot, "the level load"); cerr != nil {
							return c.Fatal(s, cerr)
						}
					}
					if err == nil && last.Map != "ui" && last.Map != "" && last.Ticks > 5 { // any level: a wrong one is reported below, not waited out
						break
					}
					time.Sleep(200 * time.Millisecond)
				}
				if slices.Index(levels, last.Map) >= 0 {
					writeMenuLast(last.Map) // what the carousel will open on next time
				}
				if last.Map != level {
					msg := fmt.Sprintf("the menu route ended but the console's map is %q, not %q (waited %v).", last.Map, level, wait)
					if real := staleStart(levels, last.Map, cp); real != "" && real != start {
						msg += fmt.Sprintf(" The carousel was not on %s: it opened on %s. Next: xbx map %s --from %s", start, real, level, real)
					} else {
						msg += fmt.Sprintf(" Next: xbx status --screen to see where the console is, then xbx map %s --from LEVEL_HIGHLIGHTED_ON_THE_SELECT_SCREEN (xbx shot shows it); if the console restarted, the owner relaunched it: xbx status shows the build", level)
					}
					return c.Fail(msg)
				}
				c.Detail = fmt.Sprintf("%s via menus %.1fs", level, time.Since(t0).Seconds())
				fmt.Fprintf(&text, "map %s up through the menus in %.1f s (%d steps)\n", level, time.Since(t0).Seconds(), len(logs))
				c.Emit(map[string]any{"ok": true, "level": level, "direct": false, "wall_s": time.Since(t0).Seconds(), "steps": logs}, text.String())
				return ExitOK
			}
		},
	})
	register(&Cmd{
		Name:    "menu",
		Short:   "show the screen id, or walk a menu route",
		Summary: "which screen is up (the top widget's id), or walk a menu route from data/menus.tsv with each step checked",
		Usage:   "xbx --ticket N menu [ROUTE] [--list] [--look]",
		Help: `
Without ROUTE: prints the screen id (the name of the top UI widget, read with peeks: no picture) and the
map name. An agent navigates by this: press, check the id, decide, press again; take a tiny shot only
when the id is not enough.
With ROUTE: walks that route of data/menus.tsv (--list shows them). A step that does not reach its
screen stops with a picture. --look saves a tiny picture after each step.

Example:
  xbx --ticket 632 menu
  xbx --ticket 632 menu --list

Exit codes: 0 ok; 1 a step went wrong; 2 refused (no such route, no seat); 3 console down; 4 the game CRASHED and was relaunched (JSON crashed true: the owner relaunches; xbx status shows the build; there is no crash record).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			list := fs.Bool("list", false, "list the routes")
			look := fs.Bool("look", false, "a tiny picture after each step")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				m, err := loadMenus()
				if err != nil {
					return c.Fail(err.Error())
				}
				if *list {
					var b strings.Builder
					for _, n := range routeNames(m) {
						st := m[n]
						fmt.Fprintf(&b, "%-14s %d steps: %s\n", n, len(st), st[0].Note)
					}
					c.Emit(map[string]any{"ok": true, "routes": routeNames(m)}, b.String())
					return ExitOK
				}
				var steps []MenuStep
				if len(pos) > 1 {
					return c.Refuse("usage", "want: menu [ROUTE]", nil)
				}
				if len(pos) == 1 {
					if steps = m[pos[0]]; len(steps) == 0 {
						return c.Refuse("no-route", fmt.Sprintf("no route %q in data/menus.tsv (routes: %s)", pos[0], strings.Join(routeNames(m), ", ")), nil)
					}
				}
				pm, err := loadPads()
				if err != nil {
					return c.Fail(err.Error())
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				if len(pos) == 0 {
					sc, err := s.Screen()
					if err != nil {
						return c.Fatal(s, err)
					}
					c.Detail = sc.String()
					c.Emit(map[string]any{"ok": true, "screen": sc}, "screen: "+sc.String()+"\n")
					return ExitOK
				}
				logs, err := s.WalkMenu(pm, c.Ticket, steps, *look, func(l MenuLog) {
					if !c.JSON {
						c.Printf("%s\n", logLine(l))
					}
				})
				if err != nil {
					if mf, ok := err.(*MenuFail); ok {
						return c.Fail(mf.Error())
					}
					return c.Fatal(s, err)
				}
				sc, _ := s.Screen()
				c.Emit(map[string]any{"ok": true, "steps": logs, "screen": sc}, fmt.Sprintf("route %s done: %s\n", pos[0], sc.String()))
				return ExitOK
			}
		},
	})
}
