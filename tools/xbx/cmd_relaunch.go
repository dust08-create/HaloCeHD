package main

import (
	"cmp"
	"maps"
)

func init() {
	register(&Cmd{
		Name:  "relaunch",
		Short: "quick-relaunch an xbe without the dashboard, wait for its hello",
		Usage: "xbx --ticket N relaunch [XBE] [--tag TAG] [--no-link]",
		Help: `
Quick-relaunches an XBE (default: self) via HalReturnToFirmware(2) without dashboard and waits for hello + advancing frames.

Arguments:
  --tag TAG    require new boot to report TAG
  --no-link    allow relaunching a target without xbx link

Example:
  xbx --ticket 764 relaunch h720dev/xbx/tdev.xbe --tag tdev

Exit codes: 0 back and drawing; 1 failed/tag mismatch; 2 refused; 3 no hello.`,
		Setup: func(fs xfs) xrun {
			tag := fs.String("tag", "", "demand this build tag")
			drill := fs.Uint("drill", 0, "refused: the LaunchData carry does not work yet")
			snap := fs.Bool("snap", false, "refused: the LaunchData carry does not work yet")
			gpu := fs.Bool("snap-gpu", false, "refused: the LaunchData carry does not work yet")
			noLink := fs.Bool("no-link", false, "relaunch a build without the xbx link anyway (the console goes silent)")
			return func(c *Ctx, pos xss) int {
				if *drill != 0 || *snap || *gpu {
					return c.Refuse("not-supported", "--drill, --snap and --snap-gpu: the LaunchData carry does not reach the next boot yet (rl_boot reads 0 at kernel_init, #764 23:47; moves to #763 P7)")
				}
				if len(pos) > 1 {
					return c.Refuse("bad-target", "relaunch takes at most one xbe name")
				}
				xbe := ""
				if len(pos) == 1 {
					xbe = pos[0]
				}
				ftag := xbeTag(xbe)
				stag := "" // the tag whose symbols describe the target: --tag first (xbx install puts default.xbe, whose build is named by its tag), then the file name
				if xbe != "" {
					var rc int
					if stag, rc = c.checkTargetLink(ftag, *tag, "", "relaunches", *noLink); rc != ExitOK {
						return rc
					}
				}
				return c.withSession(func(s *Session) int {
					was := s.Hello.Tag
					r, err := s.Relaunch(xbe, *tag, 0, 0)
					if err != nil {
						return c.Fatal(s, err)
					}
					return c.emitRelaunch(r, was, ftag, stag, "", "", nil)
				})
			}
		},
	})
}

// checkTargetLink is the guard relaunch and run share before anything is sent (#823):
// a build without the xbx link leaves the console silent after the relaunch.
func (c *Ctx) checkTargetLink(ftag, tag, symDir, verb string, noLink bool) (string, int) {
	if ftag == "" && tag == "" {
		return "", ExitOK
	}
	has, known, stag := false, false, ""
	for _, cand := range []string{tag, ftag} {
		if cand == "" {
			continue
		}
		if symDir != "" {
			keepDeploySyms(symDir, cand)
		}
		if h, k := buildHasLink(cand); k {
			has, known, stag = h, true, cand
			break
		}
	}
	name := cmp.Or(tag, ftag)
	if !has && !noLink {
		return "", c.Refuse("no-link", noLinkMsg(name, known)+". --no-link "+verb+" it anyway")
	} else if !has && known {
		c.Errorf("xbx: --no-link: %s has no xbx link: the console goes silent after this relaunch until a person restarts it (this command will report no hello)\n", name)
	} else if !has {
		c.Errorf("xbx: --no-link: %s has no symbols here to tell whether it has the xbx link: if it has none the console goes silent after this relaunch until a person restarts it\n", name)
	}
	if stag != "" {
		keepDeploySyms("", stag)
	}
	return stag, ExitOK
}

func (c *Ctx) emitRelaunch(r *BootResult, was, ftag, stag, detailPrefix, textPrefix string, extra M) int {
	if stag != "" {
		keepDeploySyms("", stag, r.Hello.Tag)
	}
	if r.Hello.Tag != "" {
		noteConsoleTag("run", r.Hello.Tag, cmp.Or(ftag, r.Hello.Tag))
	}
	hs, fs := r.Took.Seconds(), r.Frames.Seconds()
	boot := xsp("%08x", r.Hello.Boot)
	c.Detail = xsp("%sboot=%s tag=%s hello %.1fs frames %.1fs", detailPrefix, boot, r.Hello.Tag, hs, fs)
	out := M{"ok": true, "was": was, "build_tag": r.Hello.Tag, "boot_id": boot, "seconds": hs, "hello_seconds": hs, "frames_seconds": fs}
	maps.Copy(out, extra)
	c.Emit(out, xsp("%srelaunched: build %q, boot id %s: hello %.1f s and frames advancing %.1f s after the request\n", textPrefix, r.Hello.Tag, boot, hs, fs))
	return ExitOK
}

func noLinkMsg(name string, known bool) string {
	if !known {
		return xsp("cannot tell whether %s has the xbx link: no .nm or .map in builds/ or agent/syms (a release or playtest build has no link and would leave the console silent until a person restarts it)", name)
	}
	return xsp("%s has no xbx link (no %s in its symbols; release and playtest builds have none): the console would go silent until a person restarts it", name, linkSymbol)
}
