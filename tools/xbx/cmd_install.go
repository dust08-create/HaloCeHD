package main

import "strings"

func init() {
	register(&Cmd{
		Name:  "install",
		Short: "install a build as default.xbe, or restore stock",
		Usage: "xbx --ticket N install [--release] [--allow-dirty] [--unproven] TAG|PATH.xbe   |   install --restore --stock   |   install --show",
		Help: `
Installs a proven running build as default.xbe (uploads h720dev/boot/default.new, hashes, renames), or restores default.xbe_orig.

Arguments:
  --restore --stock  restore default.xbe_orig as default.xbe
  --show             identify default.xbe, default.new, default.rst
  --unproven         skip running-build proof check
  --release          allow release build (no xl link)
  --allow-dirty      allow dirty-tree build

Example:
  xbx --ticket 793 install t793dev

Exit codes: 0 done; 1 failed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			restore := fs.Bool("restore", false, "with --stock: put default.xbe_orig back as default.xbe")
			stock := fs.Bool("stock", false, "with --restore: put default.xbe_orig back")
			prev := fs.Bool("prev", false, "retired: backups live on the laptop in builds/")
			unproven := fs.Bool("unproven", false, "install although the console is not running this build")
			show := fs.Bool("show", false, "say which build default.xbe is")
			release := fs.Bool("release", false, "allow a release build")
			dirty := fs.Bool("allow-dirty", false, "allow a dirty-tree build")
			return func(c *Ctx, pos xss) int {
				switch {
				case *show || *restore:
					if len(pos) != 0 || (*show && *restore) || ((*stock || *prev) && !*restore) || (*stock && *prev) {
						return c.Refuse("usage", "want install --show, or install --restore --stock (see: xbx install --help)")
					}
				default:
					if len(pos) != 1 || *stock || *prev {
						return c.Refuse("usage", "want TAG (builds/TAG.xbe) or a path ending in .xbe (see: xbx install --help)")
					}
				}
				var img *instImage
				if !*show && !*restore {
					var err error
					if img, err = resolveInstall(pos[0], *dirty, *release); err != nil {
						return c.instFail(nil, err)
					}
				}
				return c.withSession(func(s *Session) int {
					progress := func(m string) {
						if !c.JSON {
							c.Errorf("%s\n", m)
						}
					}
					if *show {
						return c.runInstallShow(s)
					}
					var res *InstallResult
					var e *instError
					if *restore {
						res, e = s.Restore(*stock, *prev, progress)
					} else {
						if !img.Dev {
							progress(xsp("WARNING: %s is a %s build (no xl link): after the restart xbx cannot reach the console; the way back is FTP", img.Tag, img.Flavour))
						}
						res, e = s.Install(img, *unproven, progress)
					}
					if e != nil {
						return c.instFail(s, e)
					}
					var b xsb
					for _, st := range res.Steps {
						xfp(&b, "%s: %s\n", st.Step, st.Note)
					}
					switch res.State {
					case "installed":
						xfp(&b, "installed %s as default.xbe (crc32 %s, %d bytes). Start it with: xbx relaunch default.xbe --tag %s (xbx reboot is a cold start that ends at the dashboard and needs a person); backups live in builds/ (or xbx install --restore --stock for the stock game).\n", img.Tag, res.CRC, res.Size, img.Tag)
					case "restored":
						xfp(&b, "restored default.xbe (crc32 %s, %d bytes). Start it with: xbx relaunch default.xbe --tag TAG (TAG: the build that default.xbe now is; xbx reboot is a cold start that ends at the dashboard and needs a person).\n", res.CRC, res.Size)
					}
					c.Detail = res.State
					m := M{"ok": true, "state": res.State, "crc32": res.CRC, "size": res.Size, "steps": res.Steps}
					if img != nil {
						m["tag"] = img.Tag
					}
					c.Emit(m, b.String())
					return ExitOK
				})
			}
		},
	})
}

// instFail maps an install error to its exit code: a refusal 2, no reply 3, anything else 1.
func (c *Ctx) instFail(s *Session, err error) int {
	ie, ok := err.(*instError)
	if !ok {
		return c.RefuseErr("bad-image", err)
	}
	if ie.Code != "" {
		return c.Refuse(ie.Code, ie.Msg)
	}
	if ie.Down && s != nil {
		c.Errorf("xbx: %s\n", ie.Msg)
		return c.Down(s, "unicast "+s.Plan.Conf.ConsoleIP)
	}
	return c.Fail(ie.Msg)
}

func (c *Ctx) runInstallShow(s *Session) int {
	rows := []struct{ name, path string }{{"default.xbe", instTarget}, {"staged", instNew}, {"restore staging", instRst}}
	var b xsb
	m := M{"ok": true}
	for _, r := range rows {
		fi, err := s.info(r.path)
		if err != nil {
			return c.Fatal(s, err)
		}
		what := s.knownBuilds(fi)
		if fi.OK {
			xfp(&b, "%-16s %s: crc32 %08x, %d bytes: %s\n", r.name, r.path, fi.CRC, fi.Size, what)
		} else if r.path == instTarget {
			xfp(&b, "%-16s %s: missing\n", r.name, r.path)
		}
		m[strings.ReplaceAll(r.name, " ", "_")] = M{"path": r.path, "present": fi.OK, "crc32": crcKey(fi.CRC), "size": fi.Size, "is": what}
	}
	c.Emit(m, b.String())
	return ExitOK
}
