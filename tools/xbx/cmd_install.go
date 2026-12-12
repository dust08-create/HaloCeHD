package main

import (
	"flag"
	"fmt"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "install",
		Short:   "install a build as default.xbe with one backup, or restore it",
		Summary: "install builds/TAG.xbe as default.xbe: staged upload, checked on the console, one backup, one rename; --restore puts the backup back; --show says which build default.xbe is",
		Usage:   "xbx --ticket N install [--release] [--allow-dirty] TAG|PATH.xbe   |   install --restore [--stock]   |   install --show",
		Help: `
Installs a build as default.xbe without the owner (D-proc-241). The direct start on our kernel always starts default.xbe, so
this is how a new dev build becomes the one the console starts at the next boot. A plain 'xbx put' to default.xbe stays refused.

Which build: TAG is builds/TAG.xbe with its record builds/TAG.json (flavour dev or playtest; release only with --release; a dirty-tree
build only with --allow-dirty; the record's sha256 must match the file). The builds folder is XBX_BUILDS, else the builds folder
above the working directory (run it inside a worktree and that worktree's builds are used), else the project checkout's builds.
A path ending in .xbe works too, with its .json beside it.

Steps (each is safe to run again after any stop: the command first looks at what the disk holds and finishes or repairs):
  1. refuses at once on our own kernel (the first bytes at 0x80010000 are 4d5a7800: it refuses disk writes for now)
  2. uploads to h720dev/boot/default.new (put: .tmp, crc, rename), then hashes it on the console: size and crc32 must match
  3. copies the current default.xbe to h720dev/boot/default.bak on the console (crc checked): the ONE backup, replaced each time.
     If default.xbe is the stock game and default.bak holds another build, the backup is KEPT and the line says so
  4. renames default.new over default.xbe (the console moves the old file aside and the new one takes the name in one job: the
     gap with no default.xbe is those two kernel calls), then hashes default.xbe: it must be the new build
Nothing is restarted: the next boot starts it ('xbx reboot'). Never touched: default.xbe_orig, default_hdd_patched.xbe, defaultv1.xbe,
saves, halo_hd.ini (default.xbe_orig is only read, for --stock and to know what the stock file is).

If the running default.xbe is held open the rename fails and nothing changes; the command says so in one line. The normal first use
is then: xbx put builds/TAG.xbe h720dev/xbx/NAME.xbe, xbx relaunch h720dev/xbx/NAME.xbe, and install from that running build.
A dev build that predates the guard (xw.c, #793) refuses the rename; the line says to do the same.

--restore puts default.bak back (staged as h720dev/boot/default.rst, checked, renamed); the backup stays. --restore --stock puts
default.xbe_orig back instead (the way out when there is no backup, or default.xbe is gone). --show hashes default.xbe, default.bak,
default.new and says which local build each one is. After a release or playtest install xbx cannot reach the console (no xl
link): the way back is FTP or the owner.

Arguments:
  --restore      put the backup back as default.xbe
  --stock        with --restore: restore default.xbe_orig instead of the backup
  --show         say which build default.xbe (and the backup) is
  --release      allow a release build
  --allow-dirty  allow a build whose record says the tree was dirty

Example:
  xbx --ticket 793 install t793dev
  xbx --ticket 793 install --restore

Exit codes: 0 done or already so; 1 a step failed (the line says where things stand); 2 refused (no such build, release without
--release, own kernel, no backup, no seat); 3 console down (run the same command again).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			restore := fs.Bool("restore", false, "put the backup back as default.xbe")
			stock := fs.Bool("stock", false, "with --restore: put default.xbe_orig back")
			show := fs.Bool("show", false, "say which build default.xbe is")
			release := fs.Bool("release", false, "allow a release build")
			dirty := fs.Bool("allow-dirty", false, "allow a dirty-tree build")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				switch {
				case *show || *restore:
					if len(pos) != 0 || (*show && *restore) || (*stock && !*restore) {
						return c.Refuse("usage", "want install --show, or install --restore [--stock] (see: xbx install --help)", nil)
					}
				default:
					if len(pos) != 1 || *stock {
						return c.Refuse("usage", "want TAG (builds/TAG.xbe) or a path ending in .xbe (see: xbx install --help)", nil)
					}
				}
				var img *instImage
				if !*show && !*restore {
					var err error
					if img, err = resolveInstall(pos[0], *dirty, *release); err != nil {
						return c.instFail(nil, err)
					}
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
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
					res, e = s.Restore(*stock, progress)
				} else {
					if !img.Dev {
						progress(fmt.Sprintf("WARNING: %s is a %s build (no xl link): after the restart xbx cannot reach the console; the way back is FTP", img.Tag, img.Flavour))
					}
					res, e = s.Install(img, progress)
				}
				if e != nil {
					return c.instFail(s, e)
				}
				var b strings.Builder
				for _, st := range res.Steps {
					fmt.Fprintf(&b, "%s: %s\n", st.Step, st.Note)
				}
				switch res.State {
				case "installed":
					fmt.Fprintf(&b, "installed %s as default.xbe (crc32 %s, %d bytes). Restart to run it (xbx reboot); xbx install --restore puts the old one back.\n", img.Tag, res.CRC, res.Size)
				case "restored":
					fmt.Fprintf(&b, "restored default.xbe (crc32 %s, %d bytes). Restart to run it (xbx reboot).\n", res.CRC, res.Size)
				}
				c.Detail = res.State
				m := map[string]any{"ok": true, "state": res.State, "crc32": res.CRC, "size": res.Size, "backup": res.Backup, "steps": res.Steps}
				if img != nil {
					m["tag"] = img.Tag
				}
				c.Emit(m, b.String())
				return ExitOK
			}
		},
	})
}

// instFail maps an install error to its exit code: a refusal 2, no reply 3, anything else 1.
func (c *Ctx) instFail(s *Session, err error) int {
	var ie *instError
	if e, ok := err.(*instError); ok {
		ie = e
	} else {
		return c.Refuse("bad-image", err.Error(), nil)
	}
	switch {
	case ie.Code != "":
		return c.Refuse(ie.Code, ie.Msg, nil)
	case ie.Down && s != nil:
		c.Errorf("xbx: %s\n", ie.Msg)
		return c.Down(s, "unicast "+s.Plan.Conf.ConsoleIP)
	}
	return c.Fail(ie.Msg)
}

func (c *Ctx) runInstallShow(s *Session) int {
	rows := []struct{ name, path string }{{"default.xbe", instTarget}, {"backup", instBak}, {"staged", instNew}, {"restore staging", instRst}}
	var b strings.Builder
	m := map[string]any{"ok": true}
	for _, r := range rows {
		fi, err := s.info(r.path)
		if err != nil {
			return c.Fatal(s, err)
		}
		what := s.knownBuilds(fi)
		if fi.OK {
			fmt.Fprintf(&b, "%-16s %s: crc32 %08x, %d bytes: %s\n", r.name, r.path, fi.CRC, fi.Size, what)
		} else if r.path == instTarget || r.path == instBak {
			fmt.Fprintf(&b, "%-16s %s: missing\n", r.name, r.path)
		}
		m[strings.ReplaceAll(r.name, " ", "_")] = map[string]any{"path": r.path, "present": fi.OK, "crc32": crcKey(fi.CRC), "size": fi.Size, "is": what}
	}
	c.Emit(m, b.String())
	return ExitOK
}
