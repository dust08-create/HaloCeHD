package main

import (
	"flag"
	"fmt"
)

func init() {
	register(&Cmd{
		Name:    "relaunch",
		Short:   "quick-relaunch an xbe without the dashboard, wait for its hello",
		Summary: "quick relaunch (stock HalReturnToFirmware(2) with a LaunchDataPage naming the xbe): back in seconds, no cold boot, no owner; waits for the hello of a new boot id",
		Usage:   "xbx --ticket N relaunch [XBE] [--tag TAG] [--drill N] [--snap-gpu]",
		Help: `
Probe harness H0 (#764, dev flavour only). Pokes the console's request cells (rl_name, rl_mask,
rl_drill, then rl_req=1 last); the game thread, at its next Present, builds a LaunchDataPage naming
the xbe (same folder as the running image unless XBE has a backslash), puts HalReturnToFirmware's own
bytes back and calls it with routine 2 (quick reboot). The kernel loads the xbe with no dashboard in
between (launch and reboot are cold boots that end at the dashboard, D-arch-231). The command
reports done only after the new boot said hello (a new boot id) and prints the time.

XBE is a path relative to the running image's folder, forward or back slashes (h720dev/xbx/t764.xbe: xbx put
puts agent files under h720dev/xbx/, it never writes the game root); a name starting with a backslash is an
absolute device path. With no XBE the console relaunches itself. At most 47 characters. Relaunching the same tag is the unattended probe loop (20/20).

Arguments:
  --tag TAG    demand that the new boot reports this build tag (exit 1 otherwise)
  --drill N    the drill selector the next boot's kernel_init reads (rl_drill_in; plumbing, no drill yet)
  --snap       the next boot's kernel_init takes a register snapshot (rl_snap) of APU, NIC, OHCI, AC97. Default: no register is read at all
  --snap-gpu   adds the NV2A to it. A possibly dead GPU is never read by default

Needs the game thread to reach a Present (a hung or loading console does not relaunch); refused by the console
while the profiler or the slow-disk hook is on (the message says what to switch off). Read the snapshot with
xbx peek rl_snap:128 (header: magic 'SNAP', version, group mask, entries, TSC cycles, 0 = kernel_init; then addr,value pairs).

Example:
  xbx --ticket 764 relaunch
  xbx --ticket 764 relaunch t764dev2.xbe --tag t764dev2

Exit codes: 0 the new boot said hello; 1 refused by the console or came back as another build; 2 refused (no seat, no symbols); 3 no hello (locked: the owner resets).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tag := fs.String("tag", "", "demand this build tag")
			drill := fs.Uint("drill", 0, "drill selector for the next boot")
			snap := fs.Bool("snap", false, "snapshot APU, NIC, OHCI, AC97 at the next boot's kernel_init")
			gpu := fs.Bool("snap-gpu", false, "snapshot the NV2A too")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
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
				mask := uint32(0)
				if *snap {
					mask = 0x0F
				}
				if *gpu {
					mask |= 0x10 // (alone it reads the NV2A only)
				}
				was := s.Hello.Tag
				r, err := s.Relaunch(xbe, *tag, mask, uint32(*drill))
				if err != nil {
					return c.Fatal(s, err)
				}
				c.Detail = fmt.Sprintf("boot=%08x tag=%s %.1fs", r.Hello.Boot, r.Hello.Tag, r.Took.Seconds())
				c.Emit(map[string]any{"ok": true, "was": was, "build_tag": r.Hello.Tag, "boot_id": fmt.Sprintf("%08x", r.Hello.Boot), "seconds": r.Took.Seconds()},
					fmt.Sprintf("relaunched: the console said hello as build %q (boot id %08x) %.1f s after the request\n", r.Hello.Tag, r.Hello.Boot, r.Took.Seconds()))
				return ExitOK
			}
		},
	})
}
