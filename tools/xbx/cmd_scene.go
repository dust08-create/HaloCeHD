package main

import (
	"fmt"
	"slices"
	"strings"
)

// scene ls / load / save: bookmarks anywhere in a level. A scene restores the full game state, so a
// load puts the player back at exactly that spot (0.4 s on the same map, about 2 to 13 s from another).

func init() {
	register(&Cmd{
		Name:  "scene ls",
		Short: "list the saved scenes with level and note",
		Usage: "xbx scene ls [--level L] [--console]",
		Help: `
Lists saved scenes in data/scenes.tsv (and D:\h720dev\scenes with --console).
Example: xbx scene ls --level a30
Exit codes: 0 listed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			level := fs.String("level", "", "only this level")
			con := fs.Bool("console", false, "also check the console's disk")
			return func(c *Ctx, _ xss) int {
				rows, err := loadScenes()
				if err != nil {
					return c.FailErr(err)
				}
				on := xmb{}
				if *con {
					if rc := c.withSession(func(s *Session) int {
						dir, pre := "", "scene_" // a build that predates #700 keeps its scenes in the root
						if s.NewLayout() {
							dir, pre = devRoot+"/scenes", devRoot+"/scenes/"
						}
						es, err := s.Ls(dir, s.Soon())
						if err != nil && !missingFolder(err) {
							return c.Fatal(s, err)
						}
						for _, e := range es {
							if n, ok := strings.CutPrefix(e.Path, pre); ok && xsuf(xlow(n), ".bin") {
								on[n[:len(n)-4]] = true
							}
						}
						return ExitOK
					}); rc != ExitOK {
						return rc
					}
					for n := range on {
						if _, ok := findScene(rows, n); !ok {
							rows = append(rows, SceneRow{Name: n, Level: levelFromSceneName(n), Note: "untracked: on the console, no row in scenes.tsv"})
						}
					}
				}
				sortScenes(rows)
				var b xsb
				var out []M
				for _, r := range rows {
					if *level != "" && r.Level != *level {
						continue
					}
					mark := ""
					if *con && !on[r.Name] {
						mark = " [missing on the console]"
					}
					xfp(&b, "%-22s %-4s diff %s  %s%s\n", r.Name, r.Level, r.Diff, r.Note, mark)
					out = append(out, M{"name": r.Name, "level": r.Level, "map": r.Map, "diff": r.Diff, "note": r.Note, "on_console": on[r.Name]})
				}
				xfp(&b, "%d scenes\n", len(out))
				c.Detail = xsp("%d scenes", len(out))
				c.Emit(M{"ok": true, "scenes": out}, b.String())
				return ExitOK
			}
		},
	})
	register(&Cmd{
		Name:  "scene load",
		Short: "jump to a saved scene",
		Usage: "xbx --ticket N scene load NAME [--map LEVEL] [--diff D]",
		Help: `
Loads D:\h720dev\scenes\NAME.bin (loading its level first if needed).
Example: xbx --ticket 632 scene load a30_cliff
Exit codes: 0 loaded; 1 failed; 2 refused; 3 console down; 4 CRASHED.`,
		Setup: func(fs xfs) xrun {
			mp := fs.String("map", "", "level of the scene when it has no row")
			diff := fs.String("diff", "", "difficulty: easy, normal, hard, legendary (default: the row's, else unchanged)")
			return func(c *Ctx, pos xss) int {
				if len(pos) != 1 {
					return c.Refuse("usage", "want: scene load NAME")
				}
				name := pos[0]
				rows, err := loadScenes()
				if err != nil {
					return c.FailErr(err)
				}
				level, d, code, msg := resolveScene(rows, name, *mp, *diff)
				if code != "" {
					return c.Refuse(code, msg)
				}
				pm, err := loadPads()
				if err != nil {
					return c.FailErr(err)
				}
				return c.withSession(func(s *Session) int {
					note, err := s.EnsureMenu(pm, c.Ticket)
					if err != nil {
						return c.Fatal(s, err)
					}
					r, err := s.SceneLoad(name, mapPathOf(level), d)
					if err != nil {
						return c.Fatal(s, err)
					}
					c.Detail = xsp("%s level %s %.1fs", name, level, r.Wall)
					c.Emit(M{"ok": true, "scene": name, "level": level, "wall_s": r.Wall, "console_ms": r.Millis, "ensure": note},
						xsp("scene %s loaded (level %s) in %.1f s (console %d ms); %s\n", name, level, r.Wall, r.Millis, note))
					return ExitOK
				})
			}
		},
	})
	register(&Cmd{
		Name:  "scene save",
		Short: "bookmark the current spot as a scene",
		Usage: "xbx --ticket N scene save NAME [--note TEXT]",
		Help: `
Saves the running level state to D:\h720dev\scenes\NAME.bin and records it in agent/scenes.local.tsv.

Arguments:
  NAME        scene name
  --note TEXT description

Example:
  xbx --ticket 632 scene save a30_cliff --note "cliff view"

Exit codes: 0 saved; 1 failed; 2 refused; 3 console down; 4 CRASHED.`,
		Setup: func(fs xfs) xrun {
			note := fs.String("note", "", "one-line note: where this is and why it is worth coming back to")
			return func(c *Ctx, pos xss) int {
				if len(pos) != 1 {
					return c.Refuse("usage", "want: scene save NAME [--note TEXT]")
				}
				name := pos[0]
				if !sceneNameRe.MatchString(name) {
					return c.Refuse("bad-name", xsp("scene name %q: want 1 to 32 characters of A-Z a-z 0-9 _ -", name))
				}
				return c.withSession(func(s *Session) int {
					st, _, err := s.X.Status(s.Soon())
					if err != nil {
						return c.Fatal(s, err)
					}
					if st.Map == "ui" || st.Map == "" {
						return c.Refuse("not-in-level", "the console is in the menu map, not in a level: load a level first (xbx map NAME or scene load)")
					}
					warn := ""
					if !xpre(name, st.Map+"_") {
						warn = xsp("warning: the name does not start with the running level (%s_...): the convention is <level>_<zone>\n", st.Map)
					}
					diff := "1"
					if da, err := s.Timings.Addr("difficulty_addr"); err == nil {
						if d, ok, err := s.X.peek1(da, 2, s.Soon()); err == nil && ok && le16(d, 0) < 4 {
							diff = fmt.Sprint(le16(d, 0))
						}
					}
					// the owning folder's cap (D-proc-216): the oldest scene no table lists goes before the new one is written
					// (overwriting a name that is already there needs no room)
					if !s.NewLayout() {
						// the build predates the h720dev folders: its scenes sit in the root, no cap of ours applies
					} else if es, lerr := s.Ls(devRoot+"/scenes", s.Soon()); lerr == nil {
						if !slices.ContainsFunc(es, func(e LsEntry) bool { return strings.EqualFold(e.Path, devRoot+"/scenes/"+name+".bin") }) {
							rr, merr := s.MakeRoom("scenes", 1, 0, protectedScenes(name))
							if merr != nil {
								return c.Fatal(s, merr)
							}
							if len(rr.Removed) > 0 {
								warn += xsp("removed %s (the oldest scene no table lists: the folder keeps %d)\n", xjoin(rr.Removed, ", "), devFolders[0].Entries)
							}
							for _, n := range rr.Notes {
								warn += "note: " + n + "\n"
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
						return c.FailErr(err)
					}
					rows, err := loadLocalScenes()
					if err != nil {
						return c.FailErr(err)
					}
					row := SceneRow{Name: name, Level: st.Map, Map: mapPathOf(st.Map), Diff: diff, Note: *note}
					if old, ok := findScene(all, name); ok && *note == "" {
						row.Note = old.Note
					}
					if err := saveLocalScenes(upsertScene(rows, row)); err != nil {
						return c.Fail("the scene is saved on the console but agent/scenes.local.tsv could not be written: " + err.Error())
					}
					c.Detail = xsp("%s level %s %.1fs", name, st.Map, r.Wall)
					c.Emit(M{"ok": true, "scene": name, "level": st.Map, "wall_s": r.Wall, "console_ms": r.Millis, "warning": xtrim(warn)},
						xsp("%sscene %s saved (level %s) in %.1f s; row written to agent/scenes.local.tsv (local, untracked: the checkout stays clean)\n", warn, name, st.Map, r.Wall))
					return ExitOK
				})
			}
		},
	})
}
