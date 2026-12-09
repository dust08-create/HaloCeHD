package main

import (
	"flag"
	"fmt"
	"strings"
)

// devHealth says what the console's dev.xbe is and whether the guard marked it healthy: the tag
// comes from the deploys this tool made (crc -> tag), the health from the console's own boot
// record (hang.c). Both must hold; a stale record (another build booted since) is not health.
func (s *Session) devHealth(devCRC uint32) (tag string, healthy bool, why string, err error) {
	rec, err := s.BootRec()
	if err != nil {
		return "", false, "", err
	}
	tag = loadImages()[crcKey(devCRC)].Tag
	switch {
	case tag == "":
		return "", false, "dev.xbe is not an image this tool deployed (no record of its tag)", nil
	case !rec.HealthyAs(tag):
		return tag, false, fmt.Sprintf("the console's boot record does not say %s was marked healthy (record: %q, state %d, stage %d)", tag, rec.Cur, rec.State, rec.Stage), nil
	}
	return tag, true, "", nil
}

func init() {
	register(&Cmd{
		Name:    "good show",
		Short:   "show the boot files and which builds they are",
		Summary: "show the boot files: dev.xbe, good.xbe, rescue.xbe, the boot record, and which builds they are",
		Usage:   "xbx --ticket N good show",
		Help: `
The console boots dev.xbe; if that boot fails the boot guard falls back to good.xbe, and if that
fails too the console goes to the dashboard (a reset the owner may have to follow). rescue.xbe, an
image that ignores the ini and just serves the link, is wave W2 of #624 and is NOT built yet: the
chain today is dev.xbe -> good.xbe -> dashboard. This shows the files (crc32, size; the build name
where this tool deployed that image) and the boot record D:\h720boot.flg: the last attempt, its
state and stage, the build recorded as struck out.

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
				im := loadImages()
				var b strings.Builder
				var rows []map[string]any
				for _, n := range []string{"dev.xbe", "good.xbe", "test.xbe", "rescue.xbe"} {
					crc, size, ok, err := s.HashIf(n, s.Soon())
					if err != nil {
						return c.Fatal(s, err)
					}
					row := map[string]any{"file": n, "present": ok}
					if !ok {
						if n != "test.xbe" && n != "rescue.xbe" {
							fmt.Fprintf(&b, "%-11s missing\n", n)
						}
					} else {
						who := im[crcKey(crc)].Tag
						if who == "" {
							who = "(not an image this tool deployed)"
						}
						row["crc32"], row["size"], row["build"] = crcKey(crc), size, im[crcKey(crc)].Tag
						fmt.Fprintf(&b, "%-11s crc32 %08x size %-8d %s\n", n, crc, size, who)
					}
					rows = append(rows, row)
				}
				rec, err := s.BootRec()
				if err != nil {
					return c.Fatal(s, err)
				}
				fmt.Fprintf(&b, "running build: %q\nboot record: ", s.Hello.Tag)
				if !rec.OK {
					b.WriteString("none (or torn)\n")
				} else {
					fmt.Fprintf(&b, "attempt %q state %d stage %d strikes %d, struck out %q\n", rec.Cur, rec.State, rec.Stage, rec.Strikes, rec.Bad)
				}
				b.WriteString("chain: dev.xbe -> good.xbe -> dashboard (rescue.xbe is W2, not built)\n")
				c.Emit(map[string]any{"ok": true, "running": s.Hello.Tag, "files": rows, "boot_record": map[string]any{"ok": rec.OK, "attempt": rec.Cur, "state": rec.State, "stage": rec.Stage, "bad": rec.Bad}}, b.String())
				return ExitOK
			}
		},
	})
	register(&Cmd{
		Name:    "good set",
		Short:   "make a build the console's good.xbe",
		Summary: "make a build the console's good.xbe (the boot guard's fallback)",
		Usage:   "xbx --ticket N good set [--force] dev | TAG",
		Help: `
Sets good.xbe on the console:
  dev   copies the console's dev.xbe to good.xbe (on the console, no transfer)
  TAG   uploads builds/TAG.xbe as good.xbe
The new good.xbe is hashed afterwards and must equal the source. A fallback must be a build that
ran: without --force the source must be the console's dev.xbe, an image this tool deployed, AND the
console's boot record must say that build was marked healthy (60 s, 600 Presents and a map load) and
not struck out. For TAG that means builds/TAG.xbe equals dev.xbe. The write is atomic (.tmp, crc,
rename: a refused upload leaves the old good.xbe).

Arguments:
  --force   accept a source the record does not show as healthy

Example:
  xbx --ticket 630 good set dev

Exit codes: 0 set and verified; 1 the console refused or the check failed; 2 refused (not marked healthy, no such image, no seat); 3 console down.`,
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
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				devCRC, _, ok, err := s.HashIf("dev.xbe", s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				if !ok {
					return c.Fail("the console has no dev.xbe")
				}
				if !*force {
					if img != nil && img.CRC != devCRC {
						return c.Refuse("not-healthy", fmt.Sprintf("builds/%s.xbe is not the console's dev.xbe: only a build the guard marked healthy may become good.xbe (deploy it first, or --force)", img.Tag), nil)
					}
					if _, healthy, why, err := s.devHealth(devCRC); err != nil {
						return c.Fatal(s, err)
					} else if !healthy {
						return c.Refuse("not-healthy", why+": use --force to make it good.xbe anyway", nil)
					}
				}
				var want uint32
				var what string
				if img == nil || (img.CRC == devCRC) {
					if _, _, err := s.Copy("dev.xbe", "good.xbe", s.Soon()); err != nil {
						return c.Fatal(s, err)
					}
					want, what = devCRC, "dev.xbe"
				} else {
					if _, err := s.PutFiles([]PutFile{{Local: img.Path, Remote: "good.xbe", Size: img.Size, CRC: img.CRC}}, true); err != nil {
						return c.TransferFail(s, err, "put")
					}
					want, what = img.CRC, "builds/"+img.Tag+".xbe"
				}
				crc, size, err := s.Hash("good.xbe", s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				if crc != want {
					return c.Fail(fmt.Sprintf("good.xbe on the console is crc %08x after the write, the source %s is %08x", crc, what, want))
				}
				if img != nil {
					noteConsoleTag("good", img.Console, img.Tag)
				} else {
					copyConsoleTag("dev", "good", loadImages()[crcKey(devCRC)].Tag)
				}
				c.Detail = fmt.Sprintf("good.xbe=%08x from %s", crc, what)
				c.Emit(map[string]any{"ok": true, "crc32": crcKey(crc), "size": size, "source": what}, fmt.Sprintf("good.xbe is now %s (crc32 %08x, %d bytes)\n", what, crc, size))
				return ExitOK
			}
		},
	})
}
