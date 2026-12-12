package main

import (
	"flag"
	"fmt"
	"sort"
	"strings"
)

// scene ls / load / save: bookmarks anywhere in a level. A scene restores the full game state, so a
// load puts the player back at exactly that spot (0.4 s on the same map, about 2 to 13 s from another).

func init() {
	register(&Cmd{
		Name:    "scene ls",
		Short:   "list the saved scenes with level and note",
		Summary: "list the scene library: name, level, difficulty, a one-line note (--console also checks the console's disk)",
		Usage:   "xbx scene ls [--level L] [--console]",
		Help: `
Lists tools/xbx/data/scenes.tsv, the sidecar of the scenes on the console (D:\h720dev\scenes\NAME.bin).
The naming convention is <level>_<zone or encounter>: a30_cliff, b30_beach, c20_library_2. Build the
library up as you play: whenever you find a spot worth coming back to, scene save it with a note, so
any later agent can jump straight to that zone with scene load.
--console also lists the console's scene files (needs --ticket and the seat): a row whose .bin is
not on the console is marked missing, and a .bin with no row is listed as untracked.

Arguments:
  --level L    only this level (a10, a30, b30 ...)
  --console    check the console's disk too

Example:
  xbx scene ls --level a30

Exit codes: 0 listed; 2 refused; 3 console down (with --console).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			level := fs.String("level", "", "only this level")
			con := fs.Bool("console", false, "also check the console's disk")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, _ []string) int {
				rows, err := loadScenes()
				if err != nil {
					return c.Fail(err.Error())
				}
				on := map[string]bool{}
				if *con {
					s, rc := c.Open(*bind)
					if s == nil {
						return rc
					}
					defer s.Close()
					dir, pre := "", "scene_" // a build that predates #700 keeps its scenes in the root
					if s.NewLayout() {
						dir, pre = devRoot+"/scenes", devRoot+"/scenes/"
					}
					es, err := s.Ls(dir, s.Soon())
					if err != nil && !missingFolder(err) {
						return c.Fatal(s, err)
					}
					for _, e := range es {
						if n, ok := strings.CutPrefix(e.Path, pre); ok && strings.HasSuffix(strings.ToLower(n), ".bin") {
							on[strings.TrimSuffix(n, n[len(n)-4:])] = true
						}
					}
					for n := range on {
						if _, ok := findScene(rows, n); !ok {
							rows = append(rows, SceneRow{Name: n, Level: levelFromSceneName(n), Note: "untracked: on the console, no row in scenes.tsv"})
						}
					}
				}
				sort.SliceStable(rows, func(i, j int) bool {
					if rows[i].Level != rows[j].Level {
						return rows[i].Level < rows[j].Level
					}
					return rows[i].Name < rows[j].Name
				})
				var b strings.Builder
				var out []map[string]any
				for _, r := range rows {
					if *level != "" && r.Level != *level {
						continue
					}
					mark := ""
					if *con && !on[r.Name] {
						mark = " [missing on the console]"
					}
					fmt.Fprintf(&b, "%-22s %-4s diff %s  %s%s\n", r.Name, r.Level, r.Diff, r.Note, mark)
					out = append(out, map[string]any{"name": r.Name, "level": r.Level, "map": r.Map, "diff": r.Diff, "note": r.Note, "on_console": on[r.Name]})
				}
				fmt.Fprintf(&b, "%d scenes\n", len(out))
				c.Detail = fmt.Sprintf("%d scenes", len(out))
				c.Emit(map[string]any{"ok": true, "scenes": out}, b.String())
				return ExitOK
			}
		},
	})
	register(&Cmd{
		Name:    "scene load",
		Short:   "jump to a saved scene",
		Summary: "load a saved scene: the full game state of that spot (loads its level first when needed)",
		Usage:   "xbx --ticket N scene load NAME [--map LEVEL] [--diff D]",
		Help: `
Loads D:\h720dev\scenes\NAME.bin on the console. The level (and difficulty) come from the scene's row in
data/scenes.tsv, else from the name (a30_cliff is level a30), else --map. In the menu map one press first
ends an attract video (D-proc-152: a load asked for during the video is lost), then the scene loads;
the console loads the level first when it is not the current one. Waits for the console's result
(0.4 s same map, about 2 to 13 s from another map).

Example:
  xbx --ticket 632 scene load a30_cliff

Exit codes: 0 loaded; 1 the console failed the load; 2 refused (unknown scene, no seat); 3 console down; 4 the game CRASHED and was relaunched (JSON crashed true: the owner relaunches; xbx status shows the build; there is no crash record).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			mp := fs.String("map", "", "level of the scene when it has no row")
			diff := fs.String("diff", "", "difficulty: easy, normal, hard, legendary (default: the row's, else unchanged)")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 {
					return c.Refuse("usage", "want: scene load NAME", nil)
				}
				name := pos[0]
				rows, err := loadScenes()
				if err != nil {
					return c.Fail(err.Error())
				}
				row, known := findScene(rows, name)
				level := row.Level
				if *mp != "" {
					if level, err = levelOf(*mp); err != nil {
						return c.Refuse("bad-map", err.Error(), nil)
					}
				}
				if level == "" {
					level = levelFromSceneName(name)
				}
				if level == "" {
					return c.Refuse("no-level", fmt.Sprintf("scene %q has no row and its name does not start with a level: give --map LEVEL", name), nil)
				}
				ds := *diff
				if ds == "" && known {
					ds = row.Diff
				}
				d, err := diffOf(ds)
				if err != nil {
					return c.Refuse("bad-diff", err.Error(), nil)
				}
				if !sceneNameRe.MatchString(name) {
					return c.Refuse("bad-name", fmt.Sprintf("scene name %q: want 1 to 32 characters of A-Z a-z 0-9 _ -", name), nil)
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
				note, err := s.EnsureMenu(pm, c.Ticket)
				if err != nil {
					return c.Fatal(s, err)
				}
				r, err := s.SceneLoad(name, mapPathOf(level), d)
				if err != nil {
					return c.Fatal(s, err)
				}
				c.Detail = fmt.Sprintf("%s level %s %.1fs", name, level, r.Wall)
				c.Emit(map[string]any{"ok": true, "scene": name, "level": level, "wall_s": r.Wall, "console_ms": r.Millis, "ensure": note},
					fmt.Sprintf("scene %s loaded (level %s) in %.1f s (console %d ms); %s\n", name, level, r.Wall, r.Millis, note))
				return ExitOK
			}
		},
	})
	register(&Cmd{
		Name:    "scene save",
		Short:   "bookmark the current spot as a scene",
		Summary: "bookmark the running level's full state as a scene, with a note (the way to mark a benchmark spot)",
		Usage:   "xbx --ticket N scene save NAME [--note TEXT]",
		Help: `
Saves the game state of the running level (Halo's core save, then a copy to D:\h720dev\scenes\NAME.bin; the folder keeps at most 32 scenes, the oldest scene no table lists goes first) and adds
or updates the row of agent/scenes.local.tsv (local and untracked, so the checkout stays clean; name, level, map, difficulty, note). Name it <level>_<zone or
encounter> (a30_cliff): a name that does not start with the running level gets a warning. A scene worth
keeping for everyone is moved into data/scenes.tsv by the PM; the .bin stays on the console.
Needs a level to be running (not the menu).

Example:
  xbx --ticket 632 scene save a30_cliff --note "the cliff above the first bridge, looking at the sun"

Exit codes: 0 saved; 1 the console failed the save (not in a level, core save busy); 2 refused; 3 console down; 4 the game CRASHED and was relaunched (JSON crashed true: the owner relaunches; xbx status shows the build; there is no crash record).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			note := fs.String("note", "", "one-line note: where this is and why it is worth coming back to")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 {
					return c.Refuse("usage", "want: scene save NAME [--note TEXT]", nil)
				}
				name := pos[0]
				if !sceneNameRe.MatchString(name) {
					return c.Refuse("bad-name", fmt.Sprintf("scene name %q: want 1 to 32 characters of A-Z a-z 0-9 _ -", name), nil)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				st, _, err := s.X.Status(s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				if st.Map == "ui" || st.Map == "" {
					return c.Refuse("not-in-level", "the console is in the menu map, not in a level: load a level first (xbx map NAME or scene load)", nil)
				}
				warn := ""
				if !strings.HasPrefix(name, st.Map+"_") {
					warn = fmt.Sprintf("warning: the name does not start with the running level (%s_...): the convention is <level>_<zone>\n", st.Map)
				}
				diff := "1"
				if da, err := s.Timings.Addr("difficulty_addr"); err == nil {
					if r, err := s.X.Peek([]PeekReq{{da, 2}}, s.Soon()); err == nil && r[0].Status == 0 && le16(r[0].Data, 0) < 4 {
						diff = fmt.Sprint(le16(r[0].Data, 0))
					}
				}
				// the owning folder's cap (D-proc-216): the oldest scene no table lists goes before the new one is written
				// (overwriting a name that is already there needs no room)
				if !s.NewLayout() {
					// the build predates the h720dev folders: its scenes sit in the root, no cap of ours applies
				} else if es, lerr := s.Ls(devRoot+"/scenes", s.Soon()); lerr == nil {
					have := false
					for _, e := range es {
						have = have || strings.EqualFold(e.Path, devRoot+"/scenes/"+name+".bin")
					}
					if !have {
						if rr, merr := s.MakeRoom("scenes", 1, 0, protectedScenes(name)); merr != nil {
							return c.Fatal(s, merr)
						} else {
							if len(rr.Removed) > 0 {
								warn += fmt.Sprintf("removed %s (the oldest scene no table lists: the folder keeps %d)\n", strings.Join(rr.Removed, ", "), devFolders[0].Entries)
							}
							for _, n := range rr.Notes {
								warn += "note: " + n + "\n"
							}
						}
					}
				} else if !missingFolder(lerr) {
					return c.Fatal(s, lerr)
				}
				r, err := s.SceneSave(name)
				if err != nil {
					return c.Fatal(s, err)
				}
				all, err := loadScenes()
				if err != nil {
					return c.Fail(err.Error())
				}
				rows, err := loadLocalScenes()
				if err != nil {
					return c.Fail(err.Error())
				}
				row := SceneRow{Name: name, Level: st.Map, Map: mapPathOf(st.Map), Diff: diff, Note: *note}
				if old, ok := findScene(all, name); ok && *note == "" {
					row.Note = old.Note
				}
				if err := saveLocalScenes(upsertScene(rows, row)); err != nil {
					return c.Fail("the scene is saved on the console but agent/scenes.local.tsv could not be written: " + err.Error())
				}
				c.Detail = fmt.Sprintf("%s level %s %.1fs", name, st.Map, r.Wall)
				c.Emit(map[string]any{"ok": true, "scene": name, "level": st.Map, "wall_s": r.Wall, "console_ms": r.Millis, "warning": strings.TrimSpace(warn)},
					fmt.Sprintf("%sscene %s saved (level %s) in %.1f s; row written to agent/scenes.local.tsv (local, untracked: the checkout stays clean)\n", warn, name, st.Map, r.Wall))
				return ExitOK
			}
		},
	})
}
