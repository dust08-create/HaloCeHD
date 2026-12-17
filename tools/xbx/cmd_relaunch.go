package main

import (
	"cmp"
	"flag"
	"fmt"
	"maps"
)

func init() {
	register(&Cmd{
		Name:  "relaunch",
		Short: "quick-relaunch an xbe without the dashboard, wait for its hello",
		Usage: "xbx --ticket N relaunch [XBE] [--tag TAG] [--no-link]",
		Help: `
Probe harness H0 (#764, dev flavour only). Pokes the console's request cells (rl_name, rl_mask,
rl_drill, then rl_req=1 last); the game thread, at its next Present, builds a LaunchDataPage naming
the xbe (relative to the game root = the target of the console's D: link, or an absolute device path), puts HalReturnToFirmware's own
bytes back and calls it with routine 2 (quick reboot). The kernel loads the xbe with no dashboard in
between (launch and reboot are cold boots that end at the dashboard, D-arch-231). The command
reports done only when the new boot id has said hello AND its Present counter advances (two status reads,
presents increasing); it prints both times (hello, frames). A hello alone is not "back": video re-syncs later.

XBE is a path relative to the GAME ROOT (the target of the console's D: link, what XLaunchNewImageA uses), forward or back
slashes (h720dev/xbx/t764.xbe: xbx put puts agent files under h720dev/xbx/, it never writes the game root). The launch path is
"root;rest", so the next boot keeps the game root as D: and levels still load; it is never relative to the running image's folder.
A name starting with a backslash is an absolute device path: under the game root it is split the same way, outside the root it
keeps the old split at the last backslash (that folder becomes D:). With no XBE the console relaunches itself with the root
unchanged. At most 47 characters. Relaunching the same tag is the unattended probe loop (20/20).
Symbols (#823): xbx put of an xbe and xbx relaunch copy the build's .nm and .map (from beside the file or builds/) to agent/syms/TAG/,
for the file's name and for the tag the new boot reports; peek, poke, sym and the rest read that copy first, so they work after builds/ is
cleaned. gc keeps the copy while that build is on the console (agent/xbx_console_tags.json), else caps it by size and age.
Before anything is sent the PC checks that the file is on the console and, when builds/<same name> exists locally, that size and
crc32 match it (else exit 1, nothing sent). The console refuses (rl_err 8..11) when the D: link cannot be read, the running image is
not under the root, or the path is empty or too long, and then touches nothing. A console already running from a subfolder has D:
on that subfolder: the first relaunch must start from a build the dashboard launched.

Arguments:
  --tag TAG    demand that the new boot reports this build tag (exit 1 otherwise)
  --no-link    relaunch a target without the xbx link (a release or playtest build: only dev builds carry xl_tick; or one with no
               symbols here to tell; the symbols are looked up by --tag first, then by the file name) anyway: without
               --no-link xbx refuses (exit 2, no-link) because the console then goes silent until a person restarts it
  --drill N, --snap, --snap-gpu   refused (not-supported): the LaunchData carry (drill, snapshot mask) reads 0 at the next boot's
               kernel_init (#764, 23:47; moves to #763 P7). A snapshot now: poke rl_mask then rl_req=u32:2 (not by this command)

Needs the game thread to reach a Present (a hung or loading console does not relaunch); refused by the console
while the profiler or the slow-disk hook is on (the message says what to switch off). The console's snapshot page rl_snap
(peek rl_snap:128) is filled only by rl_req=2 (a poke), never at boot.

Example:
  xbx --ticket 764 relaunch
  xbx --ticket 764 relaunch h720dev/xbx/t764dev4.xbe --tag t764dev4

Exit codes: 0 the new boot said hello and draws frames; 1 refused by the console or the file check, or came back as another build; 2 refused (no seat, no symbols, target without the xbx link); 3 no hello (the console may be locked, or at the dashboard because the xbe did not load: the owner resets or launches it).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tag := fs.String("tag", "", "demand this build tag")
			drill := fs.Uint("drill", 0, "refused: the LaunchData carry does not work yet")
			snap := fs.Bool("snap", false, "refused: the LaunchData carry does not work yet")
			gpu := fs.Bool("snap-gpu", false, "refused: the LaunchData carry does not work yet")
			noLink := fs.Bool("no-link", false, "relaunch a build without the xbx link anyway (the console goes silent)")
			return func(c *Ctx, pos []string) int {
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
	boot := fmt.Sprintf("%08x", r.Hello.Boot)
	c.Detail = fmt.Sprintf("%sboot=%s tag=%s hello %.1fs frames %.1fs", detailPrefix, boot, r.Hello.Tag, hs, fs)
	out := M{"ok": true, "was": was, "build_tag": r.Hello.Tag, "boot_id": boot, "seconds": hs, "hello_seconds": hs, "frames_seconds": fs}
	maps.Copy(out, extra)
	c.Emit(out, fmt.Sprintf("%srelaunched: build %q, boot id %s: hello %.1f s and frames advancing %.1f s after the request\n", textPrefix, r.Hello.Tag, boot, hs, fs))
	return ExitOK
}

func noLinkMsg(name string, known bool) string {
	if !known {
		return fmt.Sprintf("cannot tell whether %s has the xbx link: no .nm or .map in builds/ or agent/syms (a release or playtest build has no link and would leave the console silent until a person restarts it)", name)
	}
	return fmt.Sprintf("%s has no xbx link (no %s in its symbols; release and playtest builds have none): the console would go silent until a person restarts it", name, linkSymbol)
}
