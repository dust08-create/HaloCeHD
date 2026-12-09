package main

import (
	"flag"
	"fmt"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "good show",
		Summary: "show the boot chain: dev.xbe, good.xbe, rescue.xbe and which builds they are",
		Usage:   "xbx --ticket N good show",
		Help: `
The console boots dev.xbe; if that boot fails the boot guard falls back to good.xbe, and then
to rescue.xbe (rescue image: ignores the ini, turns every mod feature off and serves the link). Never
a loop. This shows the three files on the console (crc32 and size) and, where the crc is that of
a build that ran through a deploy's health hold (agent/xbx_proven.json), which build it is.

Example:
  xbx --ticket 630 good show

Exit codes: 0 shown; 1 the console failed; 2 refused (no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, _ []string) int {
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				pv := loadProven()
				var b strings.Builder
				var rows []map[string]any
				for _, n := range []string{"dev.xbe", "good.xbe", "rescue.xbe"} {
					crc, size, ok, err := s.HashIf(n, s.Soon())
					if err != nil {
						return c.Fatal(s, err)
					}
					row := map[string]any{"file": n, "present": ok}
					if !ok {
						fmt.Fprintf(&b, "%-11s missing\n", n)
					} else {
						who := pv[crcKey(crc)].Tag
						if who == "" {
							who = "not a recorded healthy build"
						}
						row["crc32"], row["size"], row["build"] = crcKey(crc), size, pv[crcKey(crc)].Tag
						fmt.Fprintf(&b, "%-11s crc32 %08x size %-8d %s\n", n, crc, size, who)
					}
					rows = append(rows, row)
				}
				fmt.Fprintf(&b, "running build: %q\nchain: dev.xbe -> good.xbe -> rescue.xbe\n", s.Hello.Tag)
				c.Emit(map[string]any{"ok": true, "running": s.Hello.Tag, "files": rows}, b.String())
				return ExitOK
			}
		},
	})
	register(&Cmd{
		Name:    "good set",
		Summary: "make a build the console's good.xbe (the boot guard's fallback)",
		Usage:   "xbx --ticket N good set [--force] dev | TAG",
		Help: `
Sets good.xbe on the console:
  dev   copies the console's dev.xbe to good.xbe (on the console, no transfer)
  TAG   uploads builds/TAG.xbe as good.xbe
The new good.xbe is hashed afterwards and must equal the source. A fallback must be a build that
ran: without --force the source has to be a build recorded as healthy (agent/xbx_proven.json, written
by a deploy that held), so a bad image is never made the fallback. The write is atomic (.tmp, crc,
rename: a refused upload leaves the old good.xbe).

Arguments:
  --force   accept a source that is not a recorded healthy build

Example:
  xbx --ticket 630 good set dev

Exit codes: 0 set and verified; 1 the console refused or the check failed; 2 refused (not a recorded healthy build, no such image, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			force := fs.Bool("force", false, "accept an unrecorded build")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 {
					return c.Refuse("usage", "want dev or TAG (see: xbx good set --help)", nil)
				}
				var img *deployImage
				if pos[0] != "dev" {
					var err error
					if img, err = resolveImage(pos[0], false); err != nil {
						return c.Refuse("bad-image", err.Error(), nil)
					}
					if !*force && loadProven()[crcKey(img.CRC)].Tag == "" {
						return c.Refuse("not-proven", fmt.Sprintf("%s is not a recorded healthy build (it has not been through a deploy's health hold): deploy it first, or --force", pos[0]), nil)
					}
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				var want uint32
				var what string
				if img == nil {
					crc, _, ok, err := s.HashIf("dev.xbe", s.Soon())
					if err != nil {
						return c.Fatal(s, err)
					}
					if !ok {
						return c.Fail("the console has no dev.xbe")
					}
					if !*force && loadProven()[crcKey(crc)].Tag == "" {
						return c.Refuse("not-proven", "the console's dev.xbe is not a recorded healthy build (a deploy that held records it): use --force to make it good.xbe anyway", nil)
					}
					if _, _, err := s.Copy("dev.xbe", "good.xbe", s.Soon()); err != nil {
						return c.Fatal(s, err)
					}
					want, what = crc, "dev.xbe"
				} else {
					res, err := s.PutFiles([]PutFile{{Local: img.Path, Remote: "good.xbe", Size: img.Size, CRC: img.CRC}}, true)
					if err != nil {
						return c.TransferFail(s, err, "put")
					}
					_ = res
					want, what = img.CRC, "builds/"+img.Tag+".xbe"
				}
				crc, size, err := s.Hash("good.xbe", s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				if crc != want {
					return c.Fail(fmt.Sprintf("good.xbe on the console is crc %08x after the write, the source %s is %08x", crc, what, want))
				}
				c.Detail = fmt.Sprintf("good.xbe=%08x from %s", crc, what)
				c.Emit(map[string]any{"ok": true, "crc32": crcKey(crc), "size": size, "source": what}, fmt.Sprintf("good.xbe is now %s (crc32 %08x, %d bytes)\n", what, crc, size))
				return ExitOK
			}
		},
	})
}
