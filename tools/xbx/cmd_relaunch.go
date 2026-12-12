package main

import (
	"flag"
	"fmt"
)

func init() {
	register(&Cmd{
		Name:    "relaunch",
		Short:   "quick-relaunch an xbe without the dashboard, wait for its hello",
		Summary: "quick relaunch (stock HalReturnToFirmware(2) with a LaunchDataPage naming the xbe): back in seconds, no cold boot, no owner; waits for a new boot id and for frames (Present counter advancing)",
		Usage:   "xbx --ticket N relaunch [XBE] [--tag TAG]",
		Help: `
Probe harness H0 (#764, dev flavour only). Pokes the console's request cells (rl_name, rl_mask,
rl_drill, then rl_req=1 last); the game thread, at its next Present, builds a LaunchDataPage naming
the xbe (relative to the running image's folder, or an absolute device path), puts HalReturnToFirmware's own
bytes back and calls it with routine 2 (quick reboot). The kernel loads the xbe with no dashboard in
between (launch and reboot are cold boots that end at the dashboard, D-arch-231). The command
reports done only when the new boot id has said hello AND its Present counter advances (two status reads,
presents increasing); it prints both times (hello, frames). A hello alone is not "back": video re-syncs later.

XBE is a path relative to the running image's folder, forward or back slashes (h720dev/xbx/t764.xbe: xbx put
puts agent files under h720dev/xbx/, it never writes the game root); a name starting with a backslash is an
absolute device path. With no XBE the console relaunches itself. At most 47 characters. Relaunching the same tag is the unattended probe loop (20/20).

Arguments:
  --tag TAG    demand that the new boot reports this build tag (exit 1 otherwise)
  --drill N, --snap, --snap-gpu   refused (not-supported): the LaunchData carry (drill, snapshot mask) reads 0 at the next boot's
               kernel_init (#764, 23:47; moves to #763 P7). A snapshot now: poke rl_mask then rl_req=u32:2 (not by this command)

Needs the game thread to reach a Present (a hung or loading console does not relaunch); refused by the console
while the profiler or the slow-disk hook is on (the message says what to switch off). The console's snapshot page rl_snap
(peek rl_snap:128) is filled only by rl_req=2 (a poke), never at boot.

Example:
  xbx --ticket 764 relaunch
  xbx --ticket 764 relaunch h720dev/xbx/t764dev4.xbe --tag t764dev4

Exit codes: 0 the new boot said hello and draws frames; 1 refused by the console or came back as another build; 2 refused (no seat, no symbols); 3 no hello (locked: the owner resets).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tag := fs.String("tag", "", "demand this build tag")
			drill := fs.Uint("drill", 0, "refused: the LaunchData carry does not work yet")
			snap := fs.Bool("snap", false, "refused: the LaunchData carry does not work yet")
			gpu := fs.Bool("snap-gpu", false, "refused: the LaunchData carry does not work yet")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if *drill != 0 || *snap || *gpu {
					return c.Refuse("not-supported", "--drill, --snap and --snap-gpu: the LaunchData carry does not reach the next boot yet (rl_boot reads 0 at kernel_init, #764 23:47; moves to #763 P7)", nil)
				}
				if len(pos) > 1 {
					return c.Refuse("bad-target", "relaunch takes at most one xbe name", nil)
				}
				xbe := ""
				if len(pos) == 1 {
					xbe = pos[0]
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				was := s.Hello.Tag
				r, err := s.Relaunch(xbe, *tag, 0, 0)
				if err != nil {
					return c.Fatal(s, err)
				}
				c.Detail = fmt.Sprintf("boot=%08x tag=%s hello %.1fs frames %.1fs", r.Hello.Boot, r.Hello.Tag, r.Took.Seconds(), r.Frames.Seconds())
				c.Emit(map[string]any{"ok": true, "was": was, "build_tag": r.Hello.Tag, "boot_id": fmt.Sprintf("%08x", r.Hello.Boot), "seconds": r.Took.Seconds(), "hello_seconds": r.Took.Seconds(), "frames_seconds": r.Frames.Seconds()},
					fmt.Sprintf("relaunched: build %q, boot id %08x: hello %.1f s and frames advancing %.1f s after the request\n", r.Hello.Tag, r.Hello.Boot, r.Took.Seconds(), r.Frames.Seconds()))
				return ExitOK
			}
		},
	})
}
